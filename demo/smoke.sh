#!/usr/bin/env bash
# Checks that a running demo answers with a real forecast.
set -euo pipefail
curl -fsS --retry 20 --retry-delay 3 --retry-all-errors --max-time 60 "$1/healthz" >/dev/null
answer=$(curl -fsS --max-time 60 "$1/api/check?page=search&rows=1000000&growth=10&now_ms=80&limit_ms=300")
python3 -c '
import json, sys
r = json.loads(sys.argv[1])
assert 0 < r["likely_day"] < 730 and r["fix"]["likely_day"] is None, r
print("ok: slow after", r["likely_day"], "days")
' "$answer"
