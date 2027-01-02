# Bootsahi release roadmap

This roadmap turns the existing Apple Silicon installer prototype into a
versioned product without weakening the hardware-safety gate in
[`docs/TESTING-CHECKLIST.md`](docs/TESTING-CHECKLIST.md). A green build is
necessary, but it is not evidence that repartitioning and installation are
safe on a real Mac.

## Current baseline (September 2026)

- The payload, first-boot agent, machine protocol, and recovery walkthrough
  have automated coverage.
- The SwiftUI app compiles and tests on a hosted macOS runner, but the complete
  flow has not been run on real Apple Silicon hardware.
- `bonito` and `grouper` are the only catalog entries currently recorded as
  harness-verified, and both point at GNOME. No other desktop lane is built for
  Apple Silicon in either variant.
- The catalog is a hand-maintained allowlist. `verified` records a cosign
  identity check made once, on 2026-07-30; it does not assert that the lane is
  still producing builds. As of 2026-09-02 `grouper:gnome-asahi` last built on
  2026-09-01 and `bonito:gnome-asahi` last built on 2026-08-16, while other
  `bonito` lanes continued to build through 2026-09-02.
- The repository has no version tag, GitHub Release, or downloadable notarized
  application.
- Destructive Mac testing remains on hold pending the ordered hardware checks,
  and no Apple Silicon machine or hosted equivalent is currently committed to
  the run that clears the hold.

## Alpha: one reproducible, hardware-verified install

Alpha is the next release target. It is ready only when all of these outcomes
have durable evidence linked from the release notes:

- [ ] Commit the hardware capacity the rest of this list depends on: name the
      owner of the destructive run, choose between a maintainer-owned Mac with
      a documented sacrificial disk and hosted Apple Silicon capacity, and set
      a target date. Every gate below is blocked on this one, so it is stated
      first. If neither path is reachable, record that here as the current
      release status rather than leaving Alpha open-ended.
- [ ] Run the non-destructive hardware checklist: app launch, backend JSON
      round trip, app-to-backend control, and install-config handoff.
- [ ] Complete one controlled end-to-end install on a supported M1 or M2 Mac,
      including recoveryOS blessing, first boot, and a successful boot into a
      harness-verified image.
- [ ] Confirm the installer refuses unsupported Macs and unverified catalog
      entries before making disk changes.
- [ ] Replace the hand-maintained catalog trust bit with CI-generated harness
      evidence, and have the same job establish currency alongside provenance
      under the catalog currency contract below. #70 closed when #104 added
      only an interim guard: `scripts/validate-catalog.sh` checks each
      `verified: true` entry against the hand-written
      `docs/harness-results.json`. CI generation is still to do.
- [ ] Give the install backend root rights safely. This needs a Developer ID
      and a decision ([ADR 0002](docs/adr/0002-elevated-install-backend.md)).
      Until then, the bundled backend does not start without root.
- [ ] Put the backend in the release app (`BACKEND_DIR` in `build-app.sh`),
      only after the hardware checks above pass. It is off by default, and a
      CI check keeps it out of the workflows.
- [ ] State that Alpha ships GNOME only, so single-desktop coverage is a
      recorded scope decision rather than an unexamined default.
- [ ] Publish a signed and notarized DMG, checksums, supported-host statement,
      known limitations, recovery guidance, and the exact tested image digest.
      The DMG is the macOS download route. The Mac App Store cannot carry the
      app ([ADR 0003](docs/adr/0003-mac-app-store.md)).
- [ ] Tag the same commit used to build the artifact and publish it as the first
      GitHub prerelease.
- [ ] Spike: build the payload from the CI-qualified installer medium
      (`make-payload.sh --from-medium`) instead of `bootc install`. Blocked:
      tunaOS lists `bonito:gnome-asahi` and `grouper:gnome-asahi` as
      supported medium cells, but it publishes no installer image yet.
      The pass check is `test-bootstrap-boot.sh` booting that payload to its
      live session.

Until these checks pass, documentation should call the project a prototype
and should not direct users to perform a destructive install.

