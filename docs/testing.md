# Testing

## Scheduled E2E cadence

- **bootc-migrate E2E**: daily, with alternating halves of the scenario
  matrix, so every scenario runs every 2 days.
- **Windows GUI timelapse** (`windows-e2e-gui.yml`): weekly on Thursdays
  07:00 UTC. Paused from daily while the suite is red (#302); restore the
  daily cron once it is green.
- **Windows GUI Documents canary** (`windows-e2e-nightly.yml`): weekly on
  Mondays (#299 / #330).

No gate was removed: PR and push gating is unchanged, and manual
`workflow_dispatch` still runs the full matrix.
