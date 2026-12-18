#!/usr/bin/env bash
# Use an unpacked FFmpeg source tree and an activated Emscripten SDK.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
src=$(cd "${FFMPEG_SRC:?Set FFMPEG_SRC to an FFmpeg 7+ source tree}" && pwd)
out="$root/build/wasm"
deps="$out/deps"
mkdir -p "$out/ffmpeg"
cd "$out/ffmpeg"
if [[ ! -f "$deps/lib/libavformat.a" ]]; then
    # Source paths in FFmpeg assertions and Git metadata otherwise vary after extraction.
    export revision="$(cat "$src/RELEASE")"
    "$src/configure" --prefix="$deps" --cc=emcc --cxx=em++ --ar=emar \
        --ranlib=emranlib --nm=llvm-nm --target-os=none --arch=x86_32 --enable-cross-compile \
        --extra-cflags="-ffile-prefix-map=$src=ffmpeg" \
        --disable-asm --disable-inline-asm --disable-x86asm --disable-pthreads \
        --disable-autodetect --disable-network --disable-programs --disable-doc \
        --disable-avdevice --disable-avfilter --disable-debug --disable-everything \
        --enable-decoder=h264,hevc,ffv1 --enable-encoder=ffv1 \
        --enable-demuxer=mov,matroska --enable-muxer=matroska \
        --enable-parser=h264,hevc --enable-protocol=file
    emmake make -j"${JOBS:-4}"
    emmake make install
fi
emcc -O2 -std=c11 -I"$deps/include" -I"$root/c" -c "$root/c/ffir_video.c" -o "$out/video.o"
em++ -O2 -std=c++17 -fwasm-exceptions --bind -I"$root/c" "$root/wasm/bindings.cpp" \
    "$out/video.o" -L"$deps/lib" -lavformat -lavcodec -lswscale -lswresample -lavutil \
    -sMODULARIZE -sEXPORT_ES6 -sALLOW_MEMORY_GROWTH -sENVIRONMENT=node,web,worker \
    -sEXPORTED_RUNTIME_METHODS=FS -sFILESYSTEM=1 -o "$out/video.mjs"
