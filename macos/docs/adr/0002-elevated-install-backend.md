# ADR 0002: How the app gives the install backend root rights

Date: 2026-12-29
Status: **Proposed**. It needs a decision about the signing identity. No
elevation is implemented.

## Context

asahi-installer needs root. It resizes APFS containers, writes to raw
partitions and runs `bputil` and `bless`. Its own `install.sh` starts it with
`sudo`. In `--json` mode it also needs a live stdin and stdout: it asks, and
the app answers ([D2 contract](../D2-JSON-MACHINE-MODE.md)). One of the answers
is the macOS password of an administrator.

The USB writer gets root through `osascript` and `do shell script … with
administrator privileges` (`HelperClient.swift`). That call gives no live stdin
or stdout. The writer gets its events from a file, and it needs no answers.

A design for the installer must meet these rules:

1. Root runs only code that the user's other processes cannot change.
2. No other process can read the answers or send its own.
3. No shell command contains text from the user or from a file.
4. Secrets are not in arguments, logs or files that others can read.

## Options

### A. osascript, with two FIFOs in a private directory

The root shell connects the backend to two FIFOs that the app made. This gives
a live stdin and stdout, but it breaks two rules:

- **Rule 1.** A user who drags the app to Applications owns it. A process of
  that user can change `main.py` or Python in the app before the person types
  the password. Root can copy the files to its own directory and check them,
  but the expected checksum also comes from the app. The app is ad-hoc signed,
  and anyone can make an ad-hoc signature, so nothing on the Mac proves which
  files are ours.
- **Rule 2.** The app must be able to open the FIFOs, so the user owns them.
  Each other process of that user can open them too. It can read the password,
  or answer a question about the disk.

### B. osascript starts a root process that connects back to a socket

The root process can check who is at the other end, but only against a signing
identity. With an ad-hoc signature it has nothing to check. Rule 1 fails as in
A.

### C. `AuthorizationExecuteWithPrivileges`

It gives a live pipe. Apple deprecated it in OS X 10.7, and it does not check
the program that it starts. Rule 1 fails as in A.

### D. A launch daemon, registered with `SMAppService`

The app contains a small daemon. macOS asks the person to approve it once in
System Settings, and `launchd` starts it as root. App and daemon talk over XPC,
and each checks the signature of the other. All four rules can be met. It needs
a Developer ID, because the checks compare the Team ID.

## Proposal: D

- **Start.** `SMAppService.daemon(plistName:)`, on macOS 13 or later. That is
  already the minimum version of the app.
- **Who may call.** Both ends call `setCodeSigningRequirement` on the XPC
  connection: an Apple anchor, our Team ID and the identifier of the other end.
- **What runs.** The caller cannot name a path, an argument or an environment
  variable. The daemon copies its own app to a new directory that only root can
  write. It checks the copy against the same requirement, with nested code and
  resources. Then it starts Python and `main.py` from the copy. The check comes
  after the copy, so a later change to the app has no effect.
- **How it runs.** The options, the environment and the private working
  directory are those of `InstallBackend.swift`. `caffeinate -dis` keeps the
  Mac awake, as in `install.sh`. There is one run at a time.
- **Protocol.** Pipes stay between the daemon and the backend. XPC carries each
  JSON line. If the app goes away, the daemon closes stdin, and the backend
  stops at its next question. It must not kill the backend during a resize.
- **`install-config.json`.** The daemon also mounts the EFI partition and
  writes this file. The app does it today without root, and that is not tested
  on a Mac.

## Decision needed

1. Who holds the Apple Developer ID, and may the release workflow use it? The
   workflow can sign and notarize already when its secrets are set.
2. Is a one-time approval in System Settings acceptable to users?

Until then, the bundled backend does not start without root, and the install
choice stays off (`InstallBackend.canStart`).

## Known problems in the backend

These are at the pinned revision. An elevation design does not remove them:

- `set_reduced_security()` gives the password to `bputil` as an argument
  (`-p`). Each local user can see it in the process list while `bputil` runs.
- The backend does not check a checksum or signature of the system package.
  Only HTTPS protects it. `build-install-backend.sh` refuses a package that is
  not `https://`. `installer_data.json` has no checksum field.
- Commands that the backend starts can write their own text to stdout, between
  the JSON lines. The app shows that text as a log line.
