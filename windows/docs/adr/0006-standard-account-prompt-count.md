# ADR 0006 — Administrator prompts for an install

- **Date:** 2026-12-20
- **Status:** Decision 1 is implemented. Decision 2 is implemented in the engine (`--then-install`) and in the shell, for a standard account and, since 2026-12-23 (#627), for an administrator. The prompt counts are still **unproven**. Measuring the logon reopen and Continue needs a run on an image with a catalog `mokEnroll` key, for example `ghcr.io/ublue-os/bluefin:stable` with `gui_install=true` and `standard_user=true`. Earlier runs: the standard-account E2E run 50938588740 was attempted on 2026-12-22 and ended at the account sign-in, before the app started. Run 51002955863 (2026-12-22) passed the sign-in and the app launch, but did not reach the done screen within 30 minutes. Run 51102368044 answered one prompt and did not reach the done screen either: the last report is from the start of the plan check, and the shared engine was gone at the timeout. Run 51268460055 (2026-12-23) recorded why: the engine's install session ended at stage `waiting` with "Overlapped I/O event is not in a signaled state". Decision 2, item 7 gives the cause and the fix. The two earlier runs likely had the same cause, but that is not proven. Run 51304734282 (2026-12-23, commit c057f6ec, before the merge of #707) passed, and the maintainer accepted it as the proof for the pipe fix. The prompt counts from its captures are not recorded yet. Run 51432141609 on `main` failed at the logon reopen: "The app did not open by itself after logon". Decision 1, "The task that opens the app", gives the cause and the fix. The fix is **unproven** until a standard-account run passes, and so are the counts of the logon reopen and Continue. Run 51631045648 (`main` 8d7c5494, `bluefin:stable`) recorded install=1. Continue did not restart Windows, the reopen and Continue counts were not measured, and the harness recorded no words from the screen. A fault in the harness, found by reading the code and not from that run's artifact: the reopened app of a standard account shows Continue while the connection is Offline, and the observer pressed "Read startup status" first. A person does not, and it starts one more engine and asks for one more password. It is **not proven** that this is why Windows did not restart. Since then the observer presses only Continue there, a refused or failed Continue keeps its reason on the Check this PC page (`ContinueFailure`), and a run without a restart records the reopen and Continue prompts that it saw. A standard-account run must still prove all of this. Run 53010904837 (2026-12-31, `main` 9297b702, `bluefin:stable`) recorded install=1, reopen=1 and continue=1, and Windows did not restart after Continue; the harness recorded no words from the screen. The reopen count of that run is no measurement of the product: it measured an app in E2E drive mode. Found by reading the code, and still to be confirmed by a run: the harness set `WOOTC_E2E_DRIVE=1` for the whole machine and left it there, so the app that the logon task opened skipped the route without an engine and connected one at once. Why Windows did not restart is unknown. The harness now removes that variable from the machine environment of a standard-account run before the restart, and keeps the words of the screen and of the observer when there is no restart.
- **Scope:** How many Windows credential prompts a standard account sees during the install and the logon reopen, and how many consent prompts an administrator sees for the check and the install. It does not change who may be served (see the 2026-12-18 decision in [winui-shell.md](../winui-shell.md)).

## Context

A standard account cannot say Yes to a UAC prompt. Each elevation asks for an administrator's password.
#292 asks for that password four times: the check and list of systems, the install, the reopen at logon (the person presses Check this PC) and Continue.
The goal is one prompt for the check and install together, none for the logon reopen, and one for Continue.

An administrator can say Yes, but was asked for the check, and again for each plan check (#627).

## Decision 1: the logon reopen reads the status file without elevation

The app opens at logon after the install. It reads `install\logon-status.json` in the person's own account and shows the Continue screen before any engine connects.
Only pressing Continue starts the elevated maintenance-purpose engine. Result: the reopen costs 0 prompts, Continue costs 1.

**Rejected: a scheduled task created at install time that acts at logon.**
It would give a standard account a standing way to start an elevated action. Its scope would need tight limits and would still be a standing trigger.

### The task that opens the app

Run 51432141609 showed that nothing opened the app for a standard account. The logon task `wootc-recovery-prompt` starts the staged engine, `<drive>:\wootc\install\wootc.exe recover --prompt`. A standard account cannot run it, for three reasons, each found in the code:

- The state directory is open to SYSTEM and Administrators only (`stateDirectorySDDL`), so the account cannot run a file in it.
- The engine's manifest asks for `requireAdministrator`, so a start without elevation is refused.
- The engine sets up the trust of the state directory before `recover --prompt`, and the account has no right to do that.

None of the three is loosened. An install for another person registers one more task, `wootc-logon-open`:

| Property | Value |
|---|---|
| Starts | The installed app that did the install (`Wootc.Shell.exe`, manifest `asInvoker`), with the one argument `--logon-continue` |
| Runs as | That person's account only, in their own Windows session, run level Limited |
| Trigger | The logon of that person |
| Time limit | None: the process of the task is the app itself |

The app then decides before it makes a window (`LogonContinue`). It waits up to 3 minutes for a protected `logon-status.json` from this Windows start, because the startup task can finish after the logon. It shows its window only when that status offers Continue and names this same executable, and no other copy of the app is open in the session. In every other case it ends and shows nothing.

This is not the rejected option. The rejected task starts an **elevated action**. This task runs with the rights the person already has, opens an app the person can open from the Start menu, and never acts: it starts no engine and asks for no permission. Continue still needs an administrator's password.

An administrator's own install registers the same two tasks as before. The new task is removed wherever the other two are removed: after a healthy first boot, on uninstall, on a boot rollback and after a failed registration. That does not need `armed.json`: name, program name, argument, run level, trigger, one action, one trigger and a real account as principal prove that the task is ours. A task of that name that fails this proof is never replaced or removed. It is reported and left in place, and it stops nothing: not an install, Try again, Repair boot, an uninstall or the startup check. The same holds for any other failure to register this task. Any account can create a task with that name, so a hard failure would let one standard account block work that an administrator approved. The cost is small: nothing opens at logon, and the person opens the app from the Start menu. While the install is armed, the startup task tries the registration again at each Windows start. A failure of one of the other two tasks still stops an install, Try again and Repair boot, because those tasks guard the boot.

**After a package update.** The task names the app folder of the install. If an update moves that folder before Continue, as an MSIX update does, the task finds no app and nothing opens at logon. The person opens the app from the Start menu. It reads the same status file and shows Continue, without a prompt before it.

### Threat review of the pre-connection route

| Question | Answer |
|---|---|
| Who can write the file? | Only SYSTEM and Administrators. The person has read access only (`logonStatusSDDL`). The shell does not assume this: the shell scans every fixed drive, where a standard account may create `<X>:\wootc\install\` on a second NTFS volume. So it opens the file and checks the open handle's owner and DACL (`LogonStatusProtection`, the twin of the engine's `validateStateDescriptor`). Owner not SYSTEM, Administrators or TrustedInstaller, a DACL that lets anyone else write, or any entry it cannot read means no route. |
| Who can read it? | The installing account. It holds a verdict word, `canContinue`, `keyRequestPending`, a time and the app path and hash. No secret, no grant, no session or intent id. |
| What does the shell do with it? | It shows the Continue or Maintenance view. It never acts on it. |
| What if the file is forged, stale or replaced? | The worst case is a Continue button that does nothing. Continue launches the engine; the engine re-reads its own state and refuses if anything changed. |
| What if it is missing, unreadable, too large, malformed, has another schema, another verdict or `canContinue` false? | The shell takes today's flow (Check this PC). Two drives that both hold a status also fall back. |
| Can the route install, move or remove anything? | No. It has no engine connection, no session and no grant. Every action goes through a maintenance-purpose session: the engine grants one intent, and the confirmation binds session and intent (#606). |
| Does the shell trust the file's app path? | No. The Continue screen reads only the verdict. At logon the app compares the path with its own path, and a difference means that it does not open. It never starts a program from the file. |

The Continue screen before a connection is deliberately reduced: it shows Continue without the engine's `Title`, `Message` and `Details` (for example the MOK guidance). The file carries no text, and the shell does not take display text from a file it read without an engine. The full guidance needs an engine.

One warning cannot wait for the engine. Continue starts the engine and restarts the PC in one click, and the blue MokManager screen waits only about 10 seconds. So the startup task sets `keyRequestPending` while the key request still waits for that screen. The shell then shows its own fixed warning, with `MokGuide.ShortUrl`, above Continue. A file without the field shows no warning. If the startup task cannot read the firmware variables, it does not set the field.

The route is a second, pre-connection route for the Maintenance screen. The rule is: **an unauthenticated read may only show things, never act.**
Its code is `LogonStatusRoute` in `Wootc.Shell.Core`, with no engine type in its signature.

The engine side keeps the check that Continue refuses on a changed state: `admitNativeMaintenance` observes again for `boot-linux` and refuses when nothing is left to start or the resume limit is reached (`TestContinueRefusesWhenTheStateChangedSinceTheStatusFileWasWritten`).

## Decision 2: one engine process serves the check and one install session

The shell starts its assessment engine with `--then-install`, whatever the account kind.
That one elevated process serves the assessment session and then, over a fresh
authenticated pipe connection, one **new install-purpose session**. The check
and the first plan check together cost one prompt.

An administrator's shell passes the flag too (#627). Every check below is the
same for both account kinds, and an administrator's shell still refuses another
administrator's engine.

The tradeoff: an administrator's elevated process can now also wait for one
install session after the check. The same limits bound that wait: it serves one
install session, and it exits when the shell ends, when the shell disconnects
with the install session unused, or after 15 minutes without the connection.

The limit: only the first plan check is covered. When the person changes the
plan, the install session closes, the shared process ends, and the assessment
connection ends with it (step 6). The next plan check asks again. Keeping an
engine across several plan changes, and the prompts of Manage and Recovery, are
out of scope.

Unchanged:

- Session separation. An assessment session is never upgraded; capabilities are selected by the trusted transport, not by a field in JSON ([winui-shell.md](../winui-shell.md), Session availability).
- Preparation is one-shot per session. A changed plan needs a new session.
- A confirmation binds session and intent. The consent boundary of #606 is the same.

Changed: process lifetime only.

How it works:

1. When launched with `--then-install`, the engine also listens on a second pipe for one more connection while the assessment connection stays open. It does not accept an install request on the old pipe, and the assessment connection keeps its reads and E2E drive channel until the process exits. `runNativeSessions` sequences this.
2. The install connection uses a new pipe whose name both sides derive from the assessment session id. The hello names a new session id, and the engine refuses the assessment's id. The engine authenticates the peer again (same source token, same pid check, same package and shell path check) and creates an install-purpose session with its own state. Nothing from the assessment session carries over. The shell also verifies its package, the pipe server's pid against the process handle that `runas` returned, the Windows session and the engine path again.
3. In the shell, only the install plan (`InstallGate`) asks for this session (`ConnectRequest.FromAssessment`). Maintenance and the Linux window start their own engine, so they cannot use up the install's session. `EngineHandoff` gives the session out once.
4. The process accepts at most one install-purpose session and exits when it closes. It also exits when the shell ends, or after 15 minutes without the connection once the assessment session has closed.
5. When the shell closes an assessment whose install session nobody used, it opens the install pipe and closes it without a hello. That uses up the one session, so the elevated process exits at once and not after 15 minutes.
6. When the install session closes, for example because the person changed the plan, the process ends and the assessment connection with it. The form stays, and the next plan check asks for permission again. Until a new check, the size of another image is not read and the form uses the smallest image's reserve; the engine still refuses a plan that does not fit. A configuration read that finds no engine moves the shell out of `Ready` and offers a new check.
7. Proof: Go tests (`native_handoff_test.go`) cover the engine side. Shell tests (`EngineHandoffTests.cs`, `InstallGateTests.cs`, `StartupTests.cs`) cover the single use, the process handle's lifetime and the lost engine. The standard-account E2E run fails unless the install reaches done with exactly one prompt, and, on an image that enrolls a key, unless the logon reopen costs none and Continue at most one. Run 50938588740 (2026-12-22) ended at the sign-in to the standard account, before the app started. Run 51002955863 (2026-12-22) passed the sign-in and the app launch, but did not reach the done screen within 30 minutes. Run 51102368044 answered one prompt. Its last report is from the start of the plan check, the shared engine was not running at the timeout, and the run did not reach the done screen. In E2E drive mode the shared engine now records why its install session ended (`C:\wootc\e2e-engine-exit.json`), because the drive channel ends with it. Run 51268460055 (2026-12-23) failed with that record: stage `waiting`, error "Overlapped I/O event is not in a signaled state" (`ERROR_IO_INCOMPLETE`). The cause: `connectNativePipe` kept the `OVERLAPPED` of the pending connection on the goroutine's stack. The install pipe waits for minutes while the assessment is open. When the Go runtime moved the stack in that time, Windows wrote the completion to the old address, and the engine read a copy that still said pending. The fix keeps the `OVERLAPPED` on the heap and pins it until the wait ends (`TestNativePipeLateClientAfterStackMove`). Runs 51002955863 and 51102368044 likely had the same cause, but that is not proven: they made no such record. Run 51304734282 (2026-12-23, commit c057f6ec, before the merge of #707) passed with the fix, and the maintainer accepted it as the proof for it. The harness reads that record on administrator runs too. The prompt counts are a separate claim. They stay **unproven** until someone has opened the `standard-user-uac-*.png` captures (`.ppm` on a host without ffmpeg). The default E2E image `ghcr.io/tuna-os/yellowfin:gnome` enrolls no key, so a run on it never reaches the logon reopen or Continue. Measuring the logon reopen and Continue needs a run on an image with a catalog `mokEnroll` key, for example `ghcr.io/ublue-os/bluefin:stable` with `gui_install=true` and `standard_user=true`; there `standard-account-continue` is a required assertion. Those inputs are enough: the return from MokManager records that assertion on every native GUI run (`mok_continue_phase2`). It does not depend on the `native_proof` input of `windows-e2e-hosted.yml`, which adds the separate acceptance record and which the nightly workflow does not offer. The nightly workflow starts such a run by itself every Thursday. A standard-account run publishes its counts, captures and Continue records in the small artifact `standard-account-prompts-*`, with `not-measured` for a moment it did not reach.

The prompt counts for a standard account are, by design and not yet measured:

| Moment | Prompts |
|---|---|
| Check this PC (assessment) and the first plan check and install | 1 |
| The app reopens at logon (unproven) | 0 |
| Continue (unproven) | 1 |
| Another install-purpose session after the one-shot session ends | 1 more |

For an administrator, by design:

| Moment | Prompts |
|---|---|
| Check this PC (assessment) and the first plan check and install | 1 |
| Another install-purpose session after the one-shot session ends | 1 more |

This count is not measured. The administrator E2E run uses
`ConsentPromptBehaviorAdmin=0`, so Windows shows no prompt to count. That run
proves only that the engine which serves, or can serve, the install session is
elevated for the shell's own user.
