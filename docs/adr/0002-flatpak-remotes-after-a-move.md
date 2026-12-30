# ADR 0002: a move keeps the Flatpak remotes, and tunaOS accepts extra ones

- Status: accepted, not implemented (2026-12-30)
- Issue: [#1013](https://github.com/tuna-os/escape-hatch/issues/1013),
  [tunaOS#5972](https://github.com/tuna-os/tunaOS/issues/5972)
- Ruled on the maintainer's behalf in the triage of #1013

## Context

The Linux app was installed from a `.flatpak` bundle and then moved Fedora Cloud
to `ghcr.io/tuna-os/bonito:gnome`. On the new system
`tunaos-branding-contract.service` failed (runs 52846074843 and 52846077946, as
reported in #1013):

```
FAIL: [flatpak.remotes] system remotes [flathub ...;flatpark ...;mediawriter-origin ;] != configured [flathub ...;flatpark ...;]
```

The cause has three parts.

- A bundle install leaves an origin remote for the app,
  `mediawriter-origin`. Here it is a system remote with no URL. The
  [bundle build command](../../linux/README.md#build-the-flatpak) gives the URL
  of the runtime repository, but none for the app.
- The system Flatpak installation is in `/var/lib/flatpak`. The move carries
  `/var`, so the remote and the app arrive on the new system.
- `check_flatpak_remotes` in
  [`verify-branding-runtime.sh`](https://github.com/tuna-os/tunaOS/blob/main/build_scripts/checks/verify-branding-runtime.sh)
  wants the list of system remotes to equal the list that the image configures.
  It was read at tunaOS revision `7e5708e5`.

Thus any system remote that a user added fails the check too. This follows from
the code. No run shows it.

## Options

| Option | For | Against |
|---|---|---|
| 1. tunaOS accepts extra remotes | A move keeps what the user had, from this app or from any other source. | The check no longer finds an extra remote that an image adds at run time. |
| 2. tunaOS ignores only remotes with no URL | A small change. It clears the reported failure. | A remote that the user added, with a URL, still fails the check. |
| 3. The move deletes the remote | tunaOS does not change. | The installed app loses its origin. It clears only this one remote. The move changes what the user had. |

## Decision

Option 1. The move code does not change.

The runtime check must:

- pass when the system has every expected remote, plus other remotes;
- fail when an expected remote is missing, or has another URL;
- fail when a remote points at Fedora, whether it is extra or not.

The build check,
[`verify-flatpak-remotes.sh`](https://github.com/tuna-os/tunaOS/blob/main/build_scripts/checks/verify-flatpak-remotes.sh),
is a separate script and stays strict. It guards what an image ships.

## Consequences

- The change is in tuna-os/tunaOS: `check_flatpak_remotes`, with both cases in
  `tests/bats/test_branding_runtime.bats`.
- A move from a system that has a Fedora system remote still fails the check.
  This is intended here: a TunaOS system has no Fedora Flatpak remote
  ([tunaOS#5526](https://github.com/tuna-os/tunaOS/issues/5526)). What a move
  should do with such a remote is not decided. No such move is run.

## Proof

A passed app-driven move is **unproven**. It counts only with a run id, after the
tunaOS change is in the image and that image has run in a VM.
