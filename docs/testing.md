# Testing

## Scheduled E2E cadence

- **bootc-migrate E2E**: daily, with alternating halves of the scenario
  matrix, so every scenario runs every 2 days.
- **Windows GUI timelapse** (`windows-e2e-gui.yml`): weekly on Thursdays
  08:29 UTC. Paused from daily while the suite is red (#302); restore the
  daily cron once it is green.
- **Windows GUI Documents canary** (`windows-e2e-nightly.yml`): weekly on
  Mondays (#299 / #330).

No gate was removed: PR and push gating is unchanged, and manual
`workflow_dispatch` still runs the full matrix.

## Schedule policy

Scheduled workflows follow the
[policy of tuna-os/ci](https://github.com/tuna-os/ci/blob/main/docs/schedule-policy.md).
`.github/scripts/test_scheduled_workflows.py` checks these rules:

- Scheduled runs of a workflow share one concurrency group and are never
  cancelled.
- Each cron has its own minute and hour, outside 02:00-07:59 UTC. The
  policy's "02-08 UTC" ends at 08:00, so a start at 08:07 is allowed.
  `fork-sync.yml` is the exception: it runs every 6 hours.

No workflow here uses the policy's gate, which skips a scheduled run when the
commit already has a successful run of the same workflow. For most of them, an
earlier success on the commit does not cover the scheduled run:

| Workflows | Why a success on the same commit is not enough |
|---|---|
| `windows-ci.yml` | A push run is path-scoped. The scheduled run does every job. |
| `bootc-migrate-e2e-tests.yml` | The scenarios alternate from night to night. |
| `windows-e2e-matrix.yml`, `windows-e2e-nightly.yml`, `windows-e2e-gui.yml` | They test image tags that move, and the scheduled cells differ from the default dispatch. |
| `iso-builder-ci.yml`, `iso-builder-catalog-refresh.yml`, `bootc-migrate-catalog.yml`, `bootc-migrate-upstream-drift-canary.yml`, `catalog-intake.yml`, `govulncheck.yml`, `fork-sync.yml` | They check registries, advisories or other repositories. |
| `auto-release.yml`, `iso-builder-ci-reaper.yml`, `screenshots.yml`, `windows-soak-ledger.yml` | They act on the state of runs and releases. |

`windows-winui-preview.yml` is the one candidate: outside pull requests it
always packages every brand.
