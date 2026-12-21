# ADR 0006 — Administrator prompts for a standard-account install

- **Date:** 2026-12-20
- **Status:** The engine side of Decision 2 is implemented behind the opt-in `--then-install` flag. The WinUI shell does not use it yet, so the check and install still cost two prompts. The standard-account E2E measurement is not run.
- **Scope:** How many Windows credential prompts a standard account sees during the install and the logon reopen. It does not change who may be served (see the 2026-12-18 decision in [winui-shell.md](../winui-shell.md)).

## Context

A standard account cannot say Yes to a UAC prompt. Each elevation asks for an administrator's password.
#292 asks for that password four times: the check and list of systems, the install, the reopen at logon (the person presses Check this PC) and Continue.
The goal is one prompt for the check and install together, none for the logon reopen, and one for Continue.

## Decision 1: the logon reopen route (deferred)

The no-prompt logon route is not implemented in the shell. After logon, the
current flow still checks this PC through the assessment engine; Continue also
requires its own elevation. This slice does not add an unauthenticated
pre-connection route or a scheduled task that acts at logon. Before shell
implementation, the route needs a threat review; an unauthenticated read may
only show things, never act, and Continue must have the engine re-check state.

## Decision 2: engine handoff for one install session (engine implemented; shell integration pending)

With the opt-in `--then-install` flag, one elevated engine process can serve
the assessment session and then, over a fresh authenticated pipe connection,
a **new install-purpose session**. The flag defaults to false and the WinUI
shell does not pass it, so the check and install still cost two prompts.

Unchanged:

- Session separation. An assessment session is never upgraded; capabilities are selected by the trusted transport, not by a field in JSON ([winui-shell.md](../winui-shell.md), Session availability).
- Preparation is one-shot per session. A changed plan needs a new session.
- A confirmation binds session and intent. The consent boundary of #606 is the same.

Changed in the opt-in engine path: process lifetime only. The current shell
continues to use separate `runas` launches.

How it works:

1. When launched with `--then-install`, the engine also listens on a second pipe for one more connection while the assessment connection stays open. It does not accept an install request on the old pipe, and the assessment connection keeps its reads and E2E drive channel until the process exits. After the assessment session closes, the process stays alive and keeps listening. `runNativeSessions` sequences this.
2. The install connection uses a new pipe whose name both sides derive from the assessment session id. The hello names a new session id, and the engine refuses the assessment's id. The engine authenticates the peer again (same source token, same pid check, same package and shell path check) and creates an install-purpose session with its own state. Nothing from the assessment session carries over.
3. The process accepts at most one install-purpose session and exits when it closes. It also exits when the shell ends, or after 15 minutes without the connection once the assessment session has closed. When the install session closes, an assessment connection still open is closed too; its next failed RPC moves the shell out of `Ready` and allows a new assessment request.
4. The current WinUI shell does not pass `--then-install` or reuse the process. It continues to launch the assessment and install engines separately, so the check and install cost two prompts. Shell wiring is a later slice.
5. Proof: Go tests (`native_handoff_test.go`) cover the engine handoff, session separation and idle exit. The standard-account E2E measurement, including opened `standard-user-uac-*.png` captures, is not run.

The prompt counts in the current shell are:

| Moment | Prompts |
|---|---|
| Check this PC (assessment) | 1 |
| Install (separate install-purpose engine) | 1 |
| Check this PC after logon | 1 |
| Continue | 1 |
| Another install-purpose session after the one-shot session ends | 1 more |
