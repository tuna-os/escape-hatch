# Changes in tuna-os/iso-builder since the import

This tree was imported from tuna-os/iso-builder at `b5b78ae`, which is
`b7774cf` (#697) on its `main` plus the move commit (#698). That repository kept
merging changes. This page lists each one, up to `ad1fb3b` (#826), compared on
2026-12-23. Numbers without a repository name are pull requests of
tuna-os/iso-builder.

| Status | Meaning |
|---|---|
| ported | The change, or an equal one, is in this repository. |
| to port | It is missing here and belongs here. A later pull request brings it. |
| not needed | It must not come here. The reason is in the table. |
| deferred | It waits for something else. The reason is in the table. |

Rules for each port:

- Do not copy catalog files or `worker/cors-shim.js` from the old repository.
  The versions here are newer: they hold targets back and allow
  `razorfinos-org`.
- Keep the rule that `offer.app` of the snapshot holds a target back
  ([QUALIFICATION.md](QUALIFICATION.md#targets-on-hold)), and the receipt
  producer names.
- Change the status in this page in the same pull request.

## The page and the browser engine

| Change | Status | Note |
|---|---|---|
| #813 ask for a 32 GB USB stick | ported | With this page. |
| #814 link the app to the latest Escape Hatch release | ported | With this page. Adapted: the page here also links `SHA256SUMS`, so `latestChecksumsUrl` keeps the file and its checksums on one release. The aarch64 Flatpak keeps its pinned link, because a release can leave it out. A full Windows release here can also become `releases/latest`, so the deploy script leaves out the latest links unless `latest` is the chosen app release. |
| #808 read releases from the renamed repository | ported | tuna-os/escape-hatch#466. The fallback to old tuna-os/iso-builder releases stays here. |
| #770 align write-medium with tacklebox v0.2.0 | ported | tuna-os/escape-hatch#698. Checked against the commit that `native/go.mod` pins. Adapted: the page closes the saved file only after the result matches the catalog pin. Not run with the real installer image. |
| #772 keep the legacy build off for pinned cells, report stream storage limits | ported | tuna-os/escape-hatch#698. The labelled fallback of #786 replaces the switch-off where this browser can build. A target on hold keeps its own text. |
| #786 pin verified installer images, keep the old ISO build as a labelled fallback | ported | tuna-os/escape-hatch#698. Only the fallback in the page. The USB stick size stays at 32 GB (#813). Not brought: `scripts/pin-installer-images.py`, its workflow and `scripts/installer-images.json`. That script finds and verifies new pins, and drops a pin with no verified image. `scripts/carry-installer-pins.py` here only keeps the committed pins when the catalog refreshes, and `scripts/start-strict-runs.py` starts strict runs, not pins. |
| #781 response headers (CSP) and the inline quick-init script in a file | ported | Adapted: the e2e suite here serves the page with these headers (`e2e/serve.py`). |
| #826 keep the layer cache on when Chromium caps the reported free space | ported | tuna-os/escape-hatch#700. |
| #783 `catalog.js` | to port | Module split of `app.js`. Port the split in order, after #770 and #772. |
| #785 `image-ref.js` | to port | Module split. |
| #788 `relay.js` | to port | Module split. |
| #789 `iso-output.js` | to port | Module split. |
| #791 `wasm-engine.js` | to port | Module split. |
| #793 `package-search.js` | to port | Module split. |
| #794 `ddi.js` | to port | Module split. |
| #796 `share-url.js` | to port | Module split. |
| #797 `operation-state.js` | to port | Module split. |
| #798 `verify-catalog.py` reads the builder configuration, not `app.js` | to port | After the module split. |
| #800 the native catalog test does not read `app.js` | to port | After the module split. |
| #343 LZ4 compression choice | deferred | Not merged: tuna-os/escape-hatch#668 records it as an open draft. Look at it again when it is finished. |

## Catalog

| Change | Status | Note |
|---|---|---|
| #656 periodic catalog sync | not needed | `iso-builder-catalog-refresh.yml` refreshes the catalog here. The snapshot here is newer. |
| #723 add `marlin:pantheon` | not needed | The catalog and `e2e/editions.json` here have it. |
| #787 pin the `albacore:gnome` installer image | not needed | This target is held back. The pin must come from the tooling here after the hold ends. |
| #817 pin the `bonito:tuna` installer image | ported | tuna-os/escape-hatch#570. |

## Deploy, CI and the strict guest

| Change | Status | Note |
|---|---|---|
| #721 run wrangler from the lockfiles | ported | The deploy job runs `npm ci` and `npx --no-install wrangler deploy` in `app/` and `worker/`. |
| #720 run the relay worker tests and gate the deploy on them | ported | tuna-os/escape-hatch#702. The `node-tests` job runs `just test-node`, and `deploy` needs it. |
| #722 report-only clone-report job | ported | tuna-os/escape-hatch#702. Adapted: the job calls `scripts/clone-report.py` without `just`, so it installs no package, and the script asks git for paths relative to `iso-builder/`. |
| #738 test the `safedrives` module, start the Go jobs on its changes | ported | tuna-os/escape-hatch#702. A change in `safedrives/` starts the `safedrives` job and the three `native` jobs. |
| #779 `safedrives` vet and tests on each native OS | ported | With #738. |
| #725 weekly govulncheck, Go 1.27.4 | ported | tuna-os/escape-hatch#702. Only the scan of `iso-builder/native`, as one more entry in `govulncheck.yml`. The Go and govulncheck versions stay those of this repository. `golang.org/x/image` moved to v0.43.0: the scan found four reachable vulnerabilities in v0.24.0. |
| #765 save caches only on `main` | ported | tuna-os/escape-hatch#702. Only the Playwright browser cache: each job restores it, and `e2e` saves it on a push to `main`. tuna-os/escape-hatch#365 did the Go caches. |
| #711 reclaim more hosted disk, warn when a large ISO does not fit | ported | tuna-os/escape-hatch#702. Ported with #771, #774, #775 and #780, as their end state: `just hosted-disk-reclaim` and `just hosted-disk-check`. The route ran on a hosted runner up to the booted guest in [run 51328347637](https://github.com/tuna-os/escape-hatch/actions/runs/51328347637). That cell failed before the installation, so a full installation was not reached. |
| #771 verify the strict ISO without a second copy | ported | tuna-os/escape-hatch#702. `verify --consume`. |
| #774 reclaim and check disk in strict-reuse | ported | tuna-os/escape-hatch#702. |
| #775 fail fast when a hosted runner lacks disk | ported | tuna-os/escape-hatch#702. The check is an error, not the warning of #711. |
| #780 consume the ISO while splitting it | ported | tuna-os/escape-hatch#702. `split --consume-source`, only on the strict route. |
| #784 failure summary at the end of a failed job | ported | tuna-os/escape-hatch#702. Ported in the end state of #825. Adapted: the guest step gets the id `verify-guest`, and the wiring test parses the workflow YAML. |
| #825 show the real build error in that summary, record the 2026-12-22 sweep | ported | tuna-os/escape-hatch#702. Only the summary fix came over, with #784. The sweep record belongs to the old repository. |
| #806 dated full-matrix result table, bounded guest check | ported | tuna-os/escape-hatch#702. Ported in the end state of #816. Adapted: the harness output and the excluded sockets are under `RUNNER_TEMP`, artifact paths start with `iso-builder/`, and the docs count the 78 editions here. The old sweep results did not come over. No sweep has used the report here yet. |
| #816 report cancelled sweeps and catalog-gated editions | ported | tuna-os/escape-hatch#702. With #806. Adapted: `STALE_DISPATCH_HOURS` works beside `REAP_WORKFLOW_PREFIX`, which only this repository has. |
| #790 check the published live overlay for every target | ported | tuna-os/escape-hatch#702. Adapted: only the text of the comments and of `QUALIFICATION.md`. No full-matrix cell has run the check here yet. |
| #801 report unpinned installs in privileged jobs | ported | tuna-os/escape-hatch#702. The pin guard of this repository, `.github/scripts/test_pinned_installs.py`, takes the place of the old script and now also reads npm, Go and Cargo installs. The Codecov upload moved to `native-coverage`, so `native-linux` has no OIDC token. `iso-builder-ci-reaper.yml` did not change. |
| #804 enforce hashed installs in privileged jobs | ported | tuna-os/escape-hatch#702. With #801. The pin guard here already enforces hashes for pip in privileged jobs, so the old script, its fixtures and its requirements files did not come over. Privileged jobs may use only `npm ci` from npm, Go and Cargo. |
| #782 Auto-QA tuning policy | deferred | The policy names the checks of the old repository. A maintainer must decide if this repository wants one. |
| #745 remove Cloudflare R2 from the workflows | ported | tuna-os/escape-hatch#201. |
| #760 remove the STE prose linter | ported | tuna-os/escape-hatch#289. |
| #706 untrack Python bytecode | ported | tuna-os/escape-hatch#67. |
| #824 remove the deploy job | not needed | It makes this repository the only deployer, so the job here must stay. |

## Strict harness

#724 moved the strict harness from tuna-os/tunaOS into the old repository. It is
in `harness/` here, with every later fix. `harness/README.md` compares it with
tunaOS `main`. No full strict run has used this copy yet.

| Change | Status | Note |
|---|---|---|
| #724 move the harness, fix the Pantheon welcome subtitle | ported | With tuna-os/iso-builder#745, which drops an R2 key from `harness/tunaos.toml`. Adapted: receipts name tuna-os/escape-hatch as the harness repository, and the diagnostic LUKS run checks the harness against the run's own commit. |
| #726 accept misread slashes in the summary target | ported | With #724. |
| #731 read the Pantheon erase warning like the target card | ported | With #724. |
| #732 accept the 34px Install label of Pantheon | ported | With #724. |
| #734 recognise the progress page of `marlin:pantheon` | ported | With #724. |
| #740 recognise the completion page of `marlin:pantheon` | ported | With #724. |
| #742 pass the `tunaos.e2e` credential on every QEMU boot | ported | With #724. |
| #769 expect btrfs on summary cards that are not EL | ported | With #724. |

## The native app (`native/`) and `safedrives/`

| Change | Status | Note |
|---|---|---|
| #735 accept the VM console WebSocket only from its own origin | ported | Goes with #736. |
| #736 forward guest SSH on loopback only, no helper VM monitor | ported | Both parts: `native/exec_darwin.go` and `harness/scripts/iso-e2e.sh`. |
| #803 fetch the pinned tacklebox commit by SHA | ported | macOS and Windows share one clone script. It fetches the commit by SHA. |
| #802 fuzz targets for the disk and image parsers | ported | The import had no fuzz targets. |
| #773 Xvfb walkthrough as a smoke gate | ported | In `native-linux` of `iso-builder-ci.yml`. |
| #776 drive selection state machine | ported | |
| #777 noVNC vendor manifest and integrity check | ported | |
| #778 drive operation controller | ported | After #776. Adapted: without the unused `BootCheckSupport` port. |
| #759 Go 1.27.5 | ported | tuna-os/escape-hatch#184. |

## Desktop writer (`desktop/` in the old repository)

| Change | Status | Note |
|---|---|---|
| #698 move the desktop writer out | not needed | The import already has this change. |
| #717 harden the launch link input | ported | The Linux, macOS and Windows apps here accept an image only from the registry and organization of the catalog image. tuna-os/escape-hatch#136 did Linux. |

## Dependency updates

Renovate updates this repository on its own, so do not copy these versions.

| Change | Status | Note |
|---|---|---|
| #700, #708, #713, #729 wrangler | not needed | Renovate. |
| #715 @playwright/test | not needed | Renovate. |
| #699 zizmor-action, #733 setup-node | not needed | Renovate. |
| #703 Windows SDK build tools, #712 xunit runner | not needed | Renovate. The projects are not in this tree. |
| #702 tacklebox v0.2.0 | not needed | `native/go.mod` pins a newer commit. |
| #716, #739 golang.org/x/crypto, #728 fyne | not needed | Renovate. |
| #746 all non-major dependencies | not needed | Renovate. |

## Documentation

| Change | Status | Note |
|---|---|---|
| #701 split a paragraph in the quick start | ported | The text here has the split. |
| #710 do not count editions in the blank-only warning | ported | `docs/browser-qualification-integration-plan.md`. |
| #719 document the `runner` input and strict-reuse | ported | `README.md`. Adapted: the workflow names of this repository. The disk comparison before the round trip came later, with #711. |
| #756 correct the desktop writer release status | ported | `ROADMAP.md`. Adapted: links this repository and its latest `signing.json`. |
| #812 link Escape Hatch and its latest release | ported | `README.md`. The "development moved" notice is not needed here. |
| #744 Hive guidance for other agents | ported | The root `AGENTS.md` has it. |
