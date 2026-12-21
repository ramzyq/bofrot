#!/bin/bash
# Verifies prebuilt local inputs. No network.
set -euo pipefail
path="${1:?whisper build directory required}"
test "$(/usr/bin/git -C "$path/engine" rev-parse HEAD)" = 96ec4d9823e9d0211944172da35f9f29134af990
test -z "$(/usr/bin/git -C "$path/engine" status --porcelain)"
if [ "${2:-}" != engine-only ]; then
    printf '%s  %s\n' c77c5766f1cef09b6b7d47f21b546cbddd4157886b3b5d6d4f709e91e66c7c2b "$path/ggml-tiny.en-q5_1.bin" | /usr/bin/shasum -a 256 -c
fi
grep -qx 'WHISPER_CURL:BOOL=OFF' "$path/build/CMakeCache.txt"
grep -qx 'BUILD_SHARED_LIBS:BOOL=OFF' "$path/build/CMakeCache.txt"
grep -qx 'GGML_METAL:BOOL=OFF' "$path/build/CMakeCache.txt"
grep -qx 'WHISPER_BUILD_SERVER:BOOL=OFF' "$path/build/CMakeCache.txt"
grep -qx 'WHISPER_SDL2:BOOL=OFF' "$path/build/CMakeCache.txt"
grep -qx 'GGML_RPC:BOOL=OFF' "$path/build/CMakeCache.txt"
