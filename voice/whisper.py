"""Bofrot's ears, version 2: record the mic and transcribe with Whisper (Groq).

Windows' own dictation often came back empty for an unpackaged app, so when
there's a Groq key he records the mic himself (sounddevice) and sends the
clip to Groq's Whisper. Without a key he falls back to Windows dictation.

Recording:
  * Opening the mic takes about a second, so the stream stays open ("warm")
    for WARM_S after each use (conversation replies start at once) and is
    opened while he's still saying "Yes?" after the wake word. Everything
    from the moment you're asked to speak is kept, so first words survive.
    Audio is only looked at while he's actually listening.
  * A simple energy detector finds speech: the noise floor is learned from
    the first fraction of a second, speech is anything well above it, and a
    pause after speech ends the message.
  * Push-to-talk records until the key is released; a tap, the mic button,
    the wake word and conversation mode stop after a pause.

With the wake word on, the stream stays open and its sound goes to voice/wake.py, which
listens for his name on this PC. The last two seconds are kept in memory, so "Hey Bofrot,
what time is it?" works in one breath.

Only the recorded clip is sent, only to the provider the key belongs to, and
nothing is saved to disk.
"""
from __future__ import annotations

import io
import json
import re
import threading
import time
import urllib.error
import uuid
import wave
from collections import deque

import numpy as np
from PySide6.QtCore import QObject, Signal

from brain import net
from voice.vlog import vlog

RATE = 16000                 # Whisper's native rate
BLOCK = 480                  # 30 ms
CALIBRATE_S = 0.25           # noise floor measured from the first quarter second
START_FACTOR = 3.2           # speech: this many times louder than the floor...
MIN_SPEECH_RMS = 220.0       # ...and at least this loud (int16 RMS)
MAX_FLOOR = 450.0            # a noisier "floor" than this is really you talking already
START_BLOCKS = 3             # 90 ms of loudness counts as speech starting
END_SILENCE_S = 0.9          # a pause this long after speech ends the message
INITIAL_SILENCE_S = 6.0      # nobody said anything
MAX_S = 30.0                 # hard cap on one message
WARM_S = 45.0                # keep the mic stream open this long after use
PRE_ROLL_S = 0.35            # kept before the detected start of speech
MIN_SPEECH_S = 0.25          # shorter than this is a click or a cough
RECENT_BLOCKS = 70           # 2.1 s kept in memory while listening for his name
STALE_S = 4.0                # no sound data for this long: the mic went away, open it again
RETRY_S = 10.0

URL = "https://api.groq.com/openai/v1/audio/transcriptions"
MODELS = ("whisper-large-v3-turbo", "whisper-large-v3")
TIMEOUT = 20
# Whisper invents these on near-silence.
_HALLUCINATIONS = re.compile(
    r"^\W*(?:thanks? (?:you )?for watching.*|you|\.*|subtitles? by.*|please subscribe.*)\W*$", re.I)
# These too, but they're also things you really say: only dropped if the clip was faint.
_MAYBE = re.compile(r"^\W*(?:thanks?(?: you)?(?: so much)?|bye|okay)\W*$", re.I)
CLEAR = 2.5                  # this many times over the threshold is clearly a voice


class SttError(Exception):
    def __init__(self, kind: str) -> None:            # auth, offline, rate, server, no_mic
        super().__init__(kind)
        self.kind = kind


def to_wav(samples: np.ndarray) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(samples.astype(np.int16).tobytes())
    return buf.getvalue()


def invented(text: str, clear: bool) -> bool:
    """Did Whisper make this up out of noise?"""
    return bool(_HALLUCINATIONS.match(text) or (not clear and _MAYBE.match(text)))


def _body(e) -> bytes:
    try:
        return e.read() or b""
    except OSError:
        return b""


