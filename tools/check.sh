#!/usr/bin/env bash
# Every gate this spec ships with, in one command. Usage: README.md.
set -uo pipefail
cd "$(dirname "$0")/.."
V=${1:-}
run() {
  local name="$1"; shift
  local out; out=$("$@" 2>&1); local rc=$?
  if [ -n "$V" ]; then printf '\n===== %s =====\n%s\n' "$name" "$out"; fi
  printf '%-22s %s\n' "$name" "$(printf '%s' "$out" | tail -1)"
  [ $rc -eq 0 ] && printf '%-22s exit 0\n' "  ($name)" || printf '%-22s exit %d\n' "  ($name)" $rc
  LAST_RC=$(( LAST_RC + rc ))
}
LAST_RC=0
echo "ffmpeg-ir gates, against $(ffmpeg -version 2>/dev/null | head -1 | cut -d' ' -f3)"
# The probe is a compiled artifact, so the gate builds it first: a libav* upgrade
# that breaks the probe must redden here, not surface as a census with no filters.
if [ -f tools/av_probe.c ]; then
  if ! out=$(tools/build_probe.sh 2>&1); then
    echo "probe build  FAILED  (skipping the census: build/av_probe.tsv belongs to the previous build, and a stale surface is worse than a red gate)"
    printf '%s\n' "$out" | tail -12
    exit 1
  fi
fi
run "census+ledger"   python3 tools/census.py gate
run "ledger fresh"    python3 tools/make_ledger.py --check
run "schema format"   python3 tools/fmt_schema.py --check
run "surface fresh"   python3 tools/make_surface.py --check
run "surface checks"  python3 tools/make_surface.py
run "reproducible"    python3 tools/check_reproducible.py
run "ir schema"       env -u PYTHONPATH uv run --with jsonschema python tools/validate_ir.py
run "filter binding" python3 tools/check_positional.py
run "typed validate"  python3 tools/validate_surface.py ir/examples/*.ir.json --time --repeat 3
run "run plan"      python3 tools/check_run.py
run "typed runtime"   python3 tools/check_runtime.py
run "pre-flight"      python3 tools/check_preflight.py
run "c libav backend" env -u PYTHONPATH uv run --with jsonschema python tools/check_c_backend.py
run "byte identity"  python3 tools/byte_identity.py --check
run "fixtures fresh"  python3 tools/capture_runtime.py --check
run "argv round-trip" env -u PYTHONPATH uv run --with jsonschema python tools/ir_roundtrip.py
run "pytest gates"    env -u PYTHONPATH uv run --with jsonschema --with pytest --with numpy python -m pytest -q tests/
echo
if [ $LAST_RC -eq 0 ]; then echo "ALL GATES GREEN"; else echo "GATES RED ($LAST_RC)"; fi
exit $LAST_RC
