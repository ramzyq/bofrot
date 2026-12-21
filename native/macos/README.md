# Optional Offline Whisper Dictation on macOS

Bofrot on macOS normally uses its existing hosted speech service (Bofrot shared
or your Groq key). If you want
**offline, no-key speech-to-text** on Apple Silicon, `mac/voice.py` can optionally
load a locally compiled `libBofrotWhisperDecode.dylib` (`whisper.cpp`) and a
verified per-user **Whisper Large v3 Turbo Q5** model (`574 MB`).

No model weights are bundled in Git or the app, and nothing is downloaded
automatically. The Apple Silicon DMG includes the signed decoder. Offline
voice is not offered on Intel or before macOS 14.4.

## 1. Build a local app bundle (contributors)

Install CMake and the Xcode command-line tools, then on Apple Silicon run:

```sh
bash native/macos/build_whisper_engine.sh "$(mktemp -d)"
pyinstaller --noconfirm packaging/bofrot.spec
```

This builds the pinned whisper.cpp source into
`build/offline-whisper/libBofrotWhisperDecode.dylib`, without model weights.
PyInstaller includes that binary and its license, placing the decoder in the
app’s signed `Contents/Frameworks` directory. Only packaged apps offer offline
voice. They load their bundled decoder and ignore environment and user-data overrides.

## 2. Install & Verify the Model

`mac/speech_model.py` pins the exact URL, byte size (`574,041,195`), and SHA-256
(`394221709cd5ad1f40c46e6031ca61bce88931e6e088c188294c6d5a55ffa7e2`) of
`ggml-large-v3-turbo-q5_0.bin`, saving it privately (`0700` folder / `0400` file)
under `~/Library/Application Support/Bofrot/Speech Models/`.
In **Settings → Voice → Offline speech model**, confirm the download or verify an
existing model. Then select **Use on-device dictation only**. Both the chat mic
and push-to-talk use the local backend; wake word and hands-free follow-up are
paused while this is selected. Bofrot never falls back to cloud dictation in
this mode, even when the decoder or model is missing. The existing AI chat
provider is unchanged: after dictation, ordinary AI chat may still send text
according to that setting.

The verified model is loaded on the first spoken utterance and reused for
subsequent utterances. It is released after two minutes without decoding.
Each decode still checks that the verified model file has not changed.
