# ADR 0002: How the app gives the install backend root rights

Date: 2026-12-29
Status: **Accepted, not usable yet**. The helper (option D) is written. It
needs a Developer ID, and the project has none. It has not run as root, and no
install was done with it.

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

## Decision: D

The project wants an app that does the whole install itself, with no step in
Terminal.

| Part | Where |
|---|---|
| Helper program | `Sources/InstallHelper/main.swift` |
| Its logic, testable without root | `Sources/InstallHelperCore/` |
| The app's side | `Sources/Bootsahi/Backend/BackendSession.swift` |
| Packaging | `scripts/build-app.sh`, with `BACKEND_DIR` and a real `SIGN_IDENTITY` |

- **Start.** `SMAppService.daemon(plistName:)`, on macOS 13 or later. The
  person allows the helper once in System Settings. The app tells them where.
- **Who may call.** Each end requires an Apple Developer ID certificate, our
  Team ID and the identifier of the other end. Each reads the Team ID from its
  own signature. An ad-hoc build has no Team ID, so the app keeps the install
  choice off and the helper exits.
- **Who agreed.** An administrator must agree to each install in the macOS
  password dialog. The helper checks that itself.
- **What runs.** The caller cannot name a path, an argument, an environment
  variable or a device. The helper copies its app to a new directory in
  `/private/var/db` that only root can open. It refuses links to other files,
  then checks the signature of the copy, with nested code and resources. It
  runs only the copy. The check comes after the copy, so a later change to the
  app has no effect.
- **Which helper starts.** On macOS 14 and later, `SpawnConstraint` lets
  `launchd` start only a helper with our Team ID and identifier.
- **How it runs.** `caffeinate -dis` keeps the Mac awake. There is one run at a
  time. The backend's log goes to `/Library/Logs/EscapeHatch`.
- **Protocol.** Pipes stay between the helper and the backend. XPC carries each
  JSON line. If the app goes away, the helper closes stdin, and the backend
  stops at its next question. The helper never kills it: it may be resizing.
- **`install-config.json`.** The helper writes it, once, to the EFI partition
  that the backend named in its success result.

## Still open

1. **A Developer ID.** Apple's Developer Program costs US$99 a year. Apple
   waives the fee for recognized nonprofits, schools and governments, not for
   individuals. macOS shows the name on the certificate: a person's legal name,
   or the organization's.
2. **Can a daemon do this work?** Nobody has shown that `diskutil apfs
   resizeContainer`, `bless` and the EFI mount work from a launch daemon, which
   does not get the privacy permissions of the app. Test this first, on a Mac
   that can be erased.
3. **Is the helper itself safe before macOS 14?** `SpawnConstraint` does not
   exist there, and the person owns the app that contains the helper.
4. **Updates and removal.** The app does not unregister the helper.

## Known problems in the backend

These are at the pinned revision. An elevation design does not remove them:

- `set_reduced_security()` gives the password to `bputil` as an argument
  (`-p`). Each local user can see it in the process list while `bputil` runs.
- The backend does not check a checksum or signature of the system package.
  Only HTTPS protects it. `build-install-backend.sh` refuses a package that is
  not `https://`. `installer_data.json` has no checksum field.
- Commands that the backend starts can write their own text to stdout, between
  the JSON lines. The app shows that text as a log line.
