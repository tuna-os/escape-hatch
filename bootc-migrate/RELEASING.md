# Releasing

The release contract this project had been missing (#171). Releases are cut
automatically by `bootc-migrate-release.yml` (in the monorepo's root
`.github/workflows/`) — there is no tag to push — so read this before
bumping the version, because that bump *is* the release. The checklist is the
contract, not ceremony.

## What ships

`bootc-migrate-release.yml` packages both workspace binaries. `bootc-migrate` is the stable
OSTree → ComposeFS migrator; the gating E2E cells cover some of its moves from
Bluefin images to Dakota, and `docs/support-matrix.md` records what is proven.
`bootc-rebase` is included for package-host and backend re-base testing, but remains
experimental: `ROADMAP.md`'s "Unvalidated paths" table lists the routes that
still lack live or real-hardware proof.

Release archives are built for x86_64 GNU/Linux, aarch64 GNU/Linux, and static
aarch64 musl. The musl archive is the package-host entry point for
postmarketOS-family ARM64 systems; it builds OpenSSL from vendored sources so
the binaries do not require glibc or a host OpenSSL library.

## Versioning

Numbers must never go backwards for anyone, whichever record they read.

That is not hypothetical here. Until v0.5.0 the git tags (`v0.1.1`, `v0.1.2`,
`v0.2.0`) and `CHANGELOG.md` (`v0.1.0`, `v0.2.0`, `v0.3.0`, `v0.4.0`) were two
independent, contradicting histories: three documented versions were never
tagged, their changelog links 404'd, and the one version in both disagreed on
its date by three months. `v0.5.0` was chosen to sit above the highest tag
*and* the highest documented section, so no reader of either sees a
regression — but it was never cut either, which is what #240 reported. The
release that actually shipped that work is `v0.6.0`, the first one this
automation produced.

Keep them in step from now on:

- `Cargo.toml`'s workspace `version` is the source of truth — literally, now:
  it is the value `bootc-migrate-release.yml` reads to decide whether to release.
- Every `CHANGELOG.md` section must correspond to a tag that exists. If work
  lands but is not released, it belongs under `[Unreleased]` — not under a
  version heading with a date.
- The tag is `bootc-migrate-v<version>`, matching Cargo exactly. Nothing
  constructs it by hand, so the two cannot drift. The prefix exists because
  `tuna-os/media-writer` also tags wootc (`v*`) and Escape Hatch
  (`media-writer-v*`). Releases cut before the move into the monorepo are the
  `v<version>` tags of `tuna-os/bootc-migrate`.
- These releases are never marked `latest`: `releases/latest` in
  `tuna-os/media-writer` belongs to Escape Hatch. Link a release by its
  tag, `releases/download/bootc-migrate-v<version>/<asset>`. The container
  image keeps `ghcr.io/tuna-os/bootc-migrate:v<version>` and `:latest`.

## Cutting it

**Releases are automatic. There is no tag to push.**

The workspace `version` in `Cargo.toml` *is* the release decision, and
merging it to `main` is what cuts the release:

```diff
 [workspace.package]
-version = "0.6.0"
+version = "0.7.0"
```

On every push to `main`, `bootc-migrate-release.yml`'s `resolve` job reads that version and
asks whether `bootc-migrate-v<version>` is already tagged. If it is, the run stops there and
costs seconds. If it is not, the same run builds all three targets, creates the
GitHub Release — which creates the tag — and pushes the container image.

So the release checklist below is a **pull-request** checklist. By the time a
version bump merges, the release has happened.

### Why it is not "tag on main, let the tag trigger the build"

That design is the obvious one and it does not work: **a tag pushed with
`GITHUB_TOKEN` does not start a workflow run.** It produces a tag with no
binaries and no image, which is precisely how `v0.5.0` came to be documented
in `CHANGELOG.md` and never released (#240). Everything therefore happens
inside the single run that made the decision.

The release job attaches every binary plus SHA-256 checksums in one
`gh release create`. That single-shot upload is required: this account
enforces immutable releases, so assets must all be present at creation and
cannot be added afterwards. `gh release create` creates the tag itself and runs
only after all three builds succeed, so a failed build leaves no orphan tag to
clean up — re-running the job is the whole recovery.

Pushing a `bootc-migrate-v*` tag by hand still works and is the escape hatch for releasing
a commit that is not the head of `main`.

### What gates a release

Nothing in `bootc-migrate-release.yml`. The gate is `required-checks` in `bootc-migrate-ci.yml`, and
every other gate feeds into it, the `e2e` job included. On a pull request it
reports as `bootc-migrate-ci / required-checks`, after CI and the pull
request's round-robin slice of the gating E2E cells. A pull request from a
fork skips the E2E cells, and a skipped `e2e` job passes. Each nightly run
covers alternate cells of the matrix, so every cell runs every other night.
Only a manual dispatch runs every cell at once.

`main` does not require that check today. The repository requires no status
check, and the organization ruleset blocks only deletion and force pushes. A
pull request with a red `required-checks` can merge, so look at the result
reported on its latest commit before you merge a version bump. If the owner
adds a required check, the context to require is `required-checks` in
`.github/workflows/pr.yml`, which fails when `bootc-migrate-ci` fails.
`docs/testing.md` records the incident that established the "everything feeds
required-checks" rule and the round-robin schedule.

Two consequences worth knowing:

- A **direct push to `main`** gets no CI before it lands. The push then starts
  `bootc-migrate-ci.yml`, with a round-robin slice of the gating E2E cells, and
  `bootc-migrate-release.yml` as two independent runs. The release run does not
  wait for the CI run. If the push carries a version bump and the release
  builds succeed, it releases even when CI later goes red. Don't do that.
- The commit that gets released is the **squashed merge commit**, which no
  pull request run has tested. GitHub shows the checks on the pull request
  head, but CI and E2E do not check out that head either. They check out the
  pull request's merge ref (`refs/pull/<number>/merge`), a temporary commit
  that merges the head into `main` as it was when the run was triggered. The
  squashed commit has the same content as that test merge only if neither the
  head nor `main` moved after the run was triggered. CI runs on the squashed
  commit itself only in the post-landing push run described above, so a red
  result there cannot stop the release.

A merge queue does not close that window as the workflows stand. Neither
`bootc-migrate-ci.yml` nor `pr.yml` has a `merge_group` trigger, so neither
runs on a queued commit. Before the queue could validate the commit that
lands, `pr.yml` would need that trigger, its `bootc-migrate-ci` job would have
to run for the event, and `scripts/select_e2e.py`, which rejects the event
today, would have to pick cells for it. Until then, check the E2E matrix
yourself as described below.

`bootc-migrate-release.yml` deliberately does not re-check CI or E2E itself. A second gate
would have to wait for the same multi-hour matrix the `e2e` job already runs
(see #235), occupying a runner for hours per release and giving releases a new
way to fail that has nothing to do with releasing.

## Before merging a version bump

Items 1-3 are the ones `required-checks` reports on, listed so you know
what is standing between the bump and a publish. Nothing blocks the merge when
they are red (see "What gates a release"), so check them yourself. Items 4 and 5 are yours: no
check can tell whether the changelog describes what is about to ship.

1. `just check` — clippy, rustfmt, unit tests, shellcheck. *(CI: `validate`.)*
2. The **E2E matrix green on the content being merged.** CI runs only a
   round-robin slice of the gating cells, and a nightly run only half the
   matrix. Before you merge a version bump, bring its branch up to date with
   `main` and dispatch `E2E Migration Tests` on that branch. A dispatch runs
   every cell on the branch head, which has the content of the squashed commit
   as long as neither the branch nor `main` moves before the merge.
   *(CI: `e2e`, the slice only.)*
3. `cargo deny check advisories bans sources licenses` clean. Run
   `cargo update` first — a stale registry index silently hides yanked
   crates, which is exactly how a yanked `chacha20` sat in the lockfile
   undetected. *(CI: `cargo-deny`.)*
4. `Cargo.toml` and `CHANGELOG.md` agree: the version being merged has a
   `CHANGELOG.md` section, and `[Unreleased]` is empty of anything that
   section does not describe. Whatever is on `main` at merge time is what
   ships under that number.
5. `ROADMAP.md`'s "Unvalidated paths" table is current — the release notes are
   generated from it, and it is how users learn which paths are unproven.

A pull request that does not bump the version needs none of this: merging it
publishes nothing.
