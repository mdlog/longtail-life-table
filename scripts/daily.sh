#!/usr/bin/env bash
# The daily rerun: one more round of data, rebuild, re-check, publish.
#
#   pull    - on the final day only (see below): record the launch lists that have come of age, list the chain days that are over,
#             refresh every token's status, pull trades and liquidity events since the last round
#   build   - token tables and results/results.json from the stored responses
#   recheck - the same build a second time, compared with what the first one wrote
#   check   - the on-chain panel comparison (g); the prediction (e) once its target time has passed
#   upload  - the token tables, as the `snapshot` release (what the clean-machine job rebuilds from)
#   push    - plan, hash manifests, credits used, results, checks
#   check f - wait for the clean-machine job on that push, record whether it matched, push the register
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
# Credits (METHODS amendment 11). A round costs about 75,000 credits, not the few thousand a day
# first planned, and what is left pays for one more. So the only round still to come is the final
# one, on the submission day. On every other day nothing is fetched: the numbers are rebuilt from
# what is stored, re-checked and published as they are.
FINAL_DAY=${LONGTAIL_FINAL_DAY:-2026-12-15}
TODAY=$(date -u +%F)
if [[ "$TODAY" == "$FINAL_DAY" ]]; then
  # The final round. It may use the credits held back under the cap. It pulls right up to its data
  # time the tokens named in snapshot/final_round_tokens.json (made by scripts/final_round_tokens.py
  # from the rows stored before it) and every token that has no finished pull; the others are cut an
  # hour after their reported last trade, as in every round. A round already completed today is not
  # paid for twice: a second run finds every token marked and asks for nothing.
  LONGTAIL_BUDGET_CAP=${LONGTAIL_FINAL_CAP:-495000} "$BIN" pull --full-unpulled --full-tokens snapshot/final_round_tokens.json ${LONGTAIL_PULL_ARGS:-}
elif [[ "$TODAY" < "$FINAL_DAY" ]]; then
  echo "no round today: the remaining credits are kept for the final round on $FINAL_DAY"
else
  echo "no round today: the final round was on $FINAL_DAY and nothing is fetched after it"
fi
# The manifest is hashed once, just before the build, and not rewritten after it: results.json
# records the hash of this file, and the clean-machine job compares that with the committed copy.
# (The 11 Dec run rewrote it after checks g and e had stored more responses, so check f failed.)
# Responses the checks store below are hashed by the next run's manifest.
"$BIN" manifest
"$BIN" build
"$BIN" build --check
"$BIN" check g || echo "check g did not complete"
if [ -f checks/6e_prediction.json ]; then "$BIN" check e || echo "check e: not due yet"; fi

gh release view snapshot >/dev/null 2>&1 || gh release create snapshot --title "Frozen token tables" --notes "One row per token and definition (launch time, whether and when it ended, why) and one row of bookkeeping per token: what the published numbers are rebuilt from on a clean machine. File hashes: snapshot/tables_manifest.json. No API response is in here."
# files left over from an earlier upload would fail the hash check: remove any not in this upload
for old in $(gh release view snapshot --json assets --jq '.assets[].name'); do
  [ -f "$TABLES/$old" ] || gh release delete-asset snapshot "$old" --yes
done
gh release upload snapshot "$TABLES"/* --clobber

"$BIN" readme || echo "README status not rewritten"
git add snapshot results checks README.md
git commit -q -m "Daily run $(date -u +%F)" || echo "nothing new to commit"
git push -q

# Check f: the clean-machine job on the push just made. Its verdict is pushed as a second commit,
# whose own run is recorded by the next daily run.
sha=$(git rev-parse HEAD)
run=""
for _ in $(seq 1 30); do
  run=$(gh run list --workflow rebuild.yml --commit "$sha" --json databaseId --jq '.[0].databaseId // empty' || true)
  [ -n "$run" ] && break
  sleep 10
done
if [ -n "$run" ]; then gh run watch "$run" --exit-status >/dev/null 2>&1 || echo "the clean-machine job on $sha did not pass"; fi
"$BIN" check f || echo "check f did not complete"
"$BIN" readme || echo "README status not rewritten"
git add checks/register.json README.md
if git commit -q -m "Check f after the daily run $(date -u +%F)"; then git push -q; fi
