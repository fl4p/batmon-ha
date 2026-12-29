#!/usr/bin/env bash
# Exit 0 only when the newest `Tests` run (tests.yml) for a commit succeeded.
# Waits while that run is queued or running. No run, a run that did not succeed and an
# unreadable API all fail, the last two after ATTEMPTS x INTERVAL seconds at most.
#
#   require-tests-run.sh <sha>      needs gh with GH_TOKEN and GITHUB_REPOSITORY
set -uo pipefail

sha=${1:?usage: require-tests-run.sh <sha>}
repo=${GITHUB_REPOSITORY:?}
attempts=${ATTEMPTS:-80}   # x 15 s = 20 min; the Tests job itself times out after 15
interval=${INTERVAL:-15}

for attempt in $(seq 1 "$attempts"); do
  if line=$(SHA=$sha gh api "repos/${repo}/actions/workflows/tests.yml/runs?head_sha=${sha}&per_page=50" \
      --jq '[.workflow_runs[] | select(.head_sha == env.SHA)] | sort_by(.created_at) | last
            | if . == null then "none - -" else "\(.status) \(.conclusion // "-") \(.html_url)" end' 2>&1); then
    read -r status conclusion url <<<"$line"
    echo "attempt ${attempt}: status=${status} conclusion=${conclusion} ${url}"
    case "$status:$conclusion" in
      completed:success)
        echo "::notice::${sha} passed its Tests run"
        exit 0 ;;
      completed:*)
        echo "::error::${sha} did not pass its Tests run (conclusion=${conclusion}): ${url}"
        exit 1 ;;
    esac
  else
    echo "attempt ${attempt}: could not read the Tests runs: ${line}" | head -c 400; echo
  fi
  [ "$attempt" = "$attempts" ] || sleep "$interval"
done

echo "::error::no finished Tests run for ${sha} after $((attempts * interval)) s"
exit 1