def transcribe(wav: bytes, key: str, prompt: str = "Hey Bofrot,", clear: bool = False, url: str = URL) -> str:
    """Send a WAV clip to Whisper (Groq, or the shared brain); returns the text ("" if nothing was said)."""
    last: SttError | None = None
    for model in MODELS:
        boundary = uuid.uuid4().hex
        parts = []
        for name, value in (("model", model), ("response_format", "json"), ("temperature", "0"),
                            ("language", "en"), ("prompt", prompt)):
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'
                         .encode())
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="speech.wav"\r\n'
                     f"Content-Type: audio/wav\r\n\r\n".encode() + wav + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        headers = {"Authorization": f"Bearer {key}", "User-Agent": "Bofrot",
                   "Content-Type": f"multipart/form-data; boundary={boundary}"}
        try:
            text = (json.loads(net.send("POST", url, headers, b"".join(parts), TIMEOUT).decode("utf-8"))
                    .get("text") or "").strip()
            return "" if invented(text, clear) else text
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise SttError("auth")
            if e.code == 429:
                raise SttError("used_up" if b"used_up" in _body(e) else "rate")
            if e.code in (400, 404):
                last = SttError("server")             # model retired: try the next one
                continue
            raise SttError("server")
        except OSError:
            raise SttError("offline")
        except ValueError:
            raise SttError("server")
    raise last or SttError("server")


class Detector:
    """Finds where speech starts and ends in a stream of 30 ms blocks."""

    def __init__(self, stop_on_pause: bool, wait_s: float = INITIAL_SILENCE_S) -> None:
        self.stop_on_pause = stop_on_pause
        self.wait_s = wait_s                   # nobody says anything for this long: give up
        self.lead = 0                          # blocks from before he was asked to listen
        self.levels: list[float] = []
        self.floor: float | None = None
        self.start: int | None = None          # block where speech started
        self.last_loud = -1
        self._run = 0

    def threshold(self) -> float:
        return max((self.floor or 0.0) * START_FACTOR, MIN_SPEECH_RMS)

    def _mark(self, i: int, rms: float) -> str:
        loud = rms > self.threshold()
        self._run = self._run + 1 if loud else 0
        if loud:
            self.last_loud = i
        if self.start is None and self._run >= START_BLOCKS:
            self.start = i - START_BLOCKS + 1
            return "started"
        return ""

    def more_said(self, skip: int = 5, blocks: int = 4) -> bool:
        """Is there talking after the lead (what was kept from before)?"""
        return sum(1 for v in self.levels[self.lead + skip:] if v > self.threshold()) >= blocks

    def feed(self, block: np.ndarray) -> str:
        """Returns "", "started" or "done"."""
        rms = float(np.sqrt(np.mean(block.astype(np.float32) ** 2))) if block.size else 0.0
        i = len(self.levels)
        self.levels.append(rms)
        event = ""
        if self.floor is None:
            if i + 1 < int(CALIBRATE_S * RATE / BLOCK):
                return ""
            # The quietest moments of the start, capped, so talking straight away
            # isn't mistaken for background noise. Then look back over those blocks.
            self.floor = min(MAX_FLOOR, max(30.0, float(np.percentile(self.levels, 10))))
            for j, level in enumerate(self.levels):
                event = self._mark(j, level) or event
        else:
            if rms < self.floor:                      # the room got quieter: follow it down
                self.floor = max(30.0, 0.9 * self.floor + 0.1 * rms)
            event = self._mark(i, rms)
        seconds = (i + 1) * BLOCK / RATE
        if self.stop_on_pause:
            if self.start is None and seconds >= self.wait_s:
                return "done"
            if self.start is not None and (i - self.last_loud) * BLOCK / RATE >= END_SILENCE_S:
                return "done"
        if seconds >= MAX_S:
            return "done"
        return event

    def speech(self, audio: np.ndarray) -> np.ndarray | None:
        """The part worth sending: from just before speech to just after it, or None."""
        if self.start is None:
            return None
        loud_blocks = sum(1 for v in self.levels[self.start:] if v > self.threshold())
        if loud_blocks * BLOCK / RATE < MIN_SPEECH_S:
            return None
        a = max(0, self.start * BLOCK - int(PRE_ROLL_S * RATE))
        b = min(len(audio), (self.last_loud + 1) * BLOCK + int(0.3 * RATE))
        return audio[a:b]


