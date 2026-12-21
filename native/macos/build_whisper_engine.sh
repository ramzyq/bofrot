#!/bin/bash
# Build the arm64 decoder from pinned whisper.cpp source. No Whisper model weights are downloaded.
set -euo pipefail
[[ "$(/usr/bin/uname -m)" == arm64 ]]
here="$(cd "$(dirname "$0")" && pwd)"
root="$(cd "$here/../.." && pwd)"
work="${1:?whisper build workspace required}"
revision=96ec4d9823e9d0211944172da35f9f29134af990
mkdir -p "$work" "$root/build/offline-whisper"
if [[ ! -d "$work/engine/.git" ]]; then
    /usr/bin/git init -q "$work/engine"
    /usr/bin/git -C "$work/engine" fetch --no-tags --depth=1 \
        https://github.com/ggml-org/whisper.cpp.git "$revision"
    /usr/bin/git -C "$work/engine" checkout -q --detach FETCH_HEAD
fi
test "$(/usr/bin/git -C "$work/engine" rev-parse HEAD)" = "$revision"
test -z "$(/usr/bin/git -C "$work/engine" status --porcelain)"
cmake -S "$work/engine" -B "$work/build" \
    -DCMAKE_BUILD_TYPE=Release -DCMAKE_OSX_ARCHITECTURES=arm64 -DCMAKE_OSX_DEPLOYMENT_TARGET=14.4 \
    -DBUILD_SHARED_LIBS=OFF -DGGML_NATIVE=OFF -DGGML_ACCELERATE=ON -DGGML_METAL=OFF \
    -DGGML_BLAS=ON -DGGML_BLAS_VENDOR=Apple -DGGML_OPENMP=OFF -DGGML_RPC=OFF \
    -DWHISPER_CURL=OFF -DWHISPER_SDL2=OFF -DWHISPER_BUILD_SERVER=OFF \
    -DWHISPER_BUILD_TESTS=OFF -DWHISPER_BUILD_EXAMPLES=OFF
cmake --build "$work/build" --parallel 3
/bin/bash "$here/build_whisper_decode.sh" "$work" "$root/build/offline-whisper/libBofrotWhisperDecode.dylib"
cp "$work/engine/LICENSE" "$root/build/offline-whisper/whisper.cpp-LICENSE"
