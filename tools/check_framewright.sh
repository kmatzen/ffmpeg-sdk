#!/usr/bin/env bash
# Run the public consumer's tests unchanged against the example facade.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
suite=$(cd "${1:?Provide a Framewright checkout}" && pwd)
fixtures=$(mktemp -d)
trap 'rm -rf "$fixtures"' EXIT
ffmpeg -v error -f lavfi -i "color=c=red:size=1280x720:rate=30:duration=0.1" \
    -c:v libx264 -pix_fmt yuv420p -colorspace bt709 -color_primaries bt709 \
    -color_trc bt709 -color_range tv "$fixtures/bt709_limited.mp4"
ffmpeg -v error -f lavfi -i "color=c=0xD04020:size=192x108:rate=30:duration=0.1" \
    -vf "format=gbrp,zscale=matrix=2020_ncl:range=limited:rangein=full,format=yuv420p10le" \
    -c:v libx265 -x265-params "lossless=1:colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:range=limited:log-level=error" \
    -colorspace bt2020nc -color_primaries bt2020 -color_trc smpte2084 \
    -color_range tv -tag:v hvc1 "$fixtures/hdr10_matrix.mp4"
cd "$fixtures"
export TEST_FIXTURES_DIR="$fixtures"
export PYTHONPATH="$root/examples/framewright_compat:$root${PYTHONPATH:+:$PYTHONPATH}"
python -m pytest --import-mode=importlib -q "$suite/python/tests/test_bindings.py"
