#!/usr/bin/env bash
# Checks that a running demo answers with a real forecast.
set -euo pipefail
curl -fsS --retry 20 --retry-delay 3 --retry-all-errors --max-time 60 "$1/healthz" >/dev/null
answer=$(curl -fsS --max-time 60 "$1/api/forecast?query=product_sales&months=6&index=true")
python3 -c '
import json, sys
r = json.loads(sys.argv[1])
assert r["added"] and r["today_ms"] < 66 and len(r["points"]) > 10, r
print("ok:", r["added"])
' "$answer"
