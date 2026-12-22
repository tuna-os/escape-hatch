#!/usr/bin/env bash
# Start release.yml on the existing tag $1 and print the URL of the new run.
# Used by .github/workflows/auto-release.yml.
#
# Needs: gh; env GH_TOKEN, GH_REPO, GITHUB_SERVER_URL and GITHUB_REPOSITORY.
# It returns only when the run is in the list of runs: the gate of the next
# automatic run counts the runs in that list.
set -euo pipefail

tag="${1:?usage: auto-release-start.sh media-writer-vX.Y.Z}"
since="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
gh workflow run release.yml --ref "$tag" -f dry_run=false -f version="${tag#media-writer-v}" >&2
for _ in $(seq 1 30); do
  sleep 10
  run="$(gh run list --workflow release.yml --branch "$tag" --event workflow_dispatch \
    --json databaseId,createdAt --jq "[.[]|select(.createdAt >= \"$since\")][0].databaseId // empty")"
  if [ -n "$run" ]; then
    echo "$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/$run"
    exit 0
  fi
done
echo "::error::release.yml did not start for $tag" >&2
exit 1
