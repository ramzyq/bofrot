"""Optional on-device Whisper dictation backend for macOS (no API key needed).

Never downloads models, never writes audio to disk, and never falls back to a
cloud service. Active only when both `libBofrotWhisperDecode.dylib` and the
SHA-256-verified per-user model (`mac/speech_model.py`) are present.
"""
from __future__ import annotations

import ctypes
import os
import platform
from pathlib import Path
import sys
import threading
import time
from typing import Callable

import numpy as np

from data.storage import app_dir
from mac import speech_model as M
from voice.whisper import Detector, INITIAL_SILENCE_S, RATE, BLOCK

DYLIB_NAME = "libBofrotWhisperDecode.dylib"
MODEL_SUBDIR = "Speech Models"
RESULT_CAPACITY = 2048
CONTEXT_IDLE_SECONDS = 120


def default_model_dir() -> Path:
    return app_dir() / MODEL_SUBDIR


def find_dylib() -> Path | None:
    """Frozen builds load native code only from their own Frameworks folder."""
    if not getattr(sys, "frozen", False):
        return None
    macos = Path(sys.executable).resolve().parent
    contents = macos.parent
    if macos.name != "MacOS" or contents.name != "Contents" or contents.parent.suffix != ".app":
        return None
    frameworks = contents / "Frameworks"
    if frameworks.is_symlink():
        return None
    path = frameworks / DYLIB_NAME
    return path if path.is_file() and not path.is_symlink() else None


def _supported() -> bool:
    if sys.platform != "darwin" or platform.machine() != "arm64":
        return False
    version = platform.mac_ver()[0].split(".")
    return len(version) >= 2 and all(part.isdecimal() for part in version[:2]) and tuple(map(int, version[:2])) >= (14, 4)


