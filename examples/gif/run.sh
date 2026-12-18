#!/usr/bin/env bash
# Compile the two .ff files into portable pipeline JSON, then optionally run them.
set -euo pipefail
plan=false
if [[ ${1:-} == --plan ]]; then
    plan=true
    shift
fi
if [[ $# != 2 || ! -f $1 ]]; then
    echo "Usage: $0 [--plan] INPUT NEW_DIRECTORY" >&2
    exit 2
fi
# Support both an installed command and an uninstalled source checkout.
sdk=(ffmpeg-sdk)
if ! command -v ffmpeg-sdk >/dev/null; then
    sdk=(python -m ffmpeg_sdk.cli)
fi
here=$(cd "$(dirname "$0")" && pwd)
input=$(cd "$(dirname "$1")" && pwd)/$(basename "$1")
mkdir -- "$2"
out=$(cd "$2" && pwd)
params=(--set "in=$input" --set "palette=$out/palette.png")
"${sdk[@]}" parse "$here/palette.ff" "${params[@]}" -o "$out/palette.json"
"${sdk[@]}" parse "$here/encode.ff" "${params[@]}" --set "out=$out/preview.gif" -o "$out/encode.json"
if [[ $plan == false ]]; then
    for pass in palette encode; do
        "${sdk[@]}" run --ir "$out/$pass.json" --probe-inputs --no-overwrite --quiet --json \
            > "$out/$pass-receipt.json"
    done
    echo "$out/preview.gif"
fi
