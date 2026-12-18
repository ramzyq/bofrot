"""Glue between Bofrot's voice/ears and the rest of the app.

* Speaking: the app calls `speak(text, sid)`; when speech ends, `app.speech_done(sid)`.
* Push-to-talk: hold Ctrl+Space anywhere. RegisterHotKey only reports the key
  going down, so while it's held a short timer watches for the release.
* The chat box's mic button listens once (stops by itself after a pause).
* "Hey Bofrot" (optional): carry on in the same breath, or pause and he says "Yes?" and
  listens. Saying his name while he's talking interrupts him.
* Voice first: what he shows, he says. The words appear when the sound starts, and while
  you're talking he waits his turn (app.say).
* Hearing: with a Groq key he records the mic himself and uses Whisper
  (voice/whisper.py); without one, Windows dictation (voice/listener.py).
  The wake word is heard on this PC (voice/wake.py), or by Windows' offline
  recogniser if that model can't run.
* Voice commands ("mute", "talk faster", "use Zira") arrive as reply actions.
"""
from __future__ import annotations

import ctypes
import os
import re
import sys
import time
from typing import TYPE_CHECKING

import threading

from PySide6.QtCore import QObject, QTimer, Signal

from brain.reply import Card, Reply
from features import sound
from brain import shared
from data.computer import MAC, PTT_HOTKEY
from voice import wake as wake_word
from voice.listener import Listener, after_name, strip_wake
from voice.vlog import vlog
from voice.whisper import RECENT_BLOCKS, WhisperEars
from voice.tts import DEFAULT_RATE, Speaker

if TYPE_CHECKING:
    from app import BofrotApp

TAP_SECONDS = 0.45          # released sooner than this: a tap, listen until a pause
VK_SPACE = 0x20
RATE_STEP, RATE_MIN, RATE_MAX = 25, 110, 285
RATES = {"Slow": 150, "Normal": DEFAULT_RATE, "Fast": 225}
PRIVACY_SETTINGS = "ms-settings:privacy-speech"
FOLLOW_UP_DELAY_MS = 350     # after he finishes answering, start listening for your reply
FOLLOW_UP_WAIT_S = 9.0       # how long he waits for you to answer in a conversation
WAKE_PAUSE_S = 0.8           # you said his name and then nothing for this long: "Yes?"
NAME_RX = re.compile(r"b\w{1,3}f+r", re.I)     # his own lines with his name in them don't wake him
AWAY_S = 30.0                # busy longer than this with what you asked: the conversation is over
LEARN_TIMES, LEARN_TRIES = 3, 6
# Said out loud, these end the conversation without closing Bofrot ("quit" still closes him).
_END = re.compile(r"^(?:(?:ok(?:ay)?|alright|right|well|thanks|thank you)[,!. ]+)*"
                  r"(?:bye|goodbye|good bye|bye bye|see (?:you|ya)(?: later)?|later|that'?s all|that is all"
                  r"|that'?s it|never ?mind|nothing|no thanks|no thank you|i'?m good|i'?m done|we'?re done"
                  r"|stop listening|go to sleep|thanks,? that'?s all|that will be all|that'?ll be all)"
                  r"(?:[,!. ]+(?:thanks|thank you|bofrot|bye|for now|then))*[.!? ]*$",
                  re.I)


def _space_down() -> bool:
    if MAC:
        from mac.hotkeys import SPACE
        from mac.system import key_down
        return key_down(SPACE)
    return sys.platform == "win32" and bool(ctypes.windll.user32.GetAsyncKeyState(VK_SPACE) & 0x8000)


