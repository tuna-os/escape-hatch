# Retry a failed package-host install

A package-host install (`bootc-rebase rebase` on Fedora, Ubuntu, Debian or Arch,
see the [README](../README.md#coming-from-a-regular-non-bootc-install)) can fail part way. It then leaves
target state on the physical root. You have three ways to go on. Two are
implemented. One is not.

| | Retry with backup | Drop state | Full erase |
| --- | --- | --- | --- |
| Status | Implemented | Implemented (`--drop-state`); not yet proven on a real failed install | **Not implemented yet** |
| Command | The same `bootc-rebase rebase` again, without the flag | The same command with `--drop-state` | None |
| What it does | Resumes the interrupted boot transaction, or refuses and says why | Removes the leftovers of the failed attempt, then runs the install from the start | Would also discard the old system's files |
| Removes | Nothing | `/ostree`, `/state`, `/composefs`, and `boot-transaction.json` and `package-install-report.json` under `/var/lib/bootc-rebase` | — |
| Keeps | Everything | `/home`, `/var`, the old system's files and the `package-rollback/` snapshot | — |
| Asks first | No | Yes: it lists the paths and asks for a typed phrase | — |

## Retry with backup

Run the same `bootc-rebase rebase` command again, without `--drop-state`. The
run reads the boot transaction journal. It resumes a transaction that it can
resume. It refuses when the leftover state blocks the install, for example when
`/ostree/deploy/default/deploy` already holds a deployment, or when the journal
shows an interrupted cutover that cannot be resumed (the message then offers
`--force`). Nothing is deleted, and the pre-install boot backup and the
`package-rollback/` snapshot stay in place.

## Drop state

`--drop-state` is for the case where the retry refuses because of leftovers of
the failed attempt. It works on package-host routes only. It runs before the
readiness report, so the space that it frees counts in the free-space check.

1. It plans the removal. The list is closed: `/ostree`, `/state`, `/composefs`,
   and `boot-transaction.json` and `package-install-report.json` under
   `/var/lib/bootc-rebase`. Only paths that exist are listed.
2. It prints the list. With `--dry-run` it goes no further in this step: it
   asks nothing, needs no root and removes nothing. The dry-run preflight then
   carries on as usual, with the leftovers still in place. That preflight can
   still refuse because of them, for example on an existing
   `/ostree/deploy/default/deploy` or on a boot transaction that it cannot
   resume. The plain list shows what a real run would remove.
3. Otherwise it asks you to type `drop state` (case does not matter). Any other
   answer, or no answer, removes nothing and does not start the install.
4. It plans again. If the host changed while it waited, it removes nothing.
5. It removes the listed paths, then the install preflight and the install run
   as usual.

It keeps `/home`, `/var`, the files of the running system and the
`package-rollback/` snapshot and boot backups under `/var/lib/bootc-rebase`.

It refuses, and removes nothing, when:

- the source is not a package host (the flag is checked before anything else
  runs);
- it is not run as root (without `--dry-run`);
- the running system boots from composefs or from OSTree, because `/state`,
  `/composefs` or `/ostree` then belong to it;
- the boot transaction is prepared or arming: it can still be resumed, so run
  `bootc-rebase` without `--drop-state`;
- the boot transaction is committed or has an unconfirmed rollback: the new
  system may be armed to boot, so use `rollback` or `undo` instead;
- a boot transaction journal cannot be read;
- a filesystem is mounted at or below a path that it would remove: unmount it
  first;
- `/proc/cmdline` or `/proc/mounts` cannot be read;
- the typed phrase is missing or wrong.

When no leftover state exists, it says so and the install goes on.

### In the Linux app

After a move fails on a package host, the failed page keeps "Try Again" first
and adds a second, destructive-styled button: "Remove the failed attempt and
try again". It is not offered on an image-based host. The app runs
`bootc-rebase rebase --target-image IMAGE --target-backend ostree --drop-state
--dry-run` without a password, and shows the paths it prints in a dialog. The
dialog says they are removed for good, and that `/home`, `/var`, the old
system's files and the `package-rollback/` snapshot are kept. A refusal is shown
as it is, with no way to remove. Remove stays off until you type `drop state`;
Cancel changes nothing. After that the app asks for your password and runs the
same move as before with `--drop-state`, and it writes the phrase to the tool's
stdin. The result is handled like any move. The dialog is tested against a fake
host only: it is not proven on a real failed install, and no screenshot covers
it yet.

## Full erase and discarding the old OS trees

Neither is implemented yet. Today the old system's files stay until
`bootc-rebase commit --apply` removes them after you verified the new system.
There is no mode that erases the old system at once, and no mode that erases
`/home` or `/var`. The [roadmap](../ROADMAP.md#m6--package-host-onboarding--engine-landed-exit-criteria-open)
tracks both.
