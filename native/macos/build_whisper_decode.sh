#!/bin/bash
# Build libBofrotWhisperDecode.dylib (arm64) from verified local whisper.cpp archives.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
work="${1:?whisper build directory required}"
out="${2:?output dylib path required}"
/bin/bash "$here/verify_whisper_artifacts.sh" "$work" engine-only
tmp="$(mktemp -d "${TMPDIR:-/tmp}/bofrot-whisper-decode.XXXXXX")"
trap 'rm -f "$tmp/decode.o"; rmdir "$tmp"' EXIT
/usr/bin/xcrun clang -std=c11 -D_DARWIN_C_SOURCE -O2 -fPIC -arch arm64 -mmacosx-version-min=14.4 \
    -c "$here/WhisperDecode.c" -I"$work/engine/include" -I"$work/engine/ggml/include" -o "$tmp/decode.o"
/usr/bin/xcrun clang++ -dynamiclib -arch arm64 -mmacosx-version-min=14.4 \
    -install_name "@rpath/libBofrotWhisperDecode.dylib" \
    "$tmp/decode.o" \
    "$work/build/src/libwhisper.a" \
    "$work/build/ggml/src/libggml.a" \
    "$work/build/ggml/src/libggml-cpu.a" \
    "$work/build/ggml/src/ggml-blas/libggml-blas.a" \
    "$work/build/ggml/src/libggml-base.a" \
    -framework Accelerate -o "$out"
/usr/bin/codesign --force --sign - "$out"
