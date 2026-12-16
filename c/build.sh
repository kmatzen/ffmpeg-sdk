#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

PKGS="libavfilter libavformat libavcodec libswscale libswresample libavutil"
if ! command -v pkg-config >/dev/null 2>&1; then
  echo "pkg-config is required to build libffir" >&2
  exit 2
fi
CFLAGS=$(pkg-config --cflags $PKGS)
LIBS=$(pkg-config --libs $PKGS)
CC=${CC:-cc}

mkdir -p build/c
$CC -std=c11 -O2 -Wall -Wextra -Wno-unused-parameter -fPIC -c c/ffir_json.c -o build/c/ffir_json.o
$CC -std=c11 -O2 -Wall -Wextra -Wno-unused-parameter -fPIC -c c/ffir.c -o build/c/ffir.o $CFLAGS
$CC -std=c11 -O2 -Wall -Wextra -Wno-unused-parameter -fPIC -c c/ffir_exec.c -o build/c/ffir_exec.o $CFLAGS

$CC -std=c11 -O2 -Wall -Wextra -fPIC -c c/ffir_video.c -o build/c/ffir_video.o $CFLAGS
ar rcs build/libffir.a build/c/ffir_json.o build/c/ffir.o build/c/ffir_exec.o build/c/ffir_video.o

$CC -std=c11 -O2 -Wall -Wextra -Wno-unused-parameter c/ffir_cli.c build/libffir.a -o build/ffir $CFLAGS $LIBS -lm

if [ -f c/test_ffir.c ]; then
  $CC -std=c11 -O2 -Wall -Wextra -Wno-unused-parameter c/test_ffir.c build/libffir.a -o build/test_ffir $CFLAGS $LIBS -lm
fi

echo "built build/libffir.a and build/ffir"
