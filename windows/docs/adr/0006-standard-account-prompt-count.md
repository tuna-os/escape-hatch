# ADR 0006 — Administrator prompts for a standard-account install

- **Date:** 2026-12-20
- **Status:** Decided for issue #294 by the maintainer's ruling (relayed by hive-lite). Decisions 1 and 2 are implemented. The one-prompt install is not yet measured by the standard-account E2E.
- **Scope:** How many Windows credential prompts a standard account sees during the install and the logon reopen. It does not change who may be served (see the 2026-12-18 decision in [winui-shell.md](../winui-shell.md)).

## Context

A standard account cannot say Yes to a UAC prompt. Each elevation asks for an administrator's password.
#292 asks for that password four times: the check and list of systems, the install, the reopen at logon (the person presses Check this PC) and Continue.
The goal is one prompt for the check and install together, none for the logon reopen, and one for Continue.

## Decision 1: the logon reopen reads the status file without elevation

The app opens at logon after the install. It reads `install\logon-status.json` in the person's own account and shows the Continue screen before any engine connects.
Only pressing Continue starts the elevated maintenance-purpose engine. Result: the reopen costs 0 prompts, Continue costs 1.

**Rejected: a scheduled task created at install time that acts at logon.**
It would give a standard account a standing way to start an elevated action. Its scope would need tight limits and would still be a standing trigger.

### Threat review of the pre-connection route

| Question | Answer |
|---|---|
| Who can write the file? | Only SYSTEM and Administrators. The person has read access only (`logonStatusSDDL`). The shell does not assume this: the shell scans every fixed drive, where a standard account may create `<X>:\wootc\install\` on a second NTFS volume. So it opens the file and checks the open handle's owner and DACL (`LogonStatusProtection`, the twin of the engine's `validateStateDescriptor`). Owner not SYSTEM, Administrators or TrustedInstaller, a DACL that lets anyone else write, or any entry it cannot read means no route. |
| Who can read it? | The installing account. It holds a verdict word, `canContinue`, a time and the app path and hash. No secret, no grant, no session or intent id. |
| What does the shell do with it? | It shows the Continue or Maintenance view. It never acts on it. |
| What if the file is forged, stale or replaced? | The worst case is a Continue button that does nothing. Continue launches the engine; the engine re-reads its own state and refuses if anything changed. |
| What if it is missing, unreadable, too large, malformed, has another schema, another verdict or `canContinue` false? | The shell takes today's flow (Check this PC). Two drives that both hold a status also fall back. |
| Can the route install, move or remove anything? | No. It has no engine connection, no session and no grant. Every action goes through a maintenance-purpose session: the engine grants one intent, and the confirmation binds session and intent (#606). |
| Does the shell trust the file's app path? | No. The shell reads only the verdict. The logon task (engine side) checks the app path and hash before it opens the app. |

The Continue screen before a connection is deliberately reduced: it shows Continue without the engine's `Title`, `Message` and `Details` (for example the MOK guidance). The file carries a verdict and `canContinue` only, and the shell does not take display text from a file it read without an engine. The full guidance appears once Continue has started the engine and the engine has read its own state.

The route is a second, pre-connection route for the Maintenance screen. The rule is: **an unauthenticated read may only show things, never act.**
Its code is `LogonStatusRoute` in `Wootc.Shell.Core`, with no engine type in its signature.

The engine side keeps the check that Continue refuses on a changed state: `admitNativeMaintenance` observes again for `boot-linux` and refuses when nothing is left to start or the resume limit is reached (`TestContinueRefusesWhenTheStateChangedSinceTheStatusFileWasWritten`).

## Decision 2: one elevated engine process for the check and the install (implemented)

Approved only in this form: **one elevated engine process, one UAC prompt**, serves the assessment session and then, over a fresh authenticated pipe connection, a **new install-purpose session**.

Unchanged:

- Session separation. An assessment session is never upgraded; capabilities are selected by the trusted transport, not by a field in JSON ([winui-shell.md](../winui-shell.md), Session availability).
- Preparation is one-shot per session. A changed plan needs a new session.
- A confirmation binds session and intent. The consent boundary of #606 is the same.

Changed: only the process lifetime. Today each session has its own `runas` launch.

How it works:

1. The shell launches the assessment engine with `--then-install`. The engine process also listens on a second pipe for one more connection while the assessment connection stays open. It does not accept an install request on the old pipe, and the assessment connection keeps its reads and the E2E drive channel until the process exits. After the assessment session closes, the process stays alive and keeps listening. `runNativeSessions` sequences this.
2. The install connection uses a new pipe whose name both sides derive from the assessment session id. The hello names a new session id, and the engine refuses the assessment's id. The engine authenticates the peer again (same source token, same pid check, same package and shell path check) and creates an install-purpose session with its own state. Nothing from the assessment session carries over.
3. The process accepts at most one install-purpose session and exits when it closes. It also exits when the shell ends, or after 15 minutes without the connection once the assessment session has closed. When the install session closes, an assessment connection still open is closed too; its next failed RPC moves the shell out of `Ready` and allows a new assessment request.
4. The shell reuses the retained runas handle for that connection (`NativeEngineConnector`). It leaves the assessment connection open while the install session is active, and checks the handle, the process session and the protected engine path on every connection, as before. If the engine has exited, was already used, or is not the same protected engine, the shell launches a separate install engine (a second prompt).
5. Proof: Go tests (`native_handoff_test.go`) show that an assessment session cannot prepare an install, that the install connection starts with no grant, that the engine serves one install session and returns, and that an idle engine ends. The standard-account E2E showing exactly 1 credential prompt (`standard-user-uac-*.png` opened) is not run yet.

The same retained engine also serves a maintenance or VM purpose session, which uses an install-purpose session too. The prompt counts:

| Moment | Prompts |
|---|---|
| Check this PC and the first plan check | 1 |
| A second plan check after the form changed | 1 more (the first one-shot install session has ended; reconnect and launch a new engine) |
| Reopen at logon | 0 |
| Continue | 1 |
