#!/usr/bin/env bash
# Run in a disposable checkout. FFmpeg options and diagnostics vary by build.
set -euo pipefail
tools/build_probe.sh
changed=$(python3 - <<'PYTHON'
import json
from tools import census

with open("ledger/ledger.json") as ledger:
    recorded = json.load(ledger)["build"]
print(census.build_identity() != recorded)
PYTHON
)
if [[ "$changed" == True ]]; then
  echo "FFmpeg build changed. Regenerating build-specific snapshots."
  python3 tools/make_ledger.py
  python3 tools/make_surface.py
  python3 tools/capture_runtime.py
fi
# Keep byte_identity.json as the regression baseline across builds.
exec tools/check.sh verbose