def _load_dylib(path: Path | None):
    if path is None or not path.is_file() or path.is_symlink():
        raise RuntimeError("offline Whisper decoder library not found")
    lib = ctypes.CDLL(str(path))
    pcm = ctypes.POINTER(ctypes.c_float)
    lib.bofrot_whisper_has_signal.argtypes = [pcm, ctypes.c_int]
    lib.bofrot_whisper_has_signal.restype = ctypes.c_int
    lib.bofrot_whisper_open_fd.argtypes = [ctypes.c_int]
    lib.bofrot_whisper_open_fd.restype = ctypes.c_void_p
    lib.bofrot_whisper_close.argtypes = [ctypes.c_void_p]
    lib.bofrot_whisper_close.restype = None
    lib.bofrot_whisper_decode_context.argtypes = [ctypes.c_void_p, pcm, ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
    lib.bofrot_whisper_decode_context.restype = ctypes.c_int
    return lib


def decoder_available() -> bool:
    """Check the decoder before offering its model download; no model or mic needed."""
    if not _supported():
        return False
    try:
        _load_dylib(find_dylib())
    except (AttributeError, OSError, RuntimeError):
        return False
    return True


class LocalDecoder:
    """Reuse one verified model context for consecutive local utterances."""

    def __init__(self, model_dir: Path | None = None) -> None:
        self.model_dir = model_dir or default_model_dir()
        self._lib = None
        self._stamp = None
        self._context = None
        self._idle_timer = None
        self._lock = threading.Lock()

    def available(self) -> bool:
        return bool(_supported() and find_dylib() and (self.model_dir / M.LARGE_TURBO.name).is_file())

    def _load_lib(self):
        if self._lib is None:
            self._lib = _load_dylib(find_dylib())
        return self._lib

    def _verified_fd(self, cancel: threading.Event) -> int:
        if self._stamp is not None:
            try:
                return M.open_verified(self.model_dir, M.LARGE_TURBO, self._stamp)
            except (M.InstallError, OSError):
                self._drop_context()
                self._stamp = None
        self._stamp = M.verify(self.model_dir, M.LARGE_TURBO, cancel)
        return M.open_verified(self.model_dir, M.LARGE_TURBO, self._stamp)

    def prepare(self, cancel: threading.Event) -> None:
        """Check the decoder and verify model bytes before opening a microphone."""
        with self._lock:
            self._load_lib()
            os.close(self._verified_fd(cancel))

    def _drop_context(self) -> None:
        if self._idle_timer is not None:
            self._idle_timer.cancel()
            self._idle_timer = None
        if self._context is not None:
            self._lib.bofrot_whisper_close(self._context)
            self._context = None

    def _expire_context(self) -> None:
        with self._lock:
            # An older timer may have already started waiting on the lock.
            if self._idle_timer is threading.current_thread():
                self._drop_context()

    def _keep_context_warm(self) -> None:
        if self._idle_timer is not None:
            self._idle_timer.cancel()
        timer = threading.Timer(CONTEXT_IDLE_SECONDS, self._expire_context)
        timer.daemon = True
        self._idle_timer = timer
        timer.start()

    def decode(self, samples_int16: np.ndarray, cancel: threading.Event | None = None) -> str:
        """Decode mono 16 kHz int16 PCM in memory via the verified model fd."""
        if samples_int16.size == 0:
            return ""
        stop = cancel or threading.Event()
        with self._lock:
            if stop.is_set():
                return ""
            lib = self._load_lib()
            fd = self._verified_fd(stop)
            try:
                pcm = np.ascontiguousarray(samples_int16.astype(np.float32) / 32768.0, dtype=np.float32)
                samples = pcm.ctypes.data_as(ctypes.POINTER(ctypes.c_float))
                if stop.is_set() or not lib.bofrot_whisper_has_signal(samples, int(pcm.size)):
                    return ""
                if self._context is None:
                    self._context = lib.bofrot_whisper_open_fd(fd)
                    if not self._context:
                        self._context = None
                        raise RuntimeError("offline Whisper model load failed")
                if stop.is_set():
                    self._keep_context_warm()
                    return ""
                buf = ctypes.create_string_buffer(RESULT_CAPACITY)
                status = lib.bofrot_whisper_decode_context(
                    self._context, samples, int(pcm.size), buf, RESULT_CAPACITY,
                )
                if status < 0:
                    self._drop_context()
                    raise RuntimeError("offline Whisper decode failed")
                self._keep_context_warm()
            finally:
                os.close(fd)
        return buf.value.decode("utf-8", errors="replace").strip() if status == 1 and not stop.is_set() else ""


class LocalRecorder:
    """One-shot / push-to-talk 16 kHz recorder using sounddevice + Detector."""

    def __init__(
        self,
        decoder: LocalDecoder,
        *,
        stream_factory: Callable[[Callable], object] | None = None,
    ) -> None:
        self.decoder = decoder
        self._stream_factory = stream_factory
        self._busy = False
        self._stop = threading.Event()
        self._cancel = threading.Event()
        self._stop_on_pause = False

    @property
    def busy(self) -> bool:
        return self._busy

    def start(
        self,
        *,
        stop_on_pause: bool,
        wait_s: float,
        on_listening: Callable[[bool], None],
        on_heard: Callable[[str], None],
        on_error: Callable[[str], None],
    ) -> None:
        if self._busy:
            return
        self._busy = True
        self._stop.clear()
        self._cancel.clear()
        self._stop_on_pause = stop_on_pause

        def run() -> None:
            chunks: list[np.ndarray] = []
            det = Detector(stop_on_pause, wait_s)
            done = threading.Event()

            def feed(block: np.ndarray) -> None:
                if done.is_set():
                    return
                chunks.append(block)
                det.stop_on_pause = self._stop_on_pause
                if det.feed(block) == "done":
                    done.set()

            try:
                self.decoder.prepare(self._cancel)
            except (M.InstallError, AttributeError, OSError, RuntimeError):
                self._busy = False
                if not self._cancel.is_set():
                    on_error("offline_model")
                return
            if self._cancel.is_set() or self._stop.is_set():
                self._busy = False
                return

            stream = None
            try:
                stream = self._open_stream(feed)
                stream.start()
            except Exception:
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
                self._busy = False
                on_error("no_mic")
                return

            on_listening(True)
            try:
                while not (done.is_set() or self._stop.is_set() or self._cancel.is_set()):
                    time.sleep(0.02)
            finally:
                try:
                    stream.stop()
                except Exception:
                    pass
                try:
                    stream.close()
                except Exception:
                    pass

            if self._cancel.is_set():
                self._busy = False
                on_listening(False)
                return

            audio = np.concatenate(chunks) if chunks else np.zeros(0, np.int16)
            clip = det.speech(audio)
            on_listening(False)
            if clip is None:
                self._busy = False
                on_heard("")
                return
            try:
                text = self.decoder.decode(clip, self._cancel)
            except (M.InstallError, OSError, RuntimeError):
                self._busy = False
                on_error("offline_model")
                return
            self._busy = False
            if not self._cancel.is_set():
                on_heard(text)

        threading.Thread(target=run, name="bofrot-mac-whisper", daemon=True).start()

    def end_hold(self, keep_listening: bool = False) -> None:
        if keep_listening:
            self._stop_on_pause = True
        else:
            self._stop.set()

    def cancel(self) -> None:
        self._cancel.set()
        self._stop.set()

    def _open_stream(self, feed: Callable):
        if self._stream_factory is not None:
            return self._stream_factory(feed)
        import sounddevice as sd

        def callback(indata, _frames, _time, _status) -> None:
            feed(indata[:, 0].copy())

        return sd.InputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=BLOCK, callback=callback)