## Beta: repeatability beyond the first machine

Beta demonstrates that Alpha was not a one-machine success:

- [ ] Repeat the install on a second supported hardware model and from a clean
      macOS host meeting the documented minimum version.
- [ ] Exercise failure and recovery paths after partitioning without damaging
      the neighbouring macOS installation.
- [ ] Publish a compatibility matrix for tested Mac models, macOS hosts,
      catalog images, and installer versions.
- [ ] Decide the desktop coverage target. Both catalog variants build `base`,
      `cosmic`, `gnome`, `kde`, `niri`, and `xfce` lanes, but only `gnome` has
      an Apple Silicon counterpart, so Mac users have no desktop choice and the
      COSMIC, KDE, Niri, and XFCE installer frontends cannot be reached from
      Apple Silicon at all. Name the desktops Beta adds, or state that Beta
      adds none. Each added desktop needs an asahi build lane in the variant
      repository, a catalog entry, and its own hardware evidence, so treat the
      build lanes as a tracked dependency rather than an assumption.
- [ ] Add an artifact promotion policy so only a tagged, hardware-qualified
      build is presented as the recommended download.
- [ ] Establish a release owner and response path for installation failures.

## Stable: supported upgrade and recovery lifecycle

Stable requires a supportable lifecycle, not only a successful fresh install:

- [ ] Document and test upgrade compatibility for the app, bootstrap payload,
      catalog schema, and installed operating system.
- [ ] Validate recovery or safe retry after each destructive boundary in the
      install flow.
- [ ] Define the supported release lifetime and deprecation policy for Mac
      models, macOS host versions, catalog entries, and desktop lanes.
- [ ] Record release health signals: successful hardware sweeps, confirmed
      installs, installation failures by stage, and time to recovery.

## Later: move this Mac to Linux

A design for a full move to Linux is in [`docs/MIGRATION.md`](docs/MIGRATION.md).
It covers Intel Macs and Apple silicon, and the export of user data. The
work starts after this design gets a review. It does not change the Alpha
gates above.

