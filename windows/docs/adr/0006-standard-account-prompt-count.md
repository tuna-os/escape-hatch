# ADR 0006 — Administrator prompts for a standard-account install

- **Date:** 2026-12-20
- **Status:** Decided for issue #294 by the maintainer's ruling (relayed by hive-lite). Decision 1 is implemented. Decision 2 is designed here and not implemented yet.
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

## Decision 2: one elevated engine process for the check and the install (design, not yet implemented)

Approved only in this form: **one elevated engine process, one UAC prompt**, serves the assessment session and then, over a fresh authenticated pipe connection, a **new install-purpose session**.

Unchanged:

- Session separation. An assessment session is never upgraded; capabilities are selected by the trusted transport, not by a field in JSON ([winui-shell.md](../winui-shell.md), Session availability).
- Preparation is one-shot per session. A changed plan needs a new session.
- A confirmation binds session and intent. The consent boundary of #606 is the same.

Changed: only the process lifetime. Today each session has its own `runas` launch.

Design outline for the later slice:

1. After the assessment session closes, the engine process stays alive and listens for one more connection. It does not accept an install request on the old pipe.
2. The shell opens a new pipe with a new session id. The engine authenticates the peer again (same source token, same pid check) and creates an install-purpose session with its own state. Nothing from the assessment session carries over except what the engine itself re-reads.
3. The process accepts at most one install-purpose session and then exits when it closes. A timeout ends an idle engine.
4. The shell checks the retained runas handle, the process session and the protected engine path on every connection, as today.
5. Proof needed: a test that an assessment session cannot prepare an install, a test that the second connection starts with no grant, and the standard-account E2E showing exactly 1 credential prompt (`standard-user-uac-*.png` opened).

Until that slice lands, the install costs 2 prompts, and the sequence is: check (1), install (2), reopen (0), Continue (1).