class VoiceController(QObject):
    _wrote = Signal(str)              # what the wake word model made of your "Hey Bofrot"

    def __init__(self, app: "BofrotApp") -> None:
        super().__init__()
        self.app = app
        s = app.settings
        self.speaker = Speaker(s.get("voice_id"), s.get("voice_rate"), bool(s.get("robot_voice")))
        self.speaker.started.connect(self._speech_started)
        self.speaker.finished.connect(self._speech_finished)
        self.speaker.failed.connect(lambda e: print(f"Bofrot: no text-to-speech ({e})"))
        self.speaking_sid: int | None = None
        self._line = ""                   # what he's saying, or said last
        self._line_over = 0.0
        self._friend_lines: dict[int, tuple] = {}      # id: (started, finished), for Pip
        self._friend_sid = -100

        self.listener = Listener(offline_enabled=lambda: self.offline_voice) if MAC else Listener()
        self.listener.listening.connect(self._listening)
        self.listener.partial.connect(self._partial)
        self.listener.heard.connect(self._heard)
        self.listener.woke.connect(self._woke)
        self.listener.error.connect(self._error)
        self.whisper = WhisperEars(lambda: None if self.offline_voice else shared.speech(s),
                                   capture_enabled=lambda: not self.offline_voice)
        self.whisper.listening.connect(self._listening)
        self.whisper.partial.connect(self._partial)
        self.whisper.heard.connect(self._heard)
        self.whisper.error.connect(self._error)
        self.whisper.clip.connect(self._learn_clip)
        self.wake = wake_word.WakeWord(lambda: s.get("wake_learned") or []) if wake_word.available() else None
        if self.wake is not None:
            self.wake.woke.connect(self._woke)
            self.wake.failed.connect(self._wake_failed)
        self._wrote.connect(self._learn_written)
        self._learning = self._learn_tries = 0
        self._wake_sid: int | None = None                # his spoken "Yes?": when it ends, the mic opens
        self._woken = False                              # what he's recording began with his name
        self._called = False                             # he said "Yes?" and is waiting for you
        self._woke_at = 0.0
        self._more_timer = QTimer(self)
        self._more_timer.timeout.connect(self._anything_more)
        self._back_timer = QTimer(self)
        self._back_timer.timeout.connect(self._back_to_you)
        self._back_from = self._back_by = 0.0
        self._wake_timer = QTimer(self)
        self._wake_timer.setSingleShot(True)
        self._wake_timer.timeout.connect(self._listen_after_wake)
        self._privacy_opened = False
        self._from_chat = False
        self._capture_draft_only = False
        self._discard_capture = False
        self.in_conversation = False      # he answered something you said and is waiting for more
        self._reply_sid: int | None = None
        self._follow_up = False           # the current listen is a follow-up (no "Listening..." bubble)

        self._ptt_pressed = 0.0
        self._ptt_poll = QTimer(self)
        self._ptt_poll.timeout.connect(self._poll_ptt)
        self.ptt_ok = app.hotkeys.register(PTT_HOTKEY, self._ptt_down)
        app.chat.mic_clicked.connect(self._mic_clicked)
        app.commands.voice_names = lambda: [v.name for v in self.speaker.voices]
        if s.get("wake_word"):
            self._listen_for_name(True)
        QTimer.singleShot(3000, self.listener.warm_up)

    # ----- ears -------------------------------------------------------------------------------
    @property
    def offline_voice(self) -> bool:
        return MAC and self.app.settings.get("mac_offline_voice") is True

    @property
    def ears(self):
        """The Mac offline choice must never fall back to hosted recognition."""
        if self.offline_voice:
            return self.listener
        if self.whisper.busy:
            return self.whisper
        if self.listener.busy:
            return self.listener
        return self.whisper if self.whisper.ready() else self.listener

    @property
    def busy(self) -> bool:
        return self.whisper.busy or self.listener.busy or self._wake_timer.isActive()

    # ----- speaking -----------------------------------------------------------------------
    @property
    def enabled(self) -> bool:
        return bool(self.app.settings.get("voice_out")) and self.speaker.available

    def speak(self, text: str, sid: int) -> bool:
        """Say `text` aloud if the voice is on. True if he's speaking it."""
        if not self.enabled or self.busy:
            return False
        self.speaking_sid, self._line = sid, text
        self.speaker.say(text, sid)
        # Safety net: if speech never reports back, don't leave him talking forever.
        QTimer.singleShot(max(8000, 160 * len(text)), lambda: self._speech_finished(sid))
        return True

    def friend_says(self, text: str, started, finished) -> bool:
        """Pip talks, in Pip's voice. Calls started(seconds) and finished(). False if it can't be out loud now."""
        if not self.enabled or self.busy or self.app.meeting.active:
            return False
        self._friend_sid -= 1
        sid, self._line = self._friend_sid, text
        self._friend_lines[sid] = (started, finished)
        self.speaker.say(text, sid, friend=True)
        return True

    def stop(self) -> None:
        self.app._held = None                        # not said: not shown either
        self.speaker.stop()

    def _speech_started(self, sid: int, seconds: float) -> None:
        if sid in self._friend_lines:
            self._friend_lines[sid][0](seconds)
        elif sid == self.speaking_sid:
            self.app.voice_started(sid, seconds)

    def _speech_finished(self, sid: int) -> None:
        self._line_over = time.monotonic()
        if sid in self._friend_lines:
            self._friend_lines.pop(sid)[1]()
            return
        if sid == self._wake_sid:
            self._wake_sid = None
            if self._wake_timer.isActive():
                self._wake_timer.start(120)          # tiny gap so the mic doesn't catch his echo
        if sid == self.speaking_sid:
            self.speaking_sid = None
            self.app.speech_done(sid)

    # ----- listening ------------------------------------------------------------------------
    def _begin_capture(self) -> None:
        # Turning review off cannot authorize sending an utterance already in flight.
        self._capture_draft_only = bool(self.app.settings.get("voice_draft_only"))
        self._discard_capture = False

    def _listen_once(self, **options) -> None:
        self._begin_capture()
        self.ears.listen_once(**options)

    def _cancel_capture(self) -> None:
        self._discard_capture = True  # an in-flight decoder can still report a result
        self.ears.cancel()

    def _review_capture(self) -> bool:
        return self._capture_draft_only or bool(self.app.settings.get("voice_draft_only"))

    def _ptt_down(self) -> None:
        if self.busy:
            if not self._ptt_poll.isActive():
                self.ears.end_hold()             # second tap: that's all, go
            return
        self._from_chat = False
        self._follow_up = self._woken = self._called = False
        self.stop()                                  # don't let him hear himself
        if self.ears is self.listener and not self.offline_voice:
            self._listening(True)                    # show it at once; the mic follows
        self._begin_capture()
        self.ears.begin_hold()
        self._ptt_pressed = time.monotonic()
        self._ptt_poll.start(40)

    def _poll_ptt(self) -> None:
        if not _space_down():
            self._ptt_poll.stop()
            tapped = time.monotonic() - self._ptt_pressed < TAP_SECONDS
            self.ears.end_hold(keep_listening=tapped)

    def _mic_clicked(self) -> None:
        if self.busy:
            self._wake_timer.stop()
            self._cancel_capture()
            self.end_conversation()
            return
        self._from_chat = True
        self._follow_up = self._woken = self._called = False
        self.stop()
        self._listen_once()

    def _listen_for_name(self, on: bool) -> None:
        on = on and not self.offline_voice
        if self.wake is None:
            self.listener.set_wake(on)
            return
        self.wake.set_on(on)
        self.whisper.set_tap(self.wake.feed if on else None)

    def _wake_failed(self) -> None:
        self.wake = None
        self.whisper.set_tap(None)
        if self.app.settings.get("wake_word") and not self.offline_voice:
            self.listener.set_wake(True)

    def _woke(self) -> None:
        if self.offline_voice or self.busy or self._learning or not self.app.pet.isVisible():
            return
        meeting = getattr(self.app, "meeting", None)
        if meeting is not None and meeting.active:
            return                                       # on a call: "hey Bofrot" was probably meant for someone else
        talking = self.speaking_sid is not None or bool(self._friend_lines)
        if NAME_RX.search(self._line) and (talking or time.monotonic() - self._line_over < 1.0):
            return                                       # that was him
        self._from_chat = False
        self._follow_up = False
        self._back_timer.stop()
        self.app.walker.stop()
        self.app.life.before_talking()
        self.app.hush()
        self.app.animator.hop(22)
        if self.ears is self.whisper:
            # You may well be carrying on already ("Hey Bofrot, what time is it?"): listen at once, with
            # the last two seconds. If he was talking himself, those are his own words: leave them out.
            self._woken, self._woke_at = True, time.monotonic()
            self._listen_once(lead_blocks=6 if talking else RECENT_BLOCKS)
            self._more_timer.start(80)
        else:
            self._say_yes()

    def _anything_more(self) -> None:
        """You said his name. Did you carry on, or are you waiting for him?"""
        det = self.whisper.detector
        if not self._woken or not self.whisper.busy:
            self._more_timer.stop()
        elif det is not None and det.more_said():
            self._more_timer.stop()                      # carry on, he's listening
        elif time.monotonic() - self._woke_at > WAKE_PAUSE_S:
            self._more_timer.stop()
            self._woken = False
            self._cancel_capture()
            self._yes_when_free()

    def _yes_when_free(self) -> None:
        if self.offline_voice:
            return
        if self.whisper.busy:
            QTimer.singleShot(30, self._yes_when_free)
        else:
            self._say_yes()

    def _say_yes(self) -> None:
        """Say it, then listen (he'd hear himself otherwise)."""
        if self.offline_voice:
            return
        if self.ears is self.whisper:
            self.whisper.prepare()                       # the mic warms up while he talks
        self._called = True
        self.app.say(self.app.commands._reply("wake_yes", None).text, "listening", hold=6.0)
        if self.speaking_sid is not None:
            self._wake_sid = self.speaking_sid
            self._wake_timer.start(5000)                 # a safety net: normally it starts when he's said it
        else:
            if self.app.settings.get("sounds"):
                sound.ding()
            self._listen_once()

    def _listen_after_wake(self) -> None:
        if self.offline_voice or self.whisper.busy or self.listener.busy:
            return
        self._listen_once()

    def _ignore_hosted_signal(self) -> bool:
        return self.offline_voice and self.sender() is self.whisper

    def _listening(self, on: bool) -> None:
        if self._ignore_hosted_signal():
            return
        self.app.chat.set_listening(on)
        if on:
            self.app.animator.express("listening")       # his pose says it; no writing while you talk
        elif self.app.animator.expression.name == "listening":
            self.app.animator.express("thinking", hold=4.0)

    def _partial(self, text: str) -> None:
        if self._ignore_hosted_signal():
            return
        # Interim guesses must never replace a draft the user is still editing.
        if not self._discard_capture and not self._review_capture() and self._from_chat and self.app.chat.isVisible():
            self.app.chat.show_heard(strip_wake(text) or text)

    # ----- learning how you say his name -------------------------------------------------------
    def learn_next(self) -> None:
        if self.offline_voice or not self._learning:
            return
        if self.busy:
            QTimer.singleShot(200, self.learn_next)
            return
        self.whisper.listen_once(wait_s=7.0, raw=True)

    def _learn_clip(self, clip) -> None:
        if self.offline_voice:
            return
        if clip is None:
            self._learn_written("")
            return

        def run() -> None:
            try:
                text = wake_word.WakeWord.write_down(clip)
            except Exception as e:
                vlog(f"wake word: couldn't learn from that: {type(e).__name__}: {e}")
                text = ""
            self._wrote.emit(text)
        threading.Thread(target=run, name="bofrot-learn", daemon=True).start()

    def _learn_written(self, text: str) -> None:
        if not self._learning:
            return
        phrase = wake_word.usable(text)
        self._learn_tries += 1
        if phrase:
            known = self.app.settings.get("wake_learned") or []
            self.app.settings.set("wake_learned", [*(p for p in known if p != phrase), phrase][-wake_word.MAX_LEARNED:])
            self._learning -= 1
        say, line = self.app.say, lambda key: self.app.commands._reply(key, None).text
        if not self._learning:
            if self.wake is not None:
                self.wake.refresh()
            say(line("wake_learn_done"), "excited", hold=3.0)
        elif self._learn_tries >= LEARN_TRIES:
            got = self._learning < LEARN_TIMES
            self._learning = 0
            if got and self.wake is not None:
                self.wake.refresh()
            say(line("wake_learn_done" if got else "wake_learn_failed"), "happy" if got else "confused", hold=3.0)
        else:
            say(line("wake_learn_more" if phrase else "wake_learn_retry"), "listening", hold=8.0,
                then=self.learn_next, then_ms=120)

    def _heard(self, text: str) -> None:
        if self._ignore_hosted_signal() or self._discard_capture:
            return
        woken, self._woken = self._woken, False
        called, self._called = self._called, False
        self._more_timer.stop()
        text = after_name(text) if woken else strip_wake(text.strip()).strip()
        follow_up, self._follow_up = self._follow_up, False
        draft_only = self._review_capture()
        if not draft_only and self.app.chat.isVisible():
            self.app.chat.show_heard("")
        if not text:
            if follow_up or called:
                self.end_conversation()      # you've stopped talking: no fuss
            elif woken:
                self._say_yes()              # only his name
            else:
                self.app.say(self.app.commands._reply("heard_nothing", None).text, "confused", hold=2.5)
            return
        if draft_only:
            self.end_conversation()
            self.app.chat.open_box()
            self.app.chat.append_dictation(text)
            return
        self.app.chat.line.remember(text)
        if _END.match(text):
            self.end_conversation()
            self.app.say(self.app.commands._reply("convo_end", None).text, "happy", hold=3.0)
            return
        self.in_conversation = not self.offline_voice and bool(self.app.settings.get("conversation"))
        self.app.handle_text(text)
        # His answer to what you just said (an AI answer arrives later: see ai_answered).
        self._reply_sid = -1 if self.app.ai_pending else self.app._say_id

    def ai_answered(self, sid: int) -> None:
        if self._reply_sid == -1:
            self._reply_sid = sid

    # ----- conversation mode -------------------------------------------------------------------
    def after_talking(self, sid: int) -> None:
        """He finished saying something. If it was his answer to you, listen for your reply."""
        if not self.in_conversation or sid != self._reply_sid:
            return
        self._reply_sid = None
        QTimer.singleShot(FOLLOW_UP_DELAY_MS, self._listen_for_reply)

    def _listen_for_reply(self) -> None:
        if self.offline_voice or not self.in_conversation or self.busy or not self.app.pet.isVisible():
            return
        if self.app._alerting:
            return                           # a reminder is up: let it have the stage
        self._from_chat = False
        self._follow_up = True
        self._listen_once(wait_s=FOLLOW_UP_WAIT_S)

    def step_away(self) -> None:
        """He's off doing what you asked. He listens to you again as soon as he's done."""
        if not self.in_conversation:
            return
        self.end_conversation()
        now = time.monotonic()
        self._back_from, self._back_by = now + 2.5, now + AWAY_S
        self._back_timer.start(400)

    def _back_to_you(self) -> None:
        if self.offline_voice:
            self._back_timer.stop()
            return
        now, app = time.monotonic(), self.app
        if now > self._back_by or self.busy or self.in_conversation or app.chat.isVisible() or app.life.state != "awake":
            self._back_timer.stop()
        elif now >= self._back_from and self.speaking_sid is None and not app.life.busy():
            self._back_timer.stop()
            self.in_conversation = True
            self._listen_for_reply()

    def end_conversation(self) -> None:
        self._back_timer.stop()
        self.in_conversation = False
        self._reply_sid = None
        if self._follow_up and self.busy:
            self._cancel_capture()
        self._follow_up = False

    def _error(self, kind: str) -> None:
        if self._ignore_hosted_signal():
            return
        self.app.chat.set_listening(False)
        self._more_timer.stop()
        self._woken, self._learning = False, 0
        if kind == "privacy":
            self.app.say(self.app.commands._reply("voice_privacy", None).text, "sad", hold=4.0)
            if not self._privacy_opened and sys.platform == "win32":
                self._privacy_opened = True
                QTimer.singleShot(1200, lambda: os.startfile(PRIVACY_SETTINGS))
        elif kind == "offline_model":
            self.end_conversation()
            self.app.say("Offline voice needs a working Apple Silicon decoder and verified model. "
                         "Check Settings → Voice → Offline speech model. No audio was uploaded.",
                         "confused", hold=5.0, speak=False)
        elif kind == "needs_key":
            self.end_conversation()
            self.app.say(self.app.commands._reply("voice_needs_key", None).text, "confused", hold=4.0)
        elif kind == "no_mic":
            self.app.say(self.app.commands._reply("voice_no_mic", None).text, "confused", hold=4.0)
        elif kind in ("auth", "offline", "rate", "server", "used_up"):         # Whisper couldn't help
            self.end_conversation()
            self.app.say(self.app.commands._reply(f"ai_{kind}", None).text, "confused", hold=4.0)
        else:
            print(f"Bofrot: speech recognition error: {kind}")
            self.app.say(self.app.commands._reply("voice_broken", None).text, "dizzy", hold=3.0)

    # ----- commands -------------------------------------------------------------------------------
    def do(self, reply: Reply) -> None:
        """Carry out a voice:/wake: action and fill in the reply's text (and card)."""
        s, action = self.app.settings, reply.action
        key, fields = reply.line or "voice_stop", {}
        current = s.get("voice_id")
        voices = self.speaker.voices
        if action == "voice:on":
            s.set("voice_out", True)
            if not self.speaker.available:
                key = "voice_unavailable"
        elif action == "voice:off":
            s.set("voice_out", False)
            self.stop()
        elif action == "voice:stop":
            self.stop()
        elif action in ("voice:faster", "voice:slower"):
            rate = s.get("voice_rate") or DEFAULT_RATE
            new = max(RATE_MIN, min(RATE_MAX, rate + (RATE_STEP if action.endswith("faster") else -RATE_STEP)))
            if new == rate:
                key = "voice_limit"
            self.set_rate(new)
        elif action in ("voice:next",) or action.startswith("voice:use:"):
            if len(voices) < 2 and action == "voice:next":
                key = "voice_only_one"
            else:
                if action == "voice:next":
                    ids = [v.id for v in voices]
                    i = ids.index(current) if current in ids else 0
                    choice = voices[(i + 1) % len(voices)]
                else:
                    want = action.split(":", 2)[2]
                    choice = next((v for v in voices if v.name.lower().split()[0] == want), voices[0])
                self.set_voice(choice.id)
                fields["name"] = choice.name.split(" (")[0]
        elif action == "voice:list":
            if not voices:
                key = "voice_unavailable"
            else:
                active = current or voices[0].id
                reply.card = Card("Voices", [(f"{v.name}{'  (current)' if v.id == active else ''}", False)
                                             for v in voices], 'Say "use <name>" to switch')
                other = next((v for v in voices if v.id != active), voices[0])
                fields["name"] = other.name.split(" (")[0]
        elif action in ("robot:on", "robot:off"):
            self.set_robot(action == "robot:on")
        elif action == "wake:learn":
            self.end_conversation()
            if self.wake is None or self.offline_voice:
                key, reply.action = "wake_learn_no", None
            else:
                self._learning, self._learn_tries = LEARN_TIMES, 0
                if not s.get("wake_word"):
                    self.set_wake(True)
        elif action in ("wake:on", "wake:off"):
            self.set_wake(action == "wake:on")
        elif action in ("convo:on", "convo:off"):
            s.set("conversation", action == "convo:on")
            if action == "convo:off":
                self.end_conversation()
        reply.text = self.app.commands._reply(key, None, **fields).text

    def set_voice(self, voice_id: str) -> None:
        self.app.settings.set("voice_id", voice_id)
        self.speaker.set_voice(voice_id)

    def set_robot(self, on: bool) -> None:
        self.app.settings.set("robot_voice", bool(on))
        self.speaker.set_robot(bool(on))

    def set_rate(self, rate: int) -> None:
        self.app.settings.set("voice_rate", int(rate))
        self.speaker.set_rate(int(rate))

    def set_offline_voice(self, on: bool) -> bool:
        if not MAC or self.busy:
            return False                    # don't change providers mid-recording or mid-decode
        self.end_conversation()
        self._learning = 0
        self.app.settings.set("mac_offline_voice", bool(on))
        self._listen_for_name(bool(self.app.settings.get("wake_word")))
        if on:
            self.whisper.close()            # stop the hosted backend's idle mic stream
        return True

    def set_wake(self, on: bool) -> None:
        self.app.settings.set("wake_word", bool(on))
        self._listen_for_name(bool(on))

    def shutdown(self) -> None:
        self._ptt_poll.stop()
        self.whisper.close()
        self.speaker.shutdown()
        self.listener.shutdown()
