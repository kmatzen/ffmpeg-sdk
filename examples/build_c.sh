#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
c/build.sh
libs=$(pkg-config --libs libavfilter libavformat libavcodec libswscale libswresample libavutil)
for src in gif/gif_passes extract_frame; do
    # pkg-config produces a list of link flags.
    # shellcheck disable=SC2086
    "${CC:-cc}" -std=c11 -Wall -Wextra -Ic "examples/$src.c" build/libffir.a $libs -lm \
        -o "build/${src##*/}"
done
