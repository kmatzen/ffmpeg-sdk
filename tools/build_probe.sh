#!/usr/bin/env bash
# Build tools/av_probe.c against the installed libav*; SPEC.md §7. The census gate
# compares the probe's linked versions against the CLI build, so they cannot drift.
set -uo pipefail
cd "$(dirname "$0")/.."

PKGS="libavcodec libavformat libavutil libavfilter libswscale libavdevice"
if ! command -v pkg-config >/dev/null 2>&1; then
  echo "pkg-config is required to build the probe" >&2
  exit 2
fi
CFLAGS=$(pkg-config --cflags $PKGS) || { echo "pkg-config --cflags failed for $PKGS" >&2; exit 2; }
LIBS=$(pkg-config --libs $PKGS) || { echo "pkg-config --libs failed for $PKGS" >&2; exit 2; }

mkdir -p build
# shellcheck disable=SC2086  # $CFLAGS and $LIBS are word-split on purpose
cc -O1 -Wall -Wextra -Wno-unused-parameter -o build/av_probe tools/av_probe.c $CFLAGS $LIBS -lm
rc=$?
if [ $rc -ne 0 ]; then
  echo "build failed ($rc)" >&2
  exit $rc
fi
echo "built build/av_probe"
# The TSV is the census's input, so building also refreshes it; the probe's own
# library versions ride in its first line and the census gate compares them
# against the CLI build.
# The protocol list is CLI output, and the probe needs one name per protocol call.
ffmpeg -hide_banner -protocols 2>/dev/null | awk '/:$/ {next} NF {print $1}' \
    | sort -u > build/protocols.txt
AV_PROBE_PROTOCOLS=build/protocols.txt ./build/av_probe > build/av_probe.tsv 2> build/av_probe.err
head -1 build/av_probe.tsv
wc -l < build/av_probe.tsv | tr -d " " | sed "s/^/probe rows: /"