class WhisperEars(QObject):
    """Same signals as Listener for push-to-talk and one-shots. Also feeds the mic to the wake word."""
    partial = Signal(str)
    clip = Signal(object)                    # listen_once(raw=True): the recording (int16) or None
    heard = Signal(str)
    listening = Signal(bool)
    error = Signal(str)

    def __init__(self, get_access, *, capture_enabled=lambda: True) -> None:
        super().__init__()
        self._capture_enabled = capture_enabled
        self._get_key = get_access          # () -> (address, key), or None: no Whisper
        self._busy = False
        self._stop = threading.Event()
        self._cancel = threading.Event()
        self._stop_on_pause = False
        self._thread: threading.Thread | None = None
        self._stream = None
        self._stream_lock = threading.Lock()
        self._sink = None                    # gets each 30 ms block while recording
        self._last_used = 0.0
        self._tap = None                     # gets each block while he isn't recording (the wake word)
        self._recent: deque = deque(maxlen=RECENT_BLOCKS)
        self._last_block = 0.0
        self._wait_s, self._lead_blocks, self._raw = INITIAL_SILENCE_S, 0, False
        self.detector: Detector | None = None

    @property
    def busy(self) -> bool:
        return self._busy

    def ready(self) -> bool:
        access = self._get_key()
        return bool(access and access[1])

    # ----- public, from the UI thread -------------------------------------------------
    def begin_hold(self) -> None:
        self._start(stop_on_pause=False)

    def end_hold(self, keep_listening: bool = False) -> None:
        if keep_listening:
            self._stop_on_pause = True               # a tap: carry on until you pause
        else:
            self._stop.set()

    def listen_once(self, wait_s: float = INITIAL_SILENCE_S, lead_blocks: int = 0, raw: bool = False) -> None:
        """wait_s: how long to wait for you to say something. lead_blocks: start with this much of
        what was just said. raw: don't transcribe, hand over the recording (`clip`)."""
        self._start(True, wait_s, lead_blocks, raw)

    def set_tap(self, tap) -> None:
        """Keep the mic open and pass its sound to `tap` (None: stop)."""
        running, self._tap = self._tap is not None, tap
        if tap is None:
            self._recent.clear()
        elif not running:
            threading.Thread(target=self._keep_open, args=(tap,), name="bofrot-mic-open", daemon=True).start()

    def cancel(self) -> None:
        self._cancel.set()
        self._stop.set()

    def prepare(self) -> None:
        """Open the mic now (in the background) because he's about to listen."""
        if self._capture_enabled() and self._stream is None:
            threading.Thread(target=self._safe_open, name="bofrot-mic", daemon=True).start()

    def close(self) -> None:
        self._tap = None
        self.cancel()
        with self._stream_lock:
            self._close_stream()

    # ----- the mic stream ----------------------------------------------------------------
    def _safe_open(self) -> None:
        try:
            self._open_stream()
        except Exception as e:
            vlog(f"whisper: couldn't open the mic early: {type(e).__name__}: {e}")

    def _open_stream(self) -> None:
        with self._stream_lock:
            if not self._capture_enabled():
                raise SttError("cancelled")  # a queued hosted-mic warmup must not reopen it
            self._last_used = self._last_block = time.monotonic()
            if self._stream is not None:
                return
            import sounddevice as sd
            t0 = time.monotonic()
            stream = sd.InputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=BLOCK,
                                    callback=self._on_audio)
            stream.start()
            self._stream = stream
            vlog(f"whisper: mic open in {time.monotonic() - t0:.2f}s")
            threading.Thread(target=self._keep_warm, name="bofrot-mic-warm", daemon=True).start()

    def _on_audio(self, indata, _frames, _time, _status) -> None:
        self._last_block = time.monotonic()
        sink, tap = self._sink, self._tap
        if sink is not None:
            sink(indata[:, 0].copy())
        elif tap is not None:
            block = indata[:, 0].copy()
            self._recent.append(block)
            tap(block)

    def _keep_open(self, tap) -> None:
        """For the wake word: the mic stays open, and comes back if it was unplugged or the PC slept."""
        while self._tap is tap and self._capture_enabled():
            if self._stream is None or time.monotonic() - self._last_block > STALE_S:
                try:
                    with self._stream_lock:
                        self._close_stream()
                    self._open_stream()
                except Exception as e:
                    vlog(f"wake word: no mic ({type(e).__name__}), trying again soon")
                    time.sleep(RETRY_S)
            time.sleep(0.5)

    def _keep_warm(self) -> None:
        while True:
            time.sleep(0.5)
            with self._stream_lock:
                if self._stream is None:
                    return
                if self._tap is None and self._sink is None and time.monotonic() - self._last_used > WARM_S:
                    self._close_stream()
                    return

    def _close_stream(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
            vlog("whisper: mic closed")

    # ----- recording -----------------------------------------------------------------------
    def _start(self, stop_on_pause: bool, wait_s: float = INITIAL_SILENCE_S, lead_blocks: int = 0,
               raw: bool = False) -> None:
        if self._busy or not self._capture_enabled():
            return
        self._wait_s, self._lead_blocks, self._raw = wait_s, lead_blocks, raw
        self.detector = None
        self._busy = True
        self._stop.clear()
        self._cancel.clear()
        self._stop_on_pause = stop_on_pause
        self._thread = threading.Thread(target=self._run, name="bofrot-ears", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            audio, det = self._record()
        except SttError as e:
            self._finish(error=e.kind)
            return
        except Exception as e:                                 # PortAudio and friends
            vlog(f"whisper: mic error: {type(e).__name__}: {e}")
            self._finish(error="no_mic")
            return
        if self._cancel.is_set():
            self._finish(cancelled=True)
            return
        clip = det.speech(audio)
        if self._raw:
            self._busy = False
            self.listening.emit(False)
            self.clip.emit(clip)
            return
        vlog(f"whisper: {len(audio) / RATE:.1f}s recorded, floor {det.floor or 0:.0f}, "
             f"threshold {det.threshold():.0f}, loudest {max(det.levels, default=0):.0f}")
        if clip is None:
            vlog("whisper: no speech in the recording")
            self._finish(text="")
            return
        self.listening.emit(False)                             # mic off; now thinking
        access = self._get_key()
        t0 = time.monotonic()
        try:
            clear = max(det.levels) > CLEAR * det.threshold()
            text = transcribe(to_wav(clip), access[1], clear=clear, url=access[0]) if access else ""
        except SttError as e:
            self._finish(error=e.kind, emitted_off=True)
            return
        vlog(f"whisper: {len(clip) / RATE:.1f}s of speech -> {text!r} in {time.monotonic() - t0:.2f}s")
        self._finish(text=text, emitted_off=True)

    def _record(self):
        chunks: list[np.ndarray] = []
        det = Detector(self._stop_on_pause, self._wait_s)
        done = threading.Event()

        def sink(block: np.ndarray) -> None:
            chunks.append(block)
            det.stop_on_pause = self._stop_on_pause
            event = det.feed(block)
            if event == "started":
                vlog("whisper: speech started")
                if not self._raw:
                    access = self._get_key()
                    if access:
                        net.warm(access[0])              # the connection is ready by the time you finish
            if event == "done":
                done.set()

        lead = list(self._recent)[-self._lead_blocks:] if self._lead_blocks else []
        for block in lead:
            chunks.append(block)
            det.feed(block)
        det.lead = len(lead)
        self._open_stream()
        self.detector = det
        self._sink = sink
        self.listening.emit(True)
        try:
            while not (done.is_set() or self._stop.is_set()):
                time.sleep(0.02)
        finally:
            self._sink = None
            self._recent.clear()
            self._last_used = time.monotonic()
        audio = np.concatenate(chunks) if chunks else np.zeros(0, np.int16)
        return audio, det

    def _finish(self, text: str = "", error: str = "", cancelled: bool = False,
                emitted_off: bool = False) -> None:
        self._busy = False
        if not emitted_off:
            self.listening.emit(False)
        if error:
            self.error.emit(error)
        elif not cancelled:
            self.heard.emit(text)
