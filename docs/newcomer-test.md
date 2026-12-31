# Five-person newcomer test

**Status: all sessions not run.** The test for issue
[#1135](https://github.com/tuna-os/escape-hatch/issues/1135).

Can a non-technical person, on a real computer, move to a new system and get
back safely? CI and modelled results do not answer this question.

## Before recruitment

Do not invite anyone until all of these are ready:

- the golden path ([#1127](https://github.com/tuna-os/escape-hatch/issues/1127)),
  which sets the featured desktop, the path for each starting system, the
  build and the go-back method. This page does not choose them;
- the preflight check ([#1128](https://github.com/tuna-os/escape-hatch/issues/1128));
- the Bootables picker
  ([tuna-os/bootables#147](https://github.com/tuna-os/bootables/issues/147)) on
  [bootables.org](https://bootables.org);
- one named facilitator, who also files the issues.

**Mac is on hold.** The [Mac testing checklist](../macos/docs/TESTING-CHECKLIST.md)
forbids a destructive install on Mac hardware. A Mac session must not write to
a disk until that gate is clear. Until then, mark it "not run". It does not
count as a session or a completion.

## The other two protocols

Both cover Windows only and keep their own exit criteria:

- [Fresh-eyes usability protocol](../windows/docs/manual-testing.md#fresh-eyes-usability-protocol-milestone-m51--10-criterion-1):
  its rule of silent observation also applies here.
- [Alpha adopter program](../windows/docs/alpha-adopter-program.md): its
  eligibility, stop and public-report rules also apply to a Windows session here.

This test covers Windows, Mac and Linux, and it alone decides whether the
golden path can be called newcomer-safe. One session counts for another
protocol only if it also meets all the rules of that protocol.

## Participants

Recruit five adults. Include at least one each who starts from Windows, Mac and
Linux. Each one:

- says that they are non-technical;
- did not work on Escape Hatch, TunaOS or Bootables, and did not try this flow;
- brings or borrows a real computer that the golden path supports. A virtual
  machine does not count;
- has permission to install software and to change how the computer starts.

Do not accept a managed work or school computer without written permission.

## Backup and spare computer

Use a spare computer where possible. If the participant uses their own, they
need all of these before the session:

- a copy of their important files on another device, with one file opened from
  that copy to check it;
- the recovery key, if the disk is encrypted (BitLocker or FileVault), and the
  account password;
- a second device for help, a charger, and time to finish the go-back step.

Never accept the only computer that a person needs for work or school. Do not
turn off encryption or a company policy to make a computer qualify.

A backup check before the session is for safety. It does not replace the
backup question in the session, which the facilitator asks and does not explain.

## Consent and privacy

Before the session, explain in plain words and get a written yes:

- the test can fail, and can lose data or leave the computer unable to start;
- the screen and, if they agree, their voice are recorded. A camera on the
  screen is needed for the restart and boot menu;
- they can stop at any time, with no reason, and ask to delete their recording;
- what is published: an anonymised summary and issues with no personal data.

Stop or cover the recording for passwords and recovery keys. Do not record
names, faces, account names, serial numbers or file names. Call participants
P1 to P5. Keep recordings, consent and contacts out of git and GitHub, where
only the facilitator can read them. Delete the recordings and contacts within
30 days after the summary is published.

## Facilitator rules and stop rules

The facilitator gives the task card and stays silent. To a question, say only:
"Do what you think is right from what you see."

**Intervene only to prevent data loss.** This includes damage that stops the
old system from starting. Record each intervention. A session with one does not
count as complete.

Stop the session when:

- the participant wants to stop;
- the screen shows a disk or partition change that the golden path does not list;
- a file is missing, the old system does not start, or recovery is uncertain.

After data loss or a failed go-back, help the participant recover first. Run no
more sessions until the cause is fixed.

## Task card

Read the card to the participant. Do not add steps.

1. Start at [bootables.org](https://bootables.org). Choose a system with the
   picker.
2. Say what you would lose if this went wrong, and how you have it saved.
3. Get the app and install the system you chose.
4. Restart into the new system. Use the boot menu if the computer shows one.
5. Connect to Wi-Fi, open one of your own files, and sign in with your password.
6. Go back to your old system. Open the same file there.

A session is **complete** only if the participant does all six with no
intervention, and the old system starts again by default.

## Session record (blank)

Copy this for each session.

| Field | Value |
|---|---|
| Participant, date | P_, not run |
| Starting system and computer model | |
| Build, image and golden-path version | |
| Spare or own computer; backup checked | |
| Result | not run / complete / not complete / stopped |
| Drop-off step (1–6) | |
| Interventions | |

| Task | Time | Pass / fail | Confusion or fright (screen, what happened) | Issue |
|---|---|---|---|---|
| 1. Picker | | | | |
| 2. Backup comprehension | | | | |
| 3. Download and install | | | | |
| 4. Reboot and boot menu | | | | |
| 5. Wi-Fi | | | | |
| 5. Files | | | | |
| 5. Password | | | | |
| 6. Go back | | | | |

## Issues, retests and the gate

File each blocker or fright point as its own issue, and link it from #1135. A
blocker stops the task. A fright point makes the participant afraid for their
computer or data, even if they continue. Also note a pause of 5 seconds or more
in the record.

The golden path is **not newcomer-safe** until five sessions have run and:

- at least 4 of the 5 are complete, including go-back; or
- each failure is fixed, and a fresh participant passes the failed step on the
  fixed build. The facilitator may prepare the computer up to that step.

A retest is a new record. It does not change the first result.

## Anonymised summary (blank)

Post this on #1135. Leave out details that can identify a person.

| Session | Starting system | Result | Time | Drop-off step | Go-back success | Issues |
|---|---|---|---|---|---|---|
| P1 | | not run | | | | |
| P2 | | not run | | | | |
| P3 | | not run | | | | |
| P4 | | not run | | | | |
| P5 | | not run | | | | |

- Completion rate: not run (complete / sessions run).
- Median time of the complete sessions: not run.
- Go-back success: not run (successes / attempts).
- Retests: none.
- Verdict: **not newcomer-safe** (no sessions run).