Phase 1, app side ([#141](https://github.com/tuna-os/media-writer/issues/141)).
The code is in [`macos-app/MacMove`](macos-app/MacMove), and the
`macos-move` workflow tests it:

- [x] The Mac profile and the generation class (Intel with no T2, Intel with
      T2, Apple silicon, virtual). The class comes from `SPiBridgeDataType`
      and `kern.hv_vmm_present`, never from `hw.model` alone. The app refuses
      a virtual Mac outside Drive mode.
- [x] The space planner with a dry run. Copy-in is the default. Bridge mode
      comes only when the space is too small (D2). macOS keeps 38 GB free.
      If even bridge mode does not fit, the planner refuses and gives the
      shortfall.
- [x] The rehearsal on a disk image. The app runs the real
      `diskutil apfs resizeContainer` with TUNAESP and TUNABOX on an APFS
      image. A shrink refuses a container that is not on the named disk.
- [x] Exporter v1 into the box, in the Windows layout with a
      `source: macos` manifest (D3): the user folders, Firefox, Chrome
      bookmarks and history, the fonts that the person added, the wallpaper
      that the person added (D14), dark mode and accent, the current Wi-Fi
      network (D8), the account details and the app bundle IDs.
- [x] The Linux import job. It mounts the box image from each runner and
      runs the wootc importers against it, with no change to them.
- [ ] The UI. The first screen for each generation is in Drive mode
      (`BOOTSAHI_MOVE_PROFILE`). The category list, the space slider and
      the Apple steps with pictures are not done.

## Opt-in step counts ([#1136](https://github.com/tuna-os/escape-hatch/issues/1136))

- [x] Counts of the steps that a person reaches, as in the Linux app
      ([`docs/funnel.md`](../docs/funnel.md)). Off until the person says yes.
      The code is `MediaWriterCore/Funnel.swift`, the tests are
      `FunnelTests` and `AppFunnelTests`, and none of them sends. The start page has the switch.
- [ ] Not counted: "try first", "replace the old system", the first start of
      the new system and "go back". The app has no such step, or it
      happens outside the run of the app.
- [ ] CI confirms the build and the tests on a Mac.

## Later: "Try first" in a window

[ADR 0004](docs/adr/0004-try-first-vm.md) proposes a Linux VM on macOS 13 or
later ([#1160](https://github.com/tuna-os/escape-hatch/issues/1160)). The
"Can this Mac try?" check and its fallback offers are in `MacMoveCore`
(`TryVMEligibility`), tested with fixtures only. The policy for shared folders
(`TryVMSharedFolders.swift`) is there too, tested with temporary folders. The
proposal of Linux apps for the Mac's apps, and the person's choice
(`TryVMApps.swift`), are there too. The app catalog has no data for each
architecture, so the caller must say which Flatpaks have no build for the guest.
That data is still missing. `TryVMPlan.swift` joins the pieces into a plan: the
guest architecture and image (arm64 stays arm64, x86_64 becomes amd64, with no
fallback to emulation, to another architecture or to an `-asahi` image), memory,
CPUs, a 40 GB sparse disk, the shared folders and the chosen Flatpaks. It holds
no carry-over share yet. Bootsahi now asks `VZVirtualMachine.isSupported` and
reads this Mac's memory and free disk space (`TryVMHost.swift`), and the
check page opens `TryCheckView`. It says whether this Mac can try and, when it
cannot, gives the reasons in plain words (`TryVMCopy.swift`) and the fallback
offers: a USB stick, install beside macOS, or keep macOS. A Mac that can try
now continues to `TrySetupView` (`TrySetupModel.swift`). It lists the systems
whose Linux image matches this Mac's architecture and says why the others are
refused, lets the person add shared folders (read-only at first, with
security-scoped bookmarks, and a switch for writing), proposes Linux apps for
the Mac's apps (`apps.json` is bundled in the app), and assembles a
`TryVMPlan`. The choices are not saved. The plan now leads to `TryVMView`
(`.tryVM`), which wraps `VZVirtualMachineView` with Start and Stop. `TryVMRunner.swift`
makes a private state folder with a sparse guest disk and an EFI variable store,
builds the `VZVirtualMachineConfiguration` from the plan (one virtio-fs share
per folder, with the read-only flag enforced by the host) and keeps the
security-scoped access balanced. The app is signed with the
`com.apple.security.virtualization` entitlement
(`Packaging/Bootsahi.entitlements`, passed to the bundle only). Start refuses,
and says so, until a guest has been put on the disk. Still open: the builder
VM that does that, carry-over to the direct start, and the proof on a real Mac.
No guest has been booted, and nothing has run on a real Mac. It does not change the Alpha gates
above.

## Catalog currency contract

A catalog entry is a recommendation to write a specific image to a user's disk,
so `verified` has to mean more than a signature checked once. An entry counts as
verified only while all of the following hold:

- The entry records the resolved image digest and the date of the build it came
  from, not only a floating tag. A floating tag hides a lane that has stopped
  producing, because the ref keeps resolving.
- The lane behind the entry has produced a dated build within the currency
  window. Set the window explicitly; the same job that regenerates the catalog
  enforces it.
- An entry whose lane has gone past the window is demoted out of `verified`
  rather than left in place, and catalog regeneration reports the demotion
  instead of silently republishing the frozen ref.
- Catalog regeneration fails loudly when it cannot establish either provenance
  or currency, so a stale allowlist cannot be shipped by omission.

The immediate case this rule exists for: on 2026-09-02, half the shipped catalog
was frozen. Restore `bonito:gnome-asahi` to the cadence the rest of that
variant's lanes run at, or drop it from the catalog until it is, so the
allowlist matches what is actually maintained.

## Decision log

Each release decision should link the exact CI runs, hardware checklist record,
artifact digest, catalog evidence, supported-hardware statement, and unresolved
risks. If a gate is waived, document the owner, rationale, user impact, and
expiry date in the release notes.
