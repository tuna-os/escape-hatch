# ADR 0003: one golden path gates what we tell newcomers

- Status: accepted, gate not passed (2026-12-31)
- Issue: [#1127](https://github.com/tuna-os/escape-hatch/issues/1127), epic
  [#1138](https://github.com/tuna-os/escape-hatch/issues/1138)
- Results: [support matrix](../support-matrix.md)

## Context

The apps offer many systems and paths. No path has a full record on real
hardware. A newcomer cannot tell which one is safe.

## Decision

### Featured desktop

The featured desktop is `bonito-gnome` (TunaOS GNOME, Fedora base). The image is
`ghcr.io/tuna-os/bonito:gnome`. It has these results, and none is proof on real
hardware:

- Windows: `green` in the catalog
  ([run](https://github.com/tuna-os/wootc/actions/runs/44678870578)).
- Linux, package host: moves from the app
  ([52837887212](https://github.com/tuna-os/escape-hatch/actions/runs/52837887212),
  [52837909269](https://github.com/tuna-os/escape-hatch/actions/runs/52837909269)).
- macOS arm64: the `gnome-asahi` image is `verified`
  ([run](https://github.com/tuna-os/tunaOS/actions/runs/44667755150)). This is
  not an install from a USB stick.

[#975](https://github.com/tuna-os/escape-hatch/issues/975): after a move, the
firmware entry was still named Fedora. The
[changelog](../../bootc-migrate/CHANGELOG.md) lists a fix for package hosts. No
run on real hardware checked it.

### Paths

| Path | What it is | Go-back |
|---|---|---|
| Windows, switch and keep | Move with the Windows app and keep Windows. The app offers "Try first"; it does not yet offer "Switch now, keep" ([migrators](../migrators.md)). | Windows starts again. |
| Linux, switch and keep: package host | Move a package-managed system with the Linux app and keep it. | "Go back" in the app. |
| Linux, switch and keep: bootc host | Move a bootc system with the Linux app and keep it. | The previous entry in the boot menu. For a move from ostree to ostree, as to `bonito-gnome`, the app shows "Go back to <old system>" when bootc still keeps the old system as its previous deployment. "Go back" runs `bootc rollback` and restarts. `/etc` belongs to each deployment, so changes to it in the new system stay behind. `/var` is shared. The row is absent when there is no previous deployment, when a later update replaced it, and when the state cannot be read. Unproven: no run in a VM yet. |
| macOS, USB stick | Make a stick with the macOS app, then install from it. | The system that the computer had before starts again. |

A pass on one kind of Linux host does not count for the other.

A stick made on macOS holds the x86_64 build for an Intel or AMD PC, or the
arm64 build for an ARM PC. It does not start a Mac with Apple silicon. It is not
tested on Intel Macs.

Every other desktop, system and path is not recommended to newcomers until it
passes the same gate.

### Gate

A path passes when one run on a real computer, with the newest release, has
evidence for every step. A VM or CI result does not count.

| Step | What the evidence shows |
|---|---|
| Preflight | The computer is checked before anything changes, and a refusal says why. |
| Backup confirmation | The person confirms that a copy of their files exists. |
| Try, keep or replace | Each choice that the path offers works as the screen says. |
| First boot | The new system starts, and the person signs in. |
| Go-back | The old system starts again, and a known file opens. |
| Diagnostics | The person can get a report of a failure, with no secrets in it. |

A step that an app does not have is a failed step. The evidence is one public
record, such as an issue comment, that names the app release and the image
digest and covers each step. Link it in the support matrix.

The [five-person newcomer test](../newcomer-test.md) is a separate check. Its
hold on Mac hardware still applies.

### What this changes in the apps

While a path in the [support matrix](../support-matrix.md) is "Not tested", a
notice on the first screen says so: the start page of the Linux app (both Linux
paths), of the macOS app and of the Windows app. The download section of the
ISO builder shows it while any path is "Not tested". The apps take the text from
`brand/strings.json`; the site holds its own copy. `catalog/tests` checks that
each surface still uses it. It is a notice only: it blocks nothing.

No catalog entry is "recommended"
([display names](../../catalog/README.md#display-names)), and the picker stays
neutral until a person picks a system
([#937](https://github.com/tuna-os/escape-hatch/issues/937)). The golden path
limits what we may claim to newcomers. The apps list all systems in the same
way.

## T2 pilot (VM, non-gating)

`t2-golden-path.yml` is a VM run of the single cell above, started by hand or by a weekly schedule
(tuna-os/bonito-gnome, from Windows, "switch and keep"). It gates nothing and
does not count toward the hardware gate. Run 53198340582 was the first green
cycle, on digest
`sha256:38faea18986611070ec0344d404070f681c406e19664f03907da26e2b77ee17a`.

Run 53231506008 was the second green cycle and the first measured one, on
digest
`sha256:38faea18986611070ec0344d404070f681c406e19664f03907da26e2b77ee17a`.
Its `t2-cost` artifact records 45.516666666666666 job-minutes, 49 billed
minutes and 43.8 wall-clock minutes.

Run 53259290810 was the third green cycle and the second measured one, on the
same digest. Its `t2-cost` artifact records 46.21666666666667 job-minutes,
48 billed minutes and 42.3 wall-clock minutes.

The `t2-cost` artifact measures each cycle. A weekly schedule starts the
cycles; it matches the 7-day evidence age in `t2_matrix.py`.

### Pilot report

Two measured cycles (53231506008 and 53259290810):

| Measure | Cycle 1 | Cycle 2 | Mean |
|---|---|---|---|
| Job-minutes | 45.52 | 46.22 | 45.87 |
| Billed minutes | 49 | 48 | 48.5 |
| Wall-clock minutes | 43.8 | 42.3 | 43.05 |

- **Cost per gated entry/path:** one cell costs about 46 job-minutes and 48.5
  billed minutes per run. The `e2e / e2e` job is about 31 of them.
  Nothing is gated yet, so this is the cost of the one pilot cell.
- **Coverage:** one golden-path VM cell: tuna-os/bonito-gnome from Windows,
  "switch and keep", amd64, through the script path. It has no interruption,
  go-back or T3 hardware cells.
- **Flake and failure rate:** 0 failures in the 3 recorded cycles (53198340582,
  53231506008, 53259290810). The run history outside those cycles was not
  queried, and 3 runs are too few to set a flake rate.
- **Budget sizing:** at about 46 job-minutes (48.5 billed) per cell, the weekly
  schedule costs about 46 job-minutes a week for the one cell. A nightly run of
  the same cell would cost about 322 job-minutes a week. A matrix of N cells
  costs about 46 x N job-minutes per run. Size the matrix to the budget by
  gating fewer entries, not by thinning the evidence per entry. Digest-skip
  caching is not implemented: the scheduled workflow always runs the `e2e` job,
  and the `plan` job does not skip a digest that already has a result. The two
  same-digest cycles (53231506008 and 53259290810) each paid the full measured
  cost.
- **Budget:** when the T2 matrix runs nightly, its budget is 500 job-minutes
  per night. At about 46 job-minutes per cell that fits at most 10 cells per
  night. The matrix is sized to that cap by gating fewer entry/path cells,
  never by thinning the evidence per cell. Until then the pilot stays one cell,
  weekly and non-gating, at about 46 job-minutes a week.

Not done: digest-skip caching, interruption and go-back cells, the remaining
golden-path paths, the T3 hardware rotation, publishing results to Bootables,
and the flake policy.

## Consequences

- No new system is marketed to newcomers until the golden path passes.
- `just check` in `catalog/` refuses a pass in the matrix with an incomplete
  record. It does not read the evidence: a reviewer must open it.
- Not done: the picker
  data ([tuna-os/bootables#148](https://github.com/tuna-os/bootables/issues/148))
  and the hardware runs.
