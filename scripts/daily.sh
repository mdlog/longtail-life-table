#!/usr/bin/env bash
# The daily rerun: one more round of data, rebuild, re-check, publish.
#
#   pull   - refresh every token's status, pull trades and liquidity events since the last round
#   build  - token table and results/results.json from the stored responses
#   check  - the on-chain panel comparison (g); the prediction (e) once its target time has passed
#   upload - the stored responses, as the `snapshot` release (what the clean-machine job rebuilds from)
#   push   - plan, hash manifest, credits used, results, checks
#
# The push starts the GitHub Actions job, which rebuilds every number from the
# uploaded responses and publishes the page only if they match.
set -euo pipefail
cd "$(dirname "$0")/.."
BIN=${LONGTAIL_BIN:-.venv/bin/longtail}
OUT=${LONGTAIL_UPLOAD_DIR:-/var/tmp/longtail/upload}

"$BIN" pull
"$BIN" build
"$BIN" check g || echo "check g did not complete"
if [ -f checks/6e_prediction.json ]; then "$BIN" check e || echo "check e: not due yet"; fi
"$BIN" manifest

rm -rf "$OUT" && mkdir -p "$OUT"
tar -cf - -C data raw | split -b 1900m - "$OUT/raw.tar.part-"
gh release view snapshot >/dev/null 2>&1 || gh release create snapshot --title "Stored API responses" --notes "The append-only raw store the published numbers are rebuilt from. File hashes: snapshot/raw_manifest.json."
# parts left over from a larger earlier upload would corrupt the archive: remove any not in this upload
for old in $(gh release view snapshot --json assets --jq '.assets[].name'); do
  [ -f "$OUT/$old" ] || gh release delete-asset snapshot "$old" --yes
done
gh release upload snapshot "$OUT"/raw.tar.part-* --clobber

git add snapshot results checks
git commit -q -m "Daily run $(date -u +%F)" || echo "nothing new to commit"
git push -q
