#!/usr/bin/env bash
# The daily rerun: one more round of data, rebuild, re-check, publish.
#
#   pull    - record the launch lists that have come of age, list the chain days that are over,
#             refresh every token's status, pull trades and liquidity events since the last round
#   build   - token tables and results/results.json from the stored responses
#   recheck - the same build a second time, compared with what the first one wrote
#   check   - the on-chain panel comparison (g); the prediction (e) once its target time has passed
#   upload  - the token tables, as the `snapshot` release (what the clean-machine job rebuilds from)
#   push    - plan, hash manifests, credits used, results, checks
#
# The stored API responses stay on this machine: CoinGecko's API terms do not allow republishing
# them. Only their hashes (snapshot/raw_manifest.json) and the token tables built from them go out.
# The push starts the GitHub Actions job, which rebuilds every number from the uploaded tables and
# publishes the page only if they match.
set -euo pipefail
cd "$(dirname "$0")/.."
BIN=${LONGTAIL_BIN:-.venv/bin/longtail}
# one run at a time: a run still going when the next is due makes the next one wait
mkdir -p data/work
exec 9>data/work/daily.lock
flock 9
TABLES=${LONGTAIL_TABLES_DIR:-data/work/tables}

"$BIN" budget --sync || echo "could not read the credit count from the API"
# The round on the submission day is the final one: every token's trades right up to its data time
# (METHODS amendment 7). Earlier rounds cut a quiet token an hour after its reported last trade.
FULL=""
if [[ "$(date -u +%F)" > "${LONGTAIL_FINAL_DAY:-2026-12-14}" ]]; then FULL="--full"; fi
"$BIN" pull $FULL
"$BIN" build
"$BIN" build --check
"$BIN" check g || echo "check g did not complete"
if [ -f checks/6e_prediction.json ]; then "$BIN" check e || echo "check e: not due yet"; fi
"$BIN" manifest

gh release view snapshot >/dev/null 2>&1 || gh release create snapshot --title "Frozen token tables" --notes "One row per token and definition (launch time, whether and when it ended, why) and one row of bookkeeping per token: what the published numbers are rebuilt from on a clean machine. File hashes: snapshot/tables_manifest.json. No API response is in here."
# files left over from an earlier upload would fail the hash check: remove any not in this upload
for old in $(gh release view snapshot --json assets --jq '.assets[].name'); do
  [ -f "$TABLES/$old" ] || gh release delete-asset snapshot "$old" --yes
done
gh release upload snapshot "$TABLES"/* --clobber

git add snapshot results checks
git commit -q -m "Daily run $(date -u +%F)" || echo "nothing new to commit"
git push -q
