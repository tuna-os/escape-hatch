# Escape Hatch for macOS (Swift package `Bootsahi`) — partially CI-verified

One app, two modes, with the pages and words of the Linux app
([`linux/tunaos_media_writer/`](../../../linux/tunaos_media_writer)). Change
both together. The start page asks what to do:

- **Move This Computer to a New System** — the Bootsahi flow. D3 from
  [`docs/DESIGN.md`](../../docs/DESIGN.md): a SwiftUI app driving the
  forked asahi-installer backend (D2) over its `--json` stdio protocol. This
  repository owns that protocol in
  [`docs/D2-JSON-MACHINE-MODE.md`](../../docs/D2-JSON-MACHINE-MODE.md).
  [`scripts/test-backend-contract.sh`](../../scripts/test-backend-contract.sh)
  pins the backend fork and revision (`BACKEND_REPO`, `BACKEND_REV`). The
  next page carries the hardware gate (`HardwareGate`): an unlisted model sees
  the gate's refusal and can go no further; a listed model must acknowledge its
  caution first.
- **Write a USB Installer** — always available, on any Mac this app runs on.
  The app never writes anything itself: it spawns the bundled
  `tunaos-media-helper` and reads its JSON Lines events
  ([`helper/PROTOCOL.md`](../../../helper/PROTOCOL.md)). The list is the signed
  [Bootables](https://bootables.org) catalog (`listings`). Its first page has
  two parts. **For This Mac** shows the tested Mac systems, on a listed model
  only, and leads to the check of this Mac. **For a Different Computer** shows
  the catalog, whose systems are for an Intel or AMD PC or an ARM PC. A
  system's page asks which one the stick is for (`listings --all-platforms`,
  then `--platform` on `check-image` and `build`). A link names none, so it
  gets the Intel or AMD build. The window starts
  neutral and takes the logo and color of the system that the user picks
  (`Views/Brand.swift`, `BrandLook.swift`). **Use Your Own Image** under the list takes an
  image and the GitHub repository that must have signed it, with the rules of
  the Linux app ([`linux/README.md`](../../../linux/README.md#your-own-image)).
  A stick made this way on a Mac is unproven: the tests use a fake helper.
  When `AllowedImages` is set, the
  app offers only the builder for TunaOS images. Choose → USB stick
  → Create → Done. A catalog target is built with `build --target`; a link
  that names a prepared installer cell is staged with
  `medium --cell REF --out <Caches>/org.tunaos.MediaWriter/staged.img`. The
  staged file is then written with `write --iso <staged> --device ID` through
  `osascript … with administrator privileges` (events and cancel go through
  `--events`/`--cancel-file`). A job succeeds only when the helper sent
  `done` **and** exited 0; exit 130 is a cancel. A link's `digest` must
  equal the staged manifest, or nothing is written.

`tunaos-media-writer://build?target=ID[&cell=REF&digest=sha256:…]` links and
`--target ID` open the writer on that target and wait on the USB-stick step
(PROTOCOL.md "Opening the app on a target"); they never start a write. A link
is refused while the Mac install is repartitioning or waiting for recoveryOS.
The scheme is registered by `CFBundleURLTypes` in
[`Packaging/Info.plist`](Packaging/Info.plist) and handled by `onOpenURL`.

The bundle is named and displayed "Escape Hatch"
(`org.tunaos.MediaWriter`); the Swift package, product and executable stay
`Bootsahi`.

**Written with no local Swift toolchain** — no macOS host in the environment
that produced it. CI builds and tests it on GitHub-hosted runners with
[`macos-bootsahi-app-build.yml`](../../../.github/workflows/macos-bootsahi-app-build.yml).
The workflow runs on pushes to `main` and on PRs that change `macos-app/**`,
`helper/**`, the packaging scripts or the workflow itself.
It uses `macos-15` with a pre-6.2 Swift toolchain and a macOS 13 deployment
target, and `macos-26` for the Swift 6.2+ Liquid Glass path. To run it on
`main` by hand, use
`gh workflow run macos-bootsahi-app-build.yml -R tuna-os/media-writer --ref main`,
or the Actions tab. The first CI run was on `macos-14` (Xcode 15.4, Swift
5.10): **`swift build` succeeded and all 8 tests in
`BackendEventDecodingTests` passed**, with zero compiler warnings. That
proves the Codable models, the protocol round-trip,
and the SwiftUI view graph all type-check and link. It does **not** prove:
the app actually launches and shows a window, `InstallerProcess` correctly
drives a real `python3 main.py --json` subprocess, or any of the recoveryOS/
disk/Wi-Fi flows behave right on real hardware — none of that is exercised
by `swift build`/`swift test` in CI.

The `package` job in the same workflow builds the shipped app: the helper
binaries (`scripts/build-media-helper.sh`: `tunaos-media-helper`,
`tunaos-media-engine`, `tunaos-media-write-medium`, each universal), the
universal app bundle with them in `Contents/MacOS`
(`scripts/build-app.sh`), and `TunaOS-Media-Writer-macOS.dmg`
(`scripts/make-dmg.sh`), plus `signing-macos.json` for the release.
`release.yml` can call it with `package_only: true`.

## Screenshots

<img src="https://raw.githubusercontent.com/tuna-os/media-writer/refs/heads/screenshots/macos/walkthrough.gif" width="480" alt="A walkthrough of the install screens">

CI renders each screen from fixtures. The
[screenshots branch](https://github.com/tuna-os/media-writer/tree/screenshots#macos-app-swiftui)
has the newest set from `main`.

## Build and package

From `macos/`, with Xcode and Go:

```sh
(cd macos-app/Bootsahi && swift test)        # unit tests; the writer's run the fake helper
scripts/build-media-helper.sh                # macos-app/Bootsahi/build/helper/*
scripts/build-app.sh                         # macos-app/Bootsahi/build/Escape Hatch.app (ad-hoc signed)
scripts/make-dmg.sh                          # macos-app/Bootsahi/build/TunaOS-Media-Writer-macOS.dmg
```

Development switches: `--fake-helper PATH` uses
[`Fixtures/fake-helper.sh`](Fixtures/fake-helper.sh) instead of the bundled
helper (writes then go through the events-file path, unprivileged, no
password prompt); `--catalog-base-url URL` is passed to `helper catalog`.

## First things to do on the real Mac

1. `cd macos-app/Bootsahi && swift run` — confirm the app actually launches
   and the start page renders (CI proves it compiles, not that it runs).
2. Point `InstallerProcess` at a real `python3` + the fork's `src/main.py`
   and confirm one real `ask`/`answer` round-trip before building out the
   rest of the flow.
3. Write a stick from
   `tunaos-media-writer://build?target=bonito%3Agnome%3Alinux%2Famd64`
   with the packaged app, and check the helper's `done` shows
   `"verified":true`.

## What exists

- `Models/` — `BackendEvent`/`BackendAsk`/`BackendMessage`/`JSONValue`
  mirror `docs/D2-JSON-MACHINE-MODE.md` exactly (by hand — no shared schema/codegen
  with the Python side yet). `InstallConfig` mirrors
  `components/bootsahi-agent/install-config.schema.json` in this same repo
  (also by hand, also needs to be kept in sync manually).
- `Backend/InstallBackend.swift` — finds the backend and its Python, and says
  whether an install can start.
- `Backend/InstallerProcess.swift` — spawns `python3 main.py --json`,
  streams stdout line-by-line into decoded `BackendEvent`s, writes
  `BackendAnswer` lines back to stdin.
- `Backend/InstallConfigWriter.swift` — resolves the backend's ESP PARTUUID
  with `diskutil`, mounts it if needed, and atomically writes
  `asahi/install-config.json` after verified backend success.
- `ViewModel/InstallFlowViewModel.swift` — the install wizard's state machine.
- `ViewModel/AppModeModel.swift` — which screen shows (start page,
  check of this Mac, install, write), the install choice's gate, and link routing.
- `Views/` — one view per install step (catalog, options, disk-slider/
  progress, recoveryOS walkthrough), `ModeChooserView`
  (start page and check; the check page shows `MacCompatibility` through
  `MoveCompatibilityView`, and no real Mac has proven its results), and
  `WriteFlowView.swift` (the writer's four steps).
- `Models/AppResources.swift` — finds `catalog.json` and
  `supported-models.json` in `Contents/Resources` in the .app, and in
  SwiftPM's resource bundle only under `swift run`/`swift test`.
- `Models/ManagedPolicy.swift` — the organization's policy from managed
  preferences (forced keys only): it turns off either mode, limits and
  preselects install images, and refuses links when the writer is off.
  Administrators: [`docs/managed-preferences.md`](../../docs/managed-preferences.md).
- `Sources/MediaWriterCore/` — the writer without UI, a separate library
  target: helper event models and the JSON Lines parser
  (`HelperEvents.swift`, `JSONLines.swift`), helper launching incl. the
  administrator prompt (`HelperClient.swift`), the flow as a pure reducer
  (`FlowState.swift`) and its side effects (`FlowController.swift`), link
  parsing (`LaunchLink.swift`) and the writer's strings. Apache-2.0, copied
  from the Escape Hatch macOS app (iso-builder `desktop/macos`); each
  file keeps its Apache notice and says what changed, and
  [`LICENSE-APACHE-2.0`](LICENSE-APACHE-2.0) is shipped in the app.

## The install backend in a development build

`scripts/build-app.sh` puts no installer backend in the app. No release may
contain it before the hardware checks in [`ROADMAP.md`](../../ROADMAP.md) pass,
and `scripts/test-install-backend.sh` fails if a workflow adds it. For a
development build on Apple silicon:

```sh
M1N1_STAGE1=m1n1.bin INSTALLER_DATA=installer_data.json \
  scripts/build-install-backend.sh /tmp/asahi-installer
BACKEND_DIR=/tmp/asahi-installer scripts/build-app.sh
```

The first script takes asahi-installer at the revision that
`scripts/test-backend-contract.sh` pins, and a pinned Python from
python-build-standalone, whose checksum it checks. You supply the m1n1 stage 1
and the `installer_data.json` from `make-payload.sh`. The result adds about
31 MB to the app.

`Backend/InstallBackend.swift` selects what runs:

| Part | Order |
|---|---|
| `main.py` | `BOOTSAHI_BACKEND_MAIN`, then the bundle |
| Python | `BOOTSAHI_PYTHON_PATH`, then the bundle, then `/usr/bin/python3` |

The bundled backend gets a fixed environment and starts in a new private
directory, because it writes `installer.log` where it starts. It does not start
without root, so the install choice stays off in this build too. To test the
protocol without root, set `BOOTSAHI_BACKEND_MAIN`.

Proven on an M1 MacBook Air: the app signs ad hoc with the backend in it. The
bundled Python imports the backend and, started by a test script, reaches its
first question. The signature
is still valid after that run. Not run: a Developer ID signature with the
hardened runtime, notarization, and any step after the first question.

## What's deliberately left as a TODO, not invented

- **Administrator rights for the install.** The backend needs root, and the
  app has no safe way to give it root yet. The bundled backend does not start
  without root. [ADR 0002](../../docs/adr/0002-elevated-install-backend.md) has
  the design and the decision it needs.
- **catalog.json source.** `Resources/catalog.json` and
  `docs/harness-results.json` are generated by `scripts/sync-catalog.py`
  from the monorepo's `../catalog/catalog.json`. `scripts/validate-catalog.sh`
  (selftest lint job) fails when they drift, and fails a `verified: true`
  entry that has no clean record (#104). The harness evidence is still
  entered by hand in the shared catalog (#70).
- **The backend in a release.** The released DMG has no backend, so the
  mode chooser turns off the install choice and says why, and the app refuses
  migrate links. The USB writer still works.
- **SoC-generation gate** (M1/M2 only) — `HardwareGate` accepts only the
  `hw.model` values listed in `Resources/supported-models.json` (the M1 and M2
  rows of Asahi's device list) and refuses every other model, including
  unknown and future ones. Each listed model has a caution text that the user
  must acknowledge before Continue is enabled.
- **Wi-Fi SSID prefill from the current macOS network** (DESIGN.md D4,
  `SystemConfiguration`) — `OptionsView.swift` has a plain manual field.
- **Real disk-space slider bytes**, notarization, and the recoveryOS
  walkthrough's actual illustrations/QR code — all D4 polish, not attempted
  here beyond a labeled placeholder.
