# AGENTS.md — agent guide for tuna-os/iso-builder

Build a bootable **live ISO from any bootc image, entirely in the browser** —
no server, no upload. The same engine CI uses
([tacklebox](https://github.com/tuna-os/tacklebox)) compiled to WebAssembly and
run client-side, served from <https://iso.tunaos.org>. `native/` is the
desktop app around the same engine; `worker/` is the CORS relay.

Human docs: [`README.md`](README.md) (architecture, the relay sequence
diagram), [`native/README.md`](native/README.md),
[`native/package/README.md`](native/package/README.md) (signing).

## The engine is not in this repo

ISO-building behaviour lives in **tacklebox**. This repo pins it as a Go module
in `native/go.mod` (Renovate bumps the digest), and CI rebuilds
`app/public/tbox.wasm` from tacklebox at that pinned commit.

So `app/public/tbox.wasm` and `app/public/wasm_exec.js` are **build output,
not source**, and `.gitignore` excludes them (`app/**/*.wasm`). The `wasm` job
builds the engine. The `e2e` job puts that artifact in `app/public/` and tests
it. The `deploy` job ships the same artifact. Two consequences:

- Do not commit a rebuilt `tbox.wasm` (or `git add -f` one). Git cannot
  delta-compress a `.wasm` file, so each revision adds 12 MB of permanent
  history. This repo history already holds six revisions (#152).
- To change what the builder does, change tacklebox and bump the pin here.

`wasm_exec.js` is taken from `$(go env GOROOT)/lib/wasm/` rather than git,
because that shim must match the compiler that produced the binary — a second
blob that can skew independently.

Resolving the pin has a wrinkle worth knowing: a Go pseudo-version carries a
12-char abbreviated commit, and `actions/checkout` cannot resolve one (it
fetches the ref verbatim and git exits 1), so the workflow expands it to a full
SHA through the API first.

## Three OS-native jobs, because Go hides files from you

`exec_windows.go`, `exec_darwin.go`, `blockdev_*.go`, `managed_*.go` and
`vm_darwin.go` carry filename build constraints. `go vet`/`test`/`build` on
Linux **silently never touches any of them** — confirmed with
`go list -f '{{.GoFiles}}'`. Under a single Linux job, a broken commit to any
Windows- or macOS-only file merged with fully green CI. Hence `native-linux`,
`native-windows` and `native-macos` on real runners.

`native-windows`, `native-macos` and `e2e` are **skipped on
`workflow_dispatch`** on purpose: a nine-cell full-matrix sweep used to drag
~36 jobs that prove nothing about the engine while competing for the runner
pool the cells need. Pull request runs (through `.github/workflows/pr.yml`)
still run them, so that skip does not remove them from a pull request.

## Required checks on `main`

`main` requires no status check today. The organization ruleset blocks only
deletion and force pushes. A red check does not block a merge, so read the
results before you merge.

Make `qualification-contract` (`python -m pytest -q tests`, the same as
`just test`), `native-linux` and `wasm` pass. `native-windows`, `native-macos`,
`e2e`, `node-tests` (`just test-node`, which includes the relay suite) and
`safedrives` (`go vet` and `go test` on each OS) also run: make them pass too.
On a pull request, each job reports as `iso-builder-ci / <job>`. Each job also runs only when its paths change (the
`changes` job). A pull request that changes only Markdown, `docs/`,
`examples/` or `desktop/` runs none of them.

If the owner adds a required check, the context to require is
`required-checks` in `.github/workflows/pr.yml`. It reports one result for the
whole pull request, and GitHub counts a skipped required check as passed.

## What the e2e tiers prove

The e2e suite is two tiers:

- **`e2e`** — runs on each pull request and push that changes code,
  `--grep-invert @full`. Page load and inspect only, ~2 min, no ISO written.
  It is the only browser check on a pull request, but it is not required.
- **`full-matrix`** — dispatch-only, one cell per edition, each building
  and validating a multi-GB ISO.

`@full` is a **format** proof: size >100 MB and the ISO9660 `CD001` magic at
sector 16. The guest step chained behind it
([`harness/scripts/iso-e2e.sh`](harness/README.md)) proves more, but not the
same thing for each cell:

- **The 76 TunaOS cells (`qualify: true`)**: a green cell proves a browser
  build and a live boot under QEMU. An installer walkthrough also runs, but it
  is advisory. A green cell does not prove an encrypted install or a reboot.
  Only `strict_roundtrip_test` with `strict_install_mode=both` proves those.
- **The two reference cells (`bluefin-dakota`, `aurora-stable`)**: a green cell
  also proves a LUKS install and a reboot of the installed system.

The `full-matrix-report` job joins all cells of a sweep into one dated table in
its step summary, its log and the `full-matrix-report-*` artifact. It also runs
after a cancelled sweep. A planned cell that left no result shows `no result`.

The browser app refuses to build an edition that
`app/public/catalog-snapshot.json` does not qualify. That cell is red, but the
report shows its browser build as `gated`, not `fail`, unless the run was
dispatched with `diagnostic_unqualified`. Two lists above the table separate the
gated editions from those that failed although qualified. The second list also
takes every other red cell, for example an unqualified edition that fails in a
diagnostic run; its entry names the catalog status. Start with the second list.

**Diagnose each red cell as a new finding, and do not "fix" it by raising
budgets.** The two engine bugs that once made this job mostly red (a layer
fetch hang and the wasm32 4 GiB ceiling) are fixed
([tacklebox#156](https://github.com/tuna-os/tacklebox/issues/156)).

## Concurrency is tuned, not boilerplate

Dispatch runs get their own group keyed on `run_id` so a sweep neither cancels
nor is cancelled — a shared branch key once wiped six cells mid-pull as "The
operation was canceled", and the sweep taught us nothing about those bases.
Everything else groups on `head_ref || ref`, after tacklebox piled up 26+ stale
Renovate-rebase runs and starved the shared macOS/Windows pool
([tacklebox#139](https://github.com/tuna-os/tacklebox/issues/139)).

## Deploys are automatic on `main`

The `deploy` job publishes **both** `iso.tunaos.org` (`app/`) and
`relay.tunaos.org` (`worker/`) via wrangler on every push to `main`, after
`node-tests`, `e2e` and `wasm` pass. A change
to `worker/cors-shim.js` is a production change to the relay every browser
build depends on.

## Checks

```bash
cd native && go vet ./... && go test -race ./...   # needs the GUI toolkit headers
just test                                          # the required qualification-contract check
just test-harness                                  # the strict harness tests, same check
cd e2e && npx playwright test --grep-invert @full  # the e2e inspect tier
```

`native-linux` installs `libgl1-mesa-dev xorg-dev libxxf86vm-dev
libwayland-dev libxkbcommon-dev` before vetting; without them the Go build
fails on missing X11 headers rather than on anything in the code. Packaging
recipes live in `native/justfile` — note the Windows cross-build warning
there about leftover `CGO_CFLAGS`/`CGO_LDFLAGS` from a native Linux Fyne
build producing "cannot find -lX11" errors that have nothing to do with
Windows.
