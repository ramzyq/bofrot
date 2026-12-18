"""His voice on a Mac: the built-in `say`, made small and cute by voice/robot.py."""
from __future__ import annotations

import os
import queue
import re
import subprocess
import tempfile
import time
import wave

import numpy as np
from PySide6.QtCore import QObject, Signal

from mac import system

FRIEND_SPEED = 2                  # robot "steps" higher, for Pip
SILLY = {"Albert", "Bad News", "Bahh", "Bells", "Boing", "Bubbles", "Cellos", "Good News", "Jester", "Organ",
         "Superstar", "Trinoids", "Whisper", "Wobble", "Zarvox", "Fred", "Junior", "Ralph", "Kathy"}


def parse_voices(text: str) -> list[tuple[str, str]]:
    """[(name, "en_GB")] from `say -v ?`: English ones, without the novelty voices."""
    found = re.findall(r"^(.+?)\s+([a-z]{2}_[A-Z]{2})\s+#", text, re.M)
    return [(n, lang) for n, lang in found if lang.startswith("en") and n not in SILLY and "(" not in n]


def render(text: str, voice: str | None, rate: int, drop: int, robot: bool) -> np.ndarray:
    """int16 mono at 22050 Hz."""
    from voice.robot import cute, speedup
    fd, path = tempfile.mkstemp(suffix=".wav", prefix="bofrot-")
    os.close(fd)
    try:
        speed = max(90, round(rate / speedup(drop))) if robot else rate
        args = ["/usr/bin/say", "-o", path, "--file-format=WAVE", "--data-format=LEI16@22050", "-r", str(speed), "-f", "-"]
        subprocess.run(args + (["-v", voice] if voice else []), input=text.replace("[[", "").encode("utf-8"), timeout=30,
                       check=True, capture_output=True)
        with wave.open(path) as w:
            audio = np.frombuffer(w.readframes(w.getnframes()), np.int16)[::w.getnchannels()]
    finally:
        os.unlink(path)
    return cute(audio, 22050, drop=drop) if robot and audio.size else audio


def speaker_run(self) -> None:
    """The worker thread of voice/tts.py's Speaker: same queue, same signals."""
    import sounddevice as sd
    from voice.robot import RATE_DROP
    from voice.tts import DEFAULT_RATE, RENDER_RATE, VoiceInfo
    found = parse_voices(system.run("/usr/bin/say", "-v", "?", timeout=20) or "")
    names = [n for n, _ in found]
    self.voices = [VoiceInfo(n, f"{n} ({lang[-2:]})") for n, lang in found]
    self.ready.emit(list(self.voices))
    voice = next((n for n in ("Daniel", "Samantha") if n in names), None)
    rate, speaking, ends = DEFAULT_RATE, None, 0.0
    while True:
        try:
            cmd = self._q.get(timeout=0.03) if speaking is not None else self._q.get()
        except queue.Empty:
            cmd = None
        try:
            if cmd is not None and cmd[0] == "config":
                voice = cmd[1] if cmd[1] in names else voice
                rate = int(cmd[2]) if cmd[2] else rate
            elif cmd is not None:
                if speaking is not None:
                    sd.stop()
                    self.finished.emit(speaking)
                    speaking = None
                if cmd[0] == "quit":
                    return
                if cmd[0] == "say":
                    _, text, sid, friend = cmd
                    if not text or self._superseded():
                        self.finished.emit(sid)
                        continue
                    other = next((n for n in ("Samantha", "Karen", "Moira") if n in names and n != voice), voice)
                    audio = render(text, other if friend else voice, rate, RATE_DROP + (FRIEND_SPEED if friend else 0),
                                   self.robot or friend)
                    if not audio.size or self._superseded():
                        self.finished.emit(sid)
                        continue
                    sd.play(audio, RENDER_RATE)
                    seconds = audio.size / RENDER_RATE
                    ends, speaking = time.monotonic() + seconds + 0.1, sid
                    self.started.emit(sid, seconds)
            if speaking is not None and time.monotonic() >= ends:
                self.finished.emit(speaking)
                speaking = None
        except Exception as e:                       # no speakers, no voices: keep the thread alive
            print(f"Bofrot: speech error: {type(e).__name__}: {e}")
            speaking = None
            if cmd is not None and cmd[0] == "say":
                self.finished.emit(cmd[2])


class MacListener(QObject):
    """Provides local Whisper only when the user explicitly selects offline voice."""
    partial, heard, listening = Signal(str), Signal(str), Signal(bool)
    woke, error = Signal(), Signal(str)

    def __init__(self, *, offline_enabled=None, local_recorder=None) -> None:
        super().__init__()
        self._offline_enabled = offline_enabled or (lambda: False)
        self._recorder = local_recorder

    def _get_recorder(self):
        if self._recorder is None:
            from mac.whisper_local import LocalDecoder, LocalRecorder
            self._recorder = LocalRecorder(LocalDecoder())
        return self._recorder

    @property
    def available(self) -> bool:
        try:
            return bool(self._offline_enabled() and self._get_recorder().decoder.available())
        except Exception:
            return False

    @property
    def busy(self) -> bool:
        return bool(self._recorder is not None and self._recorder.busy)

    def _start(self, *, stop_on_pause: bool, wait_s: float = 6.0) -> None:
        if not self._offline_enabled():
            self.error.emit("needs_key")
            return
        if not self.available:
            self.error.emit("offline_model")
            return
        self._get_recorder().start(
            stop_on_pause=stop_on_pause,
            wait_s=wait_s,
            on_listening=self.listening.emit,
            on_heard=self.heard.emit,
            on_error=self.error.emit,
        )

    def begin_hold(self) -> None:
        self._start(stop_on_pause=False)

    def listen_once(self, wait_s: float = 6.0) -> None:
        self._start(stop_on_pause=True, wait_s=wait_s)

    def end_hold(self, keep_listening: bool = False) -> None:
        if self._recorder is not None:
            self._recorder.end_hold(keep_listening=keep_listening)

    def cancel(self) -> None:
        if self._recorder is not None:
            self._recorder.cancel()

    def set_wake(self, on: bool) -> None:
        pass

    def warm_up(self) -> None:
        pass

    def shutdown(self) -> None:
        self.cancel()
