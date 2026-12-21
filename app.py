"""BofrotApp wires the window, tray, menu and settings together."""
from __future__ import annotations

import os
import random
import re
import threading
import sys
import time
import webbrowser
from datetime import datetime
from typing import Callable

from PySide6.QtCore import QPoint, QRect, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

from brain.ai import AIBrain, asked_for
from brain.pc_cmds import empty_promise
from brain.ai_worker import AIWorker
from brain.commands import CommandHandler, Reply
from brain import shared
from brain.lines import pick
from character import rig as R
from character import improv
from character.animator import Animator
from data.memory import Memory
from data.settings import Settings
from features import pomodoro as P
from features import sound
from features.daytime import DayTime
from features.hunger import Hunger
from features.diary import Diary
from features import weather
from features.age import Age, describe as describe_age
from features import tidy
from features.streaks import TRICK_NAMES, Streaks
from features import windows as winwatch
from features.idle import user_idle_seconds
from character.life import Life
from character.chaos import Chaos
from character.perch import Percher
from character.peek import Peeker
from character.climb import Climber
from character.throw import Thrower
from character.walker import Walker
from features.stats import BatteryWatch, CpuWatch, PlugWatch, Sampler
from features import pcwatch
from features.stores import Features
from ui.bubble import SpeechBubble
from ui.card import ListCard
from ui.chat_input import ChatInput
from ui.timer_badge import TimerBadge
from ui.hotkeys import Hotkeys
from ui.menu import BofrotMenu
from ui.pet_window import PetWindow
from ui.tray import Tray, make_icon
from voice.controller import VoiceController

CHAT_HOTKEY = "ctrl+shift+b"
ALERT_GROW = 1.25          # how much bigger he gets when a reminder goes off
ALERT_HOP_MS = 1700        # he bounces this often until you click the reminder
ALERT_HOPS = 18            # ...for about half a minute, then waits quietly
NUDGE_CHECK_MS = 30_000    # how often to see whether a water/stretch nudge is due
STATS_MS = 5000            # system stats sample period
HOT_LINE_GAP = 30 * 60     # s between "your CPU is hot" lines
VOICE_LATE_MS = 5000       # no sound by now: show the words anyway
MAX_AI_STEPS = 3           # rounds of commands the AI may run for one message
AWAY_SECONDS = 300         # no mouse or keyboard for this long: you're away, nudges wait


NOTHING_DONE = ("(Only you can see this: nothing has happened, because there was no [do: ...] tag in that. If they asked for "
                "something one of your commands can do, answer again with the tag. If no command can do it, say plainly "
                "that you can't. If they weren't asking you to do anything, just give your answer again.)")


class BofrotApp:
    def __init__(self, qapp: QApplication) -> None:
        self.qapp = qapp
        self.settings = Settings()
        self.memory = Memory()
        self.features = Features.load(self.settings.get("nudges"),
                                      lambda cfg: self.settings.set("nudges", cfg))
        self.commands = CommandHandler(self.memory, lambda: self.settings.get("mode"),
                                       features=self.features)
        self.mind = self.commands.mind                     # his personality and what he knows about you
        # The AI brain: unrecognised messages go here when there's a key.
        self.ai = AIWorker(AIBrain(shared.provider(self.settings)), lambda: shared.key(self.settings))
        self.ai.answered.connect(self._ai_answered)
        self.ai.failed.connect(self._ai_failed)
        self.commands.ai_ready = lambda: self.ai.ready
        self._ai_rid: int | None = None
        self._ai_fallback = None           # chit-chat: his own line if the AI fails
        self._ai_question = self._ai_asked = ""
        self._ai_steps: list[tuple[str, str]] = []         # commands he ran for this answer, and their results
        self._ai_held: list[Reply] = []                    # what those commands still have to show or do
        self._ai_dialog = None
        self._settings_win = None

        if sys.platform == "darwin":
            QFont.insertSubstitution("Segoe UI", "Helvetica Neue")      # (Windows' font isn't on a Mac)
        icon = make_icon()
        qapp.setWindowIcon(icon)

        self.pet = PetWindow(self.settings.size_px)
        self.animator = Animator(self.pet.anchor, lambda: self.pet.scale)
        reduce_motion = bool(self.settings.get("reduce_motion"))
        self.animator.set_reduce_motion(reduce_motion)
        self.pet.pose = self.animator.pose
        self.pet.effects = self.animator.effects
        self.pet.clock = self.animator.now
        self.animator.frame.connect(lambda: self.pet.show_frame(self.animator.cache_key))

        self.pet.pressed.connect(lambda: self.catch.pressed() or self.animator.squish(0.7))
        self.pet.clicked.connect(self._clicked)
        self.pet.double_clicked.connect(self.open_chat)
        self.pet.geometry_moved.connect(self._follow)
        self.pet.drag_started.connect(self._drag_started)
        self.pet.moved.connect(self._dropped)
        self.pet.context_menu_requested.connect(self._show_menu)

        # Talking: the bubble types, he animates "talking", then shows the
        # reply's expression. A newer line always replaces an older one.
        self.bubble = SpeechBubble()
        self.bubble.reduce_motion = reduce_motion
        self.bubble.typing_finished.connect(self._typed)
        self.bubble.dismissed.connect(self._end_alert)
        self.bubble.dismissed.connect(self._bubble_dismissed)
        self.card = ListCard()
        self.chat = ChatInput()
        self.chat.submitted.connect(self._typed_text)
        self._say_id = 0
        self._bubble_sid: int | None = None   # only this displayed line can finish
        self._after_talk: tuple | None = None
        self._held: tuple | None = None          # (id, text, sticky): shown as soon as his voice starts
        self._waiting: list[tuple] = []          # lines that wait until you've finished talking
        self._turn_timer = QTimer()
        self._turn_timer.timeout.connect(self._my_turn)

        # Reminders: one timer, aimed at the next one due (checked at least
        # once a minute so a sleeping PC or clock change can't make it miss).
        self._reminder_timer = QTimer(self.pet)
        self._reminder_timer.setSingleShot(True)
        self._reminder_timer.timeout.connect(self._check_reminders)
        self._alert_timer = QTimer(self.pet)
        self._alert_timer.timeout.connect(self._alert_hop)
        self._alert_hops = 0
        self._alerting = False

        # Pomodoro: a badge with the time left, ticking once a second while it runs.
        self.badge = TimerBadge()
        self.badge.clicked.connect(self._badge_clicked)
        self._pomo_timer = QTimer(self.pet)
        self._pomo_timer.timeout.connect(self._pomo_tick)

        # Water and stretch nudges.
        self._nudge_timer = QTimer(self.pet)
        self._nudge_timer.timeout.connect(self._check_nudges)
        self._nudge_timer.start(NUDGE_CHECK_MS)
        self.daytime = DayTime(self.settings.get("daytime"), lambda st: self.settings.set("daytime", st))
        self.hunger = Hunger(self.settings.get("hunger"), lambda st: self.settings.set("hunger", st))
        self.commands.hunger_level = lambda: (self.hunger.level, self.hunger.percent)
        if not self.settings.get("hunger"):
            self.hunger._store()                         # start the clock on his tummy
        self._snack = None                               # v2: the bofrot you're feeding him
        # v2: he gets older (dated from his first day; older installs from their data folder)
        self.age = Age(self._born_on(), self.settings.get("age_celebrated"))
        self.commands.age_days = lambda: self.age.days(datetime.now().date())
        # v2: weather mood (only once you've told him your city)
        self.weather = weather.WeatherMood()
        self._weather_worker = weather.WeatherWorker()
        self._weather_worker.located.connect(self._city_found)
        self._weather_worker.updated.connect(self._weather_update)
        self._pending_city = ""
        self.commands.locate_city = self._locate_city
        self.commands.weather_now = self._weather_now
        self._weather_timer = QTimer(self.pet)
        self._weather_timer.timeout.connect(self._fetch_weather)
        self._weather_timer.start(30 * 60 * 1000)
        QTimer.singleShot(20_000, self._fetch_weather)
        # v2: streaks and levels
        self.streaks = Streaks(self.settings.get("streaks"), lambda st: self.settings.set("streaks", st))
        # v2: the nightly diary (counts kept locally; program names only, never titles).
        from data.storage import app_dir, load_json, save_json
        self.diary = Diary(load_json("diary.json", {}), lambda d: save_json("diary.json", d),
                           txt_path=app_dir() / "Bofrot diary.txt")
        late = self.diary.roll_over(self.settings.get("mode"), self.memory.name or "friend")
        if late and self.settings.get("diary"):
            QTimer.singleShot(9000, lambda: not self.life.busy() and self.say(
                pick("diary_late", self.settings.get("mode"), name=self.memory.name or "friend"), "content", hold=4.0))
        self._diary_flush = QTimer(self.pet)
        self._diary_flush.timeout.connect(self._diary_minute)
        self._diary_flush.start(60_000)
        # v2: window awareness (reads only the front window's program and title, locally).
        self.window_watch = winwatch.WindowWatch()
        self._stepped_aside = False                      # hidden while something is fullscreen
        self._window_timer = QTimer(self.pet)
        self._window_timer.timeout.connect(self._check_window)
        self._window_timer.start(3000)

        self.hotkeys = Hotkeys()
        self.hotkeys.register(CHAT_HOTKEY, self.toggle_chat)
        self.voice = VoiceController(self)      # speaking, push-to-talk, wake word

        # System stats: CPU, RAM and battery, sampled every few seconds.
        self.sampler = Sampler()
        self.battery_watch = BatteryWatch()
        self.plug_watch = PlugWatch()                     # v2: unplugged mode
        self.sleep_watch = pcwatch.SleepWatch()           # v2: the laptop woke from sleep
        self.net_watch = pcwatch.NetWatch()               # v2: Wi-Fi drops
        self.disk_watch = pcwatch.DiskWatch()             # v2: low disk space
        self.usb_watch = pcwatch.UsbWatch()               # v2: a USB drive goes in
        self.volume_watch = pcwatch.VolumeWatch()         # v2: the volume is very loud
        self.download_watch = pcwatch.DownloadWatch()     # v2: big downloads
        self.away_watch = pcwatch.AwayWatch()             # v2: a sticky note when you come back
        self.recycle_watch = pcwatch.RecycleWatch()       # v2: waves goodbye to emptied files
        self._note = None
        self.tidy_folder = tidy.desktop_folder()          # v2: the desktop cleaner works here
        self._tidy_dialog = None
        self._downloads_dir = pcwatch.downloads_folder()
        self._disk_checked = time.monotonic() - 270       # first look about 30 s after starting
        self.cpu_watch = CpuWatch(STATS_MS / 1000)
        self._hot_said_at = -1e9
        self.commands.system = lambda: self.sampler.latest
        self._stats_timer = QTimer(self.pet)
        self._stats_timer.timeout.connect(self._check_stats)
        self._stats_timer.start(STATS_MS)
        QTimer.singleShot(1000, self.sampler.sample)       # a first reading for "how's my PC"

        # Mood, idle antics, sleeping, sulking, dizzy.
        self.life = Life(self)
        self.pet.hovered.connect(self.life.hovered)
        self.walker = Walker(self)                       # stage 13: walks and plays along the floor
        self.chaos = Chaos(self)                         # v2: chaos mode and hide and seek
        self.percher = Percher(self)                     # v2: sits on the title bar of your window
        self.peeker = Peeker(self)                       # v2: hides behind a window and peeks out
        self.climber = Climber(self)                     # v2: climbs the screen edges, hangs from the top
        self.thrower = Thrower(self)                     # v2: fling him and he flies
        from features.music import DanceTimer, Media
        self.media = Media()                             # v2: music control, dancing to music
        if sys.platform == "darwin":
            from mac import access, music
            music.allowed = lambda: bool(self.settings.get("mac_music_ok"))
            music.on_allowed = lambda: self.settings.set("mac_music_ok", True)
            access.KEYS, access.TITLES = bool(self.settings.get("mac_keys")), bool(self.settings.get("mac_titles"))
        self.media.answered.connect(self._media_answer)
        self._dance = DanceTimer()
        from features.meeting import MeetingWatch
        self.meeting = MeetingWatch()                    # v2: quiet while you're on a call
        from features.gitnag import CHECK_S, GitNag
        self.gitnag = GitNag()                           # v2: "you haven't committed in 2 hours"
        self.gitnag.nag.connect(self._git_nag)
        self._gitnag_timer = QTimer(self.pet)
        self._gitnag_timer.timeout.connect(lambda: self.settings.get("git_nag") and self.gitnag.check())
        self._gitnag_timer.start(CHECK_S * 1000)
        from character.spirit import Spirit
        self.spirit = Spirit(self)                       # thoughts, pranks and lines of his own
        from character.thief import Thief
        self.thief = Thief(self)                         # v2: steals your desktop icons (and gives them back)
        QTimer.singleShot(5000, self.thief.put_back)     # anything left out of place last time
        from features.textbuddy import TextBuddy
        self.text = TextBuddy(self)                      # v2: reads, translates, explains what you highlight
        from features.focusguard import FocusGuard
        self.guard = FocusGuard()                        # v2: nags when you drift off while focusing
        from features.friend import Friend
        self.friend = Friend(self)                       # v2: Pip drops by now and then
        from features.games.catch import CatchGame
        self.catch = CatchGame(self)                     # v2 mini game: catch Bofrot
        self.pet.thrown.connect(self.thrower.throw)

        self.menu = BofrotMenu(self)
        self.tray = Tray(icon, self.menu, self.toggle_visible)

        self.pet.move_anchor_to(self._start_anchor())
        self._follow()
        self.pet.show()
        self.tray.show()
        if not reduce_motion:
            self.animator.start()
            QTimer.singleShot(350, lambda: self.animator.hop(30))  # hello hop
        else:
            self.pet.pose = R.Pose()
            self.pet.effects = None
            self.pet.show_frame(("still",))
        QTimer.singleShot(1500, lambda: self._check_reminders(missed=True))
        self._refresh_pomodoro()           # carry on a session from before a restart
        qapp.aboutToQuit.connect(self._on_quit)
        if not self.settings.get("welcomed"):
            # (written down now, so "wake word off" survives if he's closed before the window is)
            self.settings.save()
            QTimer.singleShot(1200, self.open_welcome)

    def _start_anchor(self) -> QPoint:
        saved = self.settings.get("position")
        if isinstance(saved, list) and len(saved) == 2:
            return self.pet.clamp_anchor(QPoint(int(saved[0]), int(saved[1])))
        return self.pet.default_anchor()

    def _drag_started(self) -> None:
        self.walker.stop(face_front=False)
        self.percher.cancel()                            # picked up off his perch
        self.peeker.cancel()
        self.climber.cancel()
        self.thrower.cancel()                            # caught him mid-air
        self.thief.cancel()
        self.catch.stop()
        self.friend.cancel()
        self.animator.set_dragging(True)
        self.life.drag_started()

    def _dropped(self, anchor: QPoint) -> None:
        self.animator.set_dragging(False)
        self.settings.set("position", [anchor.x(), anchor.y()])
        self.life.dropped()

    def _show_menu(self, pos: QPoint) -> None:
        self.menu.popup(pos)

    # ----- actions (menu, tray, and later commands) ------------------------
    def toggle_visible(self) -> None:
        self._stepped_aside = False
        if self.pet.isVisible():
            self.chaos.cancel()
            self.thief.cancel()
            self.peeker.cancel()
            self._off_wall()
            self._off_perch()
            self._end_alert()
            self.bubble.hide_now()
            self.card.hide()
            self.badge.hide()
            self.chat.close_box()
            self.pet.hide()
            self.animator.stop()          # no frames while hidden
        else:
            self.pet.show()
            self.pet.raise_()
            self.animator.start()
            self._refresh_pomodoro()

    def apply_reduce_motion(self, on: bool) -> None:
        on = bool(on)
        self.settings.set("reduce_motion", on)
        self.bubble.reduce_motion = on
        self.animator.set_reduce_motion(on)
        if self.friend.v is not None:
            self.friend.v.apply_reduce_motion(on)
        if on:
            self.pet.pose = R.Pose()
            self.pet.effects = None
            self.pet.show_frame(("still",))
        else:
            self.pet.pose = self.animator.pose
            self.pet.effects = self.animator.effects
            self.pet.show_frame(self.animator.cache_key)
            if self.pet.isVisible():
                self.animator.start()

    def hop(self) -> None:
        self.animator.hop()

    def try_expression(self, name: str) -> None:
        """Show an expression for a few seconds (menu preview until commands exist)."""
        hold = None if name in ("neutral",) else 6.0
        self.animator.express(name, hold=hold)
        if name == "celebrating":
            self.animator.hop()

    def set_mode(self, mode: str) -> None:
        self.settings.set("mode", mode)

    def quit(self) -> None:
        self.qapp.quit()

    # ----- talking ---------------------------------------------------------
    def say(self, text: str, expression: str | None = None, hold: float = 4.0,
            lead: str | None = None, sticky: bool = False,
            then: Callable[[], None] | None = None, then_ms: int = 0, alert: bool = False,
            speak: bool = True, lead_ms: int = 550) -> None:
        """Bofrot says `text` in his bubble, animating "talking" while it types.

        lead: expression flashed first (e.g. surprised when poked).
        expression/hold: shown for `hold` s once the line is typed out.
        then: called `then_ms` after the line is typed out.
        """
        if not text:
            return
        if getattr(self, "meeting", None) is not None and self.meeting.active:
            speak = False                                # on a call: the bubble only, never out loud
        if speak and self.voice.enabled and self.voice.busy:
            self._wait_turn(text, expression, hold, sticky, then, then_ms, alert)
            return
        if not self.pet.isVisible():
            self.toggle_visible()
        self.life.before_talking()
        if self._alerting and not alert:
            self._end_alert()              # talking to him counts as seeing the reminder
        self._say_id += 1
        sid = self._say_id
        self._after_talk = (expression, hold, then, then_ms)
        if lead:
            self.animator.express(lead, hold=3.0)
            QTimer.singleShot(lead_ms, lambda: self._start_talking(sid, text, sticky, speak))
        else:
            self._start_talking(sid, text, sticky, speak)

    def _start_talking(self, sid: int, text: str, sticky: bool, speak: bool = True) -> None:
        if sid != self._say_id or self._after_talk is None:
            return                         # a newer line took over, or this one finished
        self._held = None
        if speak and self.voice.enabled and self.voice.busy:         # you started talking just now
            expression, hold, then, then_ms = self._after_talk
            self._wait_turn(text, expression, hold, sticky, then, then_ms, self._alerting)
            return
        if speak and self.voice.speak(text, sid):
            self.bubble.hide_now()         # the words come with his voice (see voice_started)
            self._held = (sid, text, sticky)
            QTimer.singleShot(VOICE_LATE_MS, lambda: self.voice_started(sid, 0.0))
            return
        if self.voice.speaking_sid is not None:
            self.voice.stop()              # a silent line still cuts off the old one
        self._show_line(text, sticky)

    def _show_line(self, text: str, sticky: bool, seconds: float = 0.0) -> None:
        self._follow()
        self._bubble_sid = self._say_id
        self.bubble.pin(False)             # a replacement never inherits the old voice pin
        self.bubble.say(text, sticky, seconds)
        self.animator.express("talking")
        if random.random() < 0.35 and not (self.quiet or self._alerting or self.animator.player.busy):
            self.gesture()                 # people move when they talk

    def voice_started(self, sid: int, seconds: float) -> None:
        """His voice begins now (it lasts `seconds`): show the words along with it."""
        if self._held is None or self._held[0] != sid:
            return
        (_, text, sticky), self._held = self._held, None
        if sid != self._say_id or not self.pet.isVisible():
            return
        self._show_line(text, sticky, seconds)
        if self.voice.speaking_sid == sid:
            self.bubble.pin(True)          # stay up while he's still speaking

    def _wait_turn(self, *line) -> None:
        """You're talking: he waits until you're done instead of writing it down silently."""
        self._waiting = [w for w in self._waiting if w[-1]][-3:] + [line]
        self._turn_timer.start(250)

    def _my_turn(self) -> None:
        if not self._waiting:
            self._turn_timer.stop()
            return
        if self.voice.busy or self.ai_pending or self.voice.speaking_sid is not None or self.bubble.typing:
            return
        text, expression, hold, sticky, then, then_ms, alert = self._waiting.pop(0)
        if alert or not self.voice.in_conversation:        # small talk is forgotten once you two are chatting
            self.say(text, expression, hold, sticky=sticky, then=then, then_ms=then_ms, alert=alert)

    def _typed(self) -> None:
        """The bubble finished typing; he stops talking once his voice has too."""
        if self._bubble_sid == self._say_id and self.voice.speaking_sid != self._say_id:
            self._done_talking()

    def speech_done(self, sid: int) -> None:
        if sid != self._say_id:
            return
        waiting_for_voice = self._held is not None and self._held[0] == sid
        if waiting_for_voice:                               # no sound came out: show the words if visible
            self.voice_started(sid, 0.0)
        self.bubble.pin(False)
        if self._bubble_sid == sid and (waiting_for_voice or self.bubble.typing):
            return                                          # the bubble will signal completion
        self._done_talking()                                # even if the hidden pet never showed the line

    def _bubble_dismissed(self) -> None:
        if self.voice.speaking_sid is not None:
            self.voice.stop()              # clicked away: stop reading it out

    def _done_talking(self) -> None:
        if self._after_talk is None:
            return                          # speech and typing can both finish
        self._bubble_sid = None
        (expression, hold, then, then_ms), self._after_talk = self._after_talk, None
        self.voice.after_talking(self._say_id)   # conversation mode: listen for a reply
        if expression:
            self.animator.express(expression, hold=hold)
        elif self.animator.expression.name == "talking":
            self.animator.express(self.animator.base_expression)
        if then:
            QTimer.singleShot(then_ms, then)

    def handle_text(self, text: str) -> None:
        """Typed and spoken input both go through the command handler."""
        self.walker.stop()                    # you're talking to him: he stops to listen
        self.life.attention()
        self.life.mood_event("chat")
        reply = self.commands.handle(text)
        if reply.mood:
            self.life.mood_event(reply.mood)
        if reply.ai_query:
            self._ai_fallback = reply.fallback
            self._ask_ai(reply.ai_query, text)
            return
        if self._ai_rid is not None:          # a command came in while he was thinking
            self.ai.cancel()
            self._ai_rid = None
        self.act(reply)
        if reply.text and reply.action != "quit":
            self.ai.brain.remember(text, reply.text)   # context for later questions

    @property
    def ai_pending(self) -> bool:
        return self._ai_rid is not None

    def hush(self) -> None:
        """Whatever he was saying or showing is over."""
        self.card.hide()
        self.voice.stop()
        self._say_id += 1
        self._held = None
        self._bubble_sid = None
        self._after_talk = None
        if self.bubble.isVisible():
            self.bubble.dismiss()

    # ----- AI brain -------------------------------------------------------------
    def _ask_ai(self, question: str, said: str) -> None:
        """Think (dots on his visor) while the AI answers on a background thread."""
        self.hush()
        self.animator.express("thinking")
        self._ai_question, self._ai_asked = said, question
        self._ai_steps, self._ai_held = [], []
        self._send_question()

    def _send_question(self) -> None:
        self.ai.brain.context = self.mind.context()
        if self.voice.in_conversation:
            self.ai.brain.context += ("\nYou're talking out loud right now, like two friends in a room. What they say "
                                      "comes from speech recognition, so guess what they meant if a word looks off.")
        self._ai_rid = self.ai.ask(self._ai_asked, self.settings.get("mode"), self.memory.name,
                                   list(self._ai_steps))

    def _ai_answered(self, rid: int, answer) -> None:
        if rid != self._ai_rid:
            return
        self._ai_rid = None
        self._take_in(answer)
        if (not answer.do and not self._ai_steps and not (answer.learn or answer.forget or answer.persona)
                and empty_promise(self._ai_question, answer.text)):
            self._ai_steps.append((answer.text or "...", NOTHING_DONE))
            self._send_question()
            return
        if answer.do and len(self._ai_steps) < MAX_AI_STEPS:
            results, tell = self._run_for_ai(answer.do)
            if tell:                                       # he needs to see what came back before he answers
                said = " ".join([answer.text, *(f"[do: {d}]" for d in answer.do)]).strip()
                self._ai_steps.append((said, results))
                self._send_question()
                return
        self._finish_answer(answer.text, answer.mood, answer.act)

    def _take_in(self, answer) -> None:
        """What he learned from you, and who you'd like him to be."""
        for fact in answer.learn:
            self.mind.learn(fact)
        for about in answer.forget:
            self.mind.forget(about)
        if answer.persona is not None:
            self.mind.become(answer.persona)
            self.spirit.persona_changed()

    def _run_for_ai(self, wanted: list[str]) -> tuple[str, bool]:
        """Run the commands he picked. Returns (results for him, whether he needs to see them)."""
        said = self._ai_question
        if len(said.split()) <= 4 and self.ai.brain.history():               # "yes", "cancel that": about what came before
            said = " ".join([*self.ai.brain.history()[-1], said])
        results, tell = [], False
        for command in wanted:
            if not asked_for(command, said):
                results.append(f"{command}: NOT done. The user hasn't asked for that; check with them first.")
                tell = True
                continue
            reply = self.commands.run(command)
            worked = self._do_pc(reply) if reply is not None else None
            if reply is None:
                results.append(f"{command}: that isn't one of your commands, so nothing happened.")
                tell = True
                continue
            if reply.mood:
                self.life.mood_event(reply.mood)
            if reply.reminders_changed:                    # straight away, whatever he says next
                self._schedule_reminders()
            if reply.pomodoro_changed:
                self._refresh_pomodoro()
            self._ai_held.append(reply)
            if worked:
                results.append(f"{command}: done.")
                continue
            if reply.url or reply.launch or (reply.action and reply.action != "stats"):
                results.append(f"{command}: OK, happening now.")
                continue
            rows = [f"{'(done) ' if done else ''}{text}" for text, done in reply.card.items] if reply.card else []
            results.append(" | ".join([f"{command}: {reply.text}", *rows]))
            tell = True
        return ("(Results, only you can see them:\n" + "\n".join(results)
                + "\nNow answer the user in your own words. Keep any times, names and numbers exactly right. If there "
                  "is a list, it's shown next to you, so don't read it all out.)"), tell

    def _finish_answer(self, text: str, mood: str | None, moves: str) -> None:
        held, self._ai_held = self._ai_held, []
        if held and not text:
            text = " ".join(r.text for r in held if r.text)
        self.ai.brain.remember(self._ai_question, text or "(you answered with a gesture)")
        if not held:
            self.express_answer(text, mood, moves)
            if not text:
                self.voice.step_away()                     # he answered with a move: over to you after it
            self.voice.ai_answered(self._say_id)
            return
        main = (next((r for r in held if r.url or r.launch), None) or next((r for r in held if r.action), None)
                or next((r for r in held if r.card), held[0]))
        main.text = text or main.text
        main.card = main.card or next((r.card for r in held if r.card), None)
        main.expression = mood if mood and mood != "neutral" else main.expression
        main.reminders_changed = main.pomodoro_changed = False          # already done
        self.act(main)
        if not main.action and main.card is None:
            self.gesture(moves)
        self.voice.ai_answered(self._say_id)
        later = [r for r in held if r is not main and (r.url or r.launch or r.action)]
        for i, r in enumerate(later):
            if r.action and r.action.startswith("music:"):
                self.media.send(r.action[6:])
            else:
                QTimer.singleShot(5000 * (i + 1), lambda r=r: self.act(r))

    def express_answer(self, text: str, mood: str | None, moves: str = "") -> None:
        """Say something of his own, with the moves and the face that go with it."""
        expression = mood if mood and mood != "neutral" else None
        if not text:
            self.animator.express(expression or self.animator.base_expression, hold=3.0 if expression else None)
            improv.perform(self.animator, improv.parse(moves))
            return
        self.say(text, expression, hold=4.0)
        if moves:
            self.gesture(moves)
        elif mood == "celebrating":
            self.animator.hop(30)

    def gesture(self, moves: str = "") -> None:
        """Move while he talks: the moves given, or a little something he makes up."""
        if self.percher.active or self.climber.active or self.walker.walking or self.animator._dragging:
            return
        steps = improv.parse(moves) if moves else improv.improvise(self.mind.traits, self.life.mood.level)[:2]
        improv.perform(self.animator, steps, faces=False)  # his mouth is busy

    def _ai_failed(self, rid: int, kind: str) -> None:
        if rid != self._ai_rid:
            return
        self._ai_rid = None
        fallback, self._ai_fallback = self._ai_fallback, None
        if self._ai_held:                                  # it's done, he just can't put it in his own words
            self._finish_answer("", None, "")
            return
        if fallback is not None and kind in ("offline", "rate", "server", "used_up"):
            self.act(fallback)                              # his own line will do
            if fallback.text:
                self.ai.brain.remember(self._ai_question, fallback.text)
            self.voice.ai_answered(self._say_id)
            return
        key = {"offline": "ai_offline", "auth": "ai_auth", "rate": "ai_rate", "no_key": "ai_no_key",
               "used_up": "ai_used_up"}.get(
            kind, "ai_server")
        print(f"Bofrot: AI request failed ({kind})")          # never the key or the question
        self.say(self.commands._reply(key, None).text, "dizzy" if kind == "offline" else "confused", hold=3.0)
        self.voice.ai_answered(self._say_id)

    def open_settings(self) -> None:
        from ui.settings_window import SettingsWindow
        if self._settings_win is None or not self._settings_win.isVisible():
            self._settings_win = SettingsWindow(self)
        self._settings_win.show()
        self._settings_win.raise_()
        self._settings_win.activateWindow()

    def set_size(self, size: str) -> None:
        if size == self.settings.get("size"):
            return
        self.settings.set("size", size)
        self.pet.set_size(self.settings.size_px)
        self.settings.set("position", [self.pet.anchor().x(), self.pet.anchor().y()])
        self._follow()
        self.animator.squish(1.0)

    def open_welcome(self) -> None:
        from ui.welcome import Welcome
        self._welcome = Welcome(self)
        self._welcome.show()

    def open_ai_settings(self) -> None:
        from ui.ai_dialog import AIDialog
        if self._ai_dialog is None or not self._ai_dialog.isVisible():
            self._ai_dialog = AIDialog(self)
        self._ai_dialog.show()
        self._ai_dialog.raise_()
        self._ai_dialog.activateWindow()

    def use_brain(self) -> None:
        """The shared brain or your own key changed: talk to the right one from now on."""
        self.ai.brain.provider = shared.provider(self.settings)

    def ai_connected(self) -> None:
        self.use_brain()
        self.say(self.commands._reply("ai_key_saved", None).text, "excited", hold=3.0)
        self.animator.hop(34)

    def show(self, commands: list[str]) -> None:
        """Do these one after another, each once he's free (python main.py --do "dance" "steal something")."""
        if not commands:
            return
        if self.life.state != "awake":
            self.life.wake(startled=False)
        if self.walker.walking or self.life.busy():
            QTimer.singleShot(500, lambda: self.show(commands))
            return
        self.handle_text(commands[0])
        QTimer.singleShot(2500, lambda: self.show(commands[1:]))

    def _typed_text(self, text: str) -> None:
        self.voice.end_conversation()          # switched to the keyboard
        self.handle_text(text)

    def _do_pc(self, reply: Reply) -> bool | None:
        """Windows, volume and so on: done right here, so what he says about it is true. None: not one of those."""
        if not (reply.action or "").startswith("pc:"):
            return None
        from features import pc
        worked, key, fields = pc.do(reply.action[3:])
        reply.text, reply.action = self.commands._reply(key, None, **fields).text, None
        if not worked:
            reply.expression = "confused"
        return worked

    def act(self, reply: Reply) -> None:
        """Carry out a reply: say it, and do whatever it asks."""
        self._do_pc(reply)
        if reply.action and reply.action.startswith(("voice:", "wake:", "convo:", "robot:")):
            self.voice.do(reply)
            if reply.action in ("voice:off", "voice:stop"):
                self.say(reply.text, reply.expression, speak=False)
                return
            if reply.action == "wake:learn":
                self.say(reply.text, "listening", hold=8.0, then=self.voice.learn_next, then_ms=120)
                return
        if reply.action == "persona:changed":
            self.spirit.persona_changed()
        if reply.action and reply.action.startswith("text:"):
            self.text.asked(reply.action[5:])
            return
        if reply.action and reply.action.startswith("set:"):
            _, key, value = reply.action.split(":", 2)
            self.settings.set(key, {"on": True, "off": False}.get(value, value))
        if reply.action and reply.action.startswith("guard:"):
            _, how, what = reply.action.split(":", 2)
            extra, fine = (set(self.settings.get(k) or []) - {what} for k in ("guard_extra", "guard_allowed"))
            (fine if how == "allow" else extra).add(what)
            self.settings.set("guard_extra", sorted(extra), save=False)
            self.settings.set("guard_allowed", sorted(fine))
        if reply.action and reply.action.startswith("mode:"):
            self.set_mode(reply.action.split(":", 1)[1])
        if reply.action == "feed:give":
            self.voice.step_away()
            self.say(reply.text, reply.expression, hold=1.2, then=lambda: self.feed(drop_on_him=True), then_ms=300)
            return
        if reply.action == "trick:any":
            self.voice.step_away()
            self.say(reply.text, reply.expression, hold=1.4, then=self.do_trick, then_ms=300)
            return
        if reply.action == "streak:show":
            self.voice.step_away()
            self.show_streak()
            return
        if reply.action == "diary:show":
            self.voice.step_away()
            self.show_diary(reply.text)
            return
        if reply.action == "party:now":
            self.voice.step_away()
            self.say(reply.text, reply.expression, hold=3.0, then=self.birthday_party, then_ms=200)
            return
        if reply.action and reply.action.startswith("game:"):
            self.voice.end_conversation()
            self.say(reply.text, reply.expression, hold=1.8)
            QTimer.singleShot(600, lambda g=reply.action[5:]: self.start_game(g))
            return
        if reply.action and reply.action.startswith("music:"):
            self.voice.end_conversation()
            self.media.send(reply.action[6:])
            self.say(reply.text, reply.expression, hold=2.0)
            return
        if reply.action and reply.action.startswith("icon:"):
            self.voice.step_away()
            what = reply.action[5:]
            self.say(reply.text, reply.expression, hold=1.0)
            QTimer.singleShot(900, lambda: self.thief.asked(what))
            return
        if reply.action == "friend:call":
            self.voice.end_conversation()
            self.say(reply.text, reply.expression, hold=2.0)
            QTimer.singleShot(2200, self.call_friend)
            return
        if reply.action in ("tidy:offer", "tidy:undo"):
            self.voice.step_away()
            if reply.action == "tidy:undo":
                self.undo_tidy()
            else:
                self.offer_tidy(asked=True)
            return
        if reply.action in ("climb:go", "climb:top"):
            self.voice.step_away()
            if self.climber.active or self.percher.active or self.peeker.active:
                return
            to_top = True if reply.action == "climb:top" else None
            self.say(reply.text, reply.expression, hold=1.2,
                     then=lambda: self.climber.start(to_top=to_top), then_ms=300)
            return
        if reply.action == "peek:go":
            self.voice.step_away()
            if self.peeker.active or self.percher.active or self.peeker.spot() is None:
                self.say(self.commands._reply("peek_no_room", "confused").text, "confused", hold=3.0)
                return
            self.say(reply.text, reply.expression, hold=1.2, then=self._peek_now, then_ms=400)
            return
        if reply.action in ("perch:go", "perch:down"):
            self.voice.step_away()
            if reply.action == "perch:down":
                self.say(reply.text, reply.expression, hold=1.5)
                self.percher.hop_down()
                return
            if self.percher.active or self.percher.spot() is None:
                self.say(self.commands._reply("perch_no_room", "confused").text, "confused", hold=3.0)
                return
            self.say(reply.text, reply.expression, hold=1.2, then=self._perch_now, then_ms=400)
            return
        if reply.action and reply.action.startswith("chaos:"):
            what = reply.action.split(":", 1)[1]
            if what in ("on", "off"):
                self.settings.set("chaos_mode", what == "on")
            else:
                self.voice.end_conversation()
                if what == "grab_cursor":
                    self.say(reply.text, reply.expression, hold=1.5, then=self.chaos.grab_when_still, then_ms=300)
                    return
                self.say(reply.text, reply.expression, hold=1.5,
                         then=lambda: self.chaos.start(None if what == "go" else what), then_ms=700)
                return
        if reply.action and reply.action.startswith("walk:"):
            what = reply.action.split(":", 1)[1]
            self.settings.set("walk_around", what != "stay")
            if what == "stay":
                self.walker.stop()
            elif what in ("go", "tour"):
                self.voice.step_away()                   # off he goes; he listens again when he's back
                self.say(reply.text, reply.expression, hold=2.5)
                self.walker.start("tour" if what == "tour" else None, chatty=True)
                return
        if reply.hop:
            self.animator.hop(30)
        if reply.reminders_changed:
            self._schedule_reminders()
        if reply.pomodoro_changed:
            self._refresh_pomodoro()
        if reply.action == "quit":
            self.chat.close_box()
            self.say(reply.text, reply.expression, hold=5.0, then=self.quit, then_ms=1600)
            return
        if reply.action == "stats":
            self._show_bars()
            self.say(reply.text, "stats", hold=5.0)
            self.card.hide()
            return
        self.say(reply.text, reply.expression, hold=6.0 if reply.card else 4.0)
        if reply.card:
            self._follow()
            self.card.show_card(reply.card)
        else:
            self.card.hide()
        if reply.launch:
            from features import launcher
            target = reply.launch
            def run() -> None:
                try:
                    launcher.launch(target)
                except OSError:
                    QTimer.singleShot(0, lambda: self.say(pick("launch_failed", self.settings.get("mode")), "confused"))
            QTimer.singleShot(500, run)
        if reply.url:
            url = reply.url
            # Starting the browser can take a moment: keep it off the UI thread.
            QTimer.singleShot(700, lambda: threading.Thread(target=webbrowser.open, args=(url,),
                                                            daemon=True).start())

    # ----- pomodoro ----------------------------------------------------------
    def _refresh_pomodoro(self) -> None:
        """Show or hide the timer, and sit quietly while focusing."""
        pomo = self.features.pomodoro
        self.life.refresh_base()                    # sits quietly ("chill") while focusing
        if pomo.running and self.pet.isVisible():
            self._update_badge()
            self.badge.show()
            self._follow()
        else:
            self.badge.hide()
            self._follow()
        if pomo.running and not pomo.paused:
            if not self._pomo_timer.isActive():
                self._pomo_timer.start(1000)
        else:
            self._pomo_timer.stop()

    def _update_badge(self) -> None:
        pomo, now = self.features.pomodoro, datetime.now()
        self.badge.set_state(pomo.phase, P.clock(pomo.remaining(now)), pomo.progress(now), pomo.paused)

    def _pomo_tick(self) -> None:
        event = self.features.pomodoro.tick(datetime.now())
        if event:
            self._pomo_event(event)
        elif self.badge.isVisible():
            self._update_badge()

    def _pomo_event(self, event: str) -> None:
        """A phase ended: he celebrates a finished session, and calls you back after a break."""
        text = self.commands.focus.event_text(event)
        if event in (P.FOCUS_DONE, P.FOCUS_DONE_LONG):
            text = f"{text} {self._guard_report()}".strip()
        self._refresh_pomodoro()
        if self.settings.get("sounds"):
            sound.ding()
        if event in (P.FOCUS_DONE, P.FOCUS_DONE_LONG):
            self.life.mood_event("pomodoro")
            self.say(text, "celebrating", hold=6.0)
            self.animator.hop(40)
            QTimer.singleShot(900, lambda: self.animator.hop(30))
        elif event == P.BREAK_DONE:
            self.say(text, "chill", hold=3.0, lead="excited")
            self.animator.hop(30)
        else:
            self.life.mood_event("pomodoro_cycle")
            self.say(text, "happy", hold=5.0)
            self.animator.hop(30)

    def _badge_clicked(self) -> None:
        self.act(self.commands.handle("resume" if self.features.pomodoro.paused else "pause"))

    # ----- system stats ----------------------------------------------------------
    def power_state(self) -> str | None:
        """What his body is feeling: "critical"/"low" battery, a "hot" CPU, or None."""
        return self.battery_watch.state or ("hot" if self.cpu_watch.hot else None)

    @property
    def power_saving(self) -> bool:
        """v2 unplugged mode: on battery he saves power (fewer frames, no wandering)."""
        return bool(self.settings.get("unplugged_mode")) and self.plug_watch.on_battery

    def _apply_power_saving(self) -> None:
        self.animator.saver = self.power_saving
        if self.power_saving and self.walker.walking:
            self.walker.stop()

    def _free_to_react(self) -> bool:
        """For the PC reactions that can wait: on, visible, awake, not focusing, not busy."""
        return bool(self.settings.get("pc_reactions") and self.pet.isVisible() and self.life.state == "awake"
                    and not self.quiet and not self.life.busy()
                    and user_idle_seconds() < 60)

    def leave_note(self, gone: float) -> None:
        """You were away a long time: a sticky note stuck beside him (v2)."""
        from ui.sticky import StickyNote
        if not self.pet.isVisible() or self.chaos.hiding:
            return
        if self._note is not None:
            self._note.close()
        mode, name = self.settings.get("mode"), self.memory.name or "friend"
        text = pick("sticky_away", mode, name=name, time=pcwatch.away_text(gone))
        note = StickyNote(text, tilt=-5.0 if self.pet.anchor().x() > 300 else 4.0)
        a, s = self.pet.anchor(), self.pet.scale
        screen = self.pet.screen().availableGeometry()
        side = -1 if a.x() + 90 * s + note.width() > screen.right() else 1
        x = a.x() + side * round(80 * s) - (note.width() if side < 0 else 0)
        y = a.y() - round(R.CHAR_HEIGHT * s * 0.55) - note.height() // 2
        note.move(max(screen.left(), min(x, screen.right() - note.width())),
                  max(screen.top(), min(y, screen.bottom() - note.height())))
        note.peeled.connect(lambda: setattr(self, "_note", None) if self._note is note else None)
        self._note = note
        note.show()
        if self.life.state == "asleep":
            self.life.wake(startled=False)
        self.animator.express("happy", hold=2.0)
        self.animator.hop(26)

    def _download_event(self, event: str) -> None:
        """A big download: he carries a little box until it's done (v2)."""
        a = self.animator
        mode, name = self.settings.get("mode"), self.memory.name or "friend"
        if event == "start":
            if not a.effects.has("box"):
                a.effects.add("box", a.now())
            a.hop(20)
            if self._free_to_react():
                self.say(pick("download_start", mode, name=name), "excited", hold=2.5)
        else:
            a.effects.drop("box", a.now())
            if self.pet.isVisible() and self.life.state == "awake" and not self.quiet:
                self.say(pick("download_done", mode, name=name), "happy", hold=3.0)
                a.hop(28)

    def _bin_emptied(self, count: int) -> None:
        """You emptied the Recycle Bin: he waves the files goodbye (v2)."""
        if not self.pet.isVisible() or self.life.state != "awake" or self.quiet:
            return
        mode, name = self.settings.get("mode"), self.memory.name or "friend"
        files = "1 file" if count == 1 else f"{count} files"
        self.bubble.hide_now()
        self.life.do_antic("wave")
        QTimer.singleShot(1800, lambda: self.say(pick("bin_emptied", mode, name=name, files=files), "sad", hold=3.0))

    def _too_loud(self) -> None:
        """Very loud sound: he flinches, eyes squeezed shut (v2)."""
        if not self.pet.isVisible() or self.life.state != "awake" or self.life.busy():
            return
        mode, name = self.settings.get("mode"), self.memory.name or "friend"
        self.animator.squash.kick(-2.0)
        self.say(pick("too_loud", mode, name=name), "too_loud", hold=4.0, lead="too_loud", lead_ms=1500)

    def _usb_in(self, drive: str, label: str) -> None:
        """A USB stick went in: "Ooh, what's this?" (v2)."""
        if (not self.settings.get("pc_reactions") or not self.pet.isVisible() or self.life.state == "sulking"
                or self.quiet):
            return
        if self.life.state == "asleep":
            self.life.wake(startled=True)
        mode, name = self.settings.get("mode"), self.memory.name or "friend"
        what = f"{label} ({drive})" if label else f"a drive ({drive})"
        self.say(pick("usb_in", mode, name=name, drive=what), "excited", hold=3.5, lead="surprised", lead_ms=800)
        self.animator.hop(30)

    def _stuffed(self, free_gb: float) -> None:
        """The disk is nearly full: he looks stuffed (v2)."""
        mode, name = self.settings.get("mode"), self.memory.name or "friend"
        free = f"{free_gb:.1f} GB" if free_gb >= 1 else f"{round(free_gb * 1024)} MB"
        self.animator.squash.kick(-2.5)
        self.say(pick("disk_low", mode, name=name, free=free), "stuffed", hold=5.0, lead="stuffed", lead_ms=1400)

    def _net_event(self, event: str) -> None:
        """Wi-Fi dropped: his antenna droops and he hunts for a signal. Back: relief (v2)."""
        if (not self.settings.get("pc_reactions") or not self.pet.isVisible() or self.life.state != "awake"
                or self.quiet or (event == "lost" and self.life.busy())):
            return
        mode, name = self.settings.get("mode"), self.memory.name or "friend"
        if event == "lost":
            self.say(pick("wifi_lost", mode, name=name), "no_signal", hold=6.0, lead="no_signal", lead_ms=1600)
        else:
            self.say(pick("wifi_back", mode, name=name), "excited", hold=3.0)
            self.animator.hop(28)

    def _woke_up(self) -> None:
        """The laptop woke up: a good-morning stretch (v2)."""
        if not self.settings.get("pc_reactions") or not self.pet.isVisible() or self.life.busy():
            return
        if self.life.state == "asleep":
            self.life.wake(startled=False)
        mode, name = self.settings.get("mode"), self.memory.name or "friend"
        key = "woke_morning" if datetime.now().hour < 12 else "woke_up"
        self.life.do_antic("stretch")
        QTimer.singleShot(2600, lambda: self.say(pick(key, mode, name=name), "happy", hold=3.5))

    def _plug_event(self, plug: str, name: str, mode: str, percent: int = 100) -> None:
        if self.life.state == "asleep":
            return                                        # he sleeps through it
        if plug == "unplugged":
            if self.settings.get("sounds"):
                sound.ding()
            self.say(pick("unplugged", mode, name=name), "surprised", hold=3.5, lead="panic", lead_ms=900)
            self.animator.hop(34)
        else:
            # A big sigh of relief while a battery fills up on his visor (v2).
            self.bubble.hide_now()
            self.animator.pose.bars = ((max(0.08, percent / 100), "B", True),)
            self.animator.express("stats", hold=2.4)
            self.animator.squash.kick(-1.2)
            QTimer.singleShot(2500, lambda: (self.say(pick("plugged_back", mode, name=name), "content", hold=3.0),
                                             self.animator.hop(22)))

    def _show_bars(self) -> None:
        s = self.sampler.latest or self.sampler.sample()
        bars = [(s.cpu / 100, "C", False), (s.ram / 100, "R", False)]
        if s.battery:
            bars.append((s.battery.percent / 100, "B", True))
        self.animator.pose.bars = tuple(bars)

    def _check_stats(self) -> None:
        self._check_meeting()
        self._check_music()
        gone = self.away_watch.update(user_idle_seconds())
        if gone and self.settings.get("away_notes"):
            QTimer.singleShot(1500, lambda: self.leave_note(gone))
        if self.sleep_watch.update() == "woke":
            QTimer.singleShot(2500, self._woke_up)        # give Windows a moment to settle
        net = self.net_watch.update(pcwatch.online())
        if net:
            self._net_event(net)
        if self.settings.get("pc_reactions") and self.volume_watch.update(pcwatch.loudness()) == "loud":
            self._too_loud()
        if self.settings.get("pc_reactions"):
            dl = self.download_watch.update(pcwatch.downloading(self._downloads_dir))
            if dl:
                self._download_event(dl)
        elif self.animator.effects.has("box"):
            self.animator.effects.drop("box", self.animator.now())
        if self.settings.get("pc_reactions"):
            binned = self.recycle_watch.update(pcwatch.recycle_bin_count())
            if binned:
                self._bin_emptied(binned)
        usb = self.usb_watch.update(pcwatch.removable_drives())
        if usb:
            self._usb_in(*usb)
        if time.monotonic() - self._disk_checked > 300:   # disk space: every 5 minutes
            self._disk_checked = time.monotonic()
            reading = pcwatch.system_disk()
            if self._free_to_react() and self.disk_watch.update(reading) == "low":
                self._stuffed(reading[0])
        s = self.sampler.sample()
        before = self.power_state()
        battery = self.battery_watch.update(s.battery)
        plug = self.plug_watch.update(s.battery)
        self._apply_power_saving()
        cpu = self.cpu_watch.update(s.cpu)
        if self.power_state() != before:
            self.life.refresh_base()
        name, mode = self.memory.name or "friend", self.settings.get("mode")
        if battery in ("low", "critical"):
            pct = str(s.battery.percent)
            if self.settings.get("sounds"):
                sound.ding()
            if battery == "critical":
                # Dramatic panic: wobbling, wide eyes, frantic hops.
                self.say(pick("battery_critical", mode, name=name, percent=pct), "panic", hold=5.0, lead="panic",
                         lead_ms=1600)
                for i in range(3):
                    QTimer.singleShot(150 + i * 650, lambda: self.animator.hop(32))
            else:
                self.say(pick("battery_low", mode, name=name, percent=pct), "tired", hold=4.0, lead="tired")
        elif battery == "saved":
            self.say(pick("battery_saved", mode, name=name), "happy", hold=3.0)
            self.animator.hop(30)
        elif plug and self.pet.isVisible() and (
                (plug == "unplugged" and self.settings.get("unplugged_mode"))
                or (plug == "plugged" and (self.settings.get("unplugged_mode") or self.settings.get("pc_reactions")))):
            self._plug_event(plug, name, mode, s.battery.percent if s.battery else 100)
        elif cpu == "hot" and not self.quiet:
            now = time.monotonic()
            if now - self._hot_said_at > HOT_LINE_GAP and not self.life.busy() and self.life.state == "awake":
                self._hot_said_at = now
                self.say(pick("cpu_hot", mode, name=name), "hot", hold=4.0)

    # ----- nudges -------------------------------------------------------------
    def _check_nudges(self) -> None:
        self._check_birthday()
        self._check_focus_report()
        self._check_habits()
        self._check_friend()
        self._check_age()
        self._check_daytime()
        self._check_diary()
        self._check_tidy()
        nudges, now = self.features.nudges, datetime.now()
        kind = nudges.due(now)
        if not kind:
            return
        pomo = self.features.pomodoro
        if not self.pet.isVisible():
            nudges.done(kind, now)                         # hidden: skip this one
        elif self.meeting.active:
            nudges.postpone(kind, now, 5)                  # on a call: try again after it
        elif pomo.focusing:
            # He sits quietly during focus: save it for the break.
            nudges.postpone(kind, now, pomo.remaining(now) / 60 + 0.5)
        elif user_idle_seconds() > AWAY_SECONDS or self.bubble.isVisible() or self.chat.isVisible():
            nudges.postpone(kind, now, 1)                  # away or busy: try again soon
        else:
            nudges.done(kind, now)
            self.act(self.commands._reply(f"nudge_{kind}", "happy"))
            self.animator.hop(30)

    # ----- streaks and levels (v2) ---------------------------------------------
    def earned(self, kind: str) -> None:
        """From his mood events: a finished focus session or task earns XP."""
        if kind not in ("pomodoro", "task") or not self.settings.get("streaks_on"):
            return
        result = self.streaks.earn(kind)
        mode, name = self.settings.get("mode"), self.memory.name or "friend"
        if "level_up" in result:
            trick = TRICK_NAMES.get(result["trick"], result["trick"])
            QTimer.singleShot(6500, lambda: self._level_up(result["level_up"], trick))
        elif result.get("streak_day", 0) >= 2:
            n = result["streak_day"]
            QTimer.singleShot(6500, lambda: not self.life.busy() and self.say(
                pick("streak_day", mode, name=name, days=str(n)), "excited", hold=3.5))

    def _level_up(self, level: int, trick: str) -> None:
        mode, name = self.settings.get("mode"), self.memory.name or "friend"
        self.bubble.hide_now()
        self.party()
        self.say(pick("level_up", mode, name=name, level=str(level), title=self.streaks.title, trick=trick),
                 "celebrating", hold=6.0)

    def party(self) -> None:
        self.animator.express("celebrating", hold=2.6)
        self.animator.effects.add("confetti", self.animator.now())
        self.animator.hop(40)
        QTimer.singleShot(700, lambda: self.animator.hop(30))
        QTimer.singleShot(1300, lambda: self.animator.effects.add("confetti", self.animator.now()))

    def do_trick(self, name: str | None = None) -> None:
        """One of the tricks he has unlocked (a random one if none is named)."""
        import random as _random
        tricks = self.streaks.tricks()
        name = name if name in tricks else _random.choice(tricks)
        self.bubble.hide_now()
        if self.percher.active:
            self.percher.hop_down()
        if name in ("moonwalk", "zoomies"):
            self.walker.start(name, chatty=True)
        elif name in ("dance", "hide"):
            self.chaos.start(name)
        elif name == "party":
            self.party()
        else:
            self.life.do_antic(name)

    def show_streak(self) -> None:
        from brain.reply import Card
        mode, name = self.settings.get("mode"), self.memory.name or "friend"
        st = self.streaks
        nxt = st.to_next()
        items = [(f"Level {st.level}: {st.title}", False),
                 (f"{st.xp} XP" + (f" ({nxt} to the next level)" if nxt is not None else " (max level!)"), False),
                 (f"Streak: {st.current_streak()} day{'s' if st.current_streak() != 1 else ''} (best {st.best})", False),
                 ("Tricks: " + ", ".join(TRICK_NAMES.get(t, t) for t in st.tricks()), False)]
        card = Card(title="My level", items=items, footer="Focus +10 XP · task +5 XP")
        self.say(pick("streak_show", mode, name=name, level=str(st.level), title=st.title), "happy", hold=6.0)
        self._follow()
        self.card.show_card(card)

    # ----- nightly diary (v2) ----------------------------------------------------
    def _diary_minute(self) -> None:
        late = self.diary.roll_over(self.settings.get("mode"), self.memory.name or "friend")   # 6am: a new day
        if late is None:
            self.diary.flush()

    def _check_diary(self) -> None:
        """In the evening, once: he writes today's entry and holds it up for you."""
        if not self.settings.get("diary") or not self.diary.due() or not self.pet.isVisible():
            return
        if (self.quiet or user_idle_seconds() > 60 or self.life.state != "awake"
                or self.life.busy() or self.bubble.isVisible() or self.chat.isVisible()):
            return
        self.diary.write(self.settings.get("mode"), self.memory.name or "friend")
        self.animator.express("thinking", hold=1.5)
        QTimer.singleShot(1600, lambda: self.show_diary(
            pick("diary_written", self.settings.get("mode"), name=self.memory.name or "friend")))

    def show_diary(self, text: str | None = None) -> None:
        """Hold up the latest entry on his card."""
        from brain.reply import Card
        mode, name = self.settings.get("mode"), self.memory.name or "friend"
        entry = self.diary.latest()
        if not self.pet.isVisible():
            self.toggle_visible()
        if entry is None:
            self.say(pick("diary_empty", mode, name=name), "thinking", hold=4.0)
            return
        try:
            d = datetime.fromisoformat(entry["day"])
            when = f"{d.strftime('%A')} {d.day} {d.strftime('%B')}"
        except (KeyError, ValueError):
            when = ""
        lines = list(entry.get("lines", []))
        opener = (lines.pop(0) if lines else "Dear diary").rstrip(",. ")
        title = f"{opener} · {when}" if when else opener
        card = Card(title=title, items=[(line, False) for line in lines], footer="Saved in Bofrot diary.txt")
        self.say(text or pick("diary_show", mode, name=name), "content", hold=6.0)
        self._follow()
        self.card.show_card(card)

    # ----- perching (v2) -------------------------------------------------------
    # ----- weekly focus score (v2) ------------------------------------------------
    def _check_focus_report(self) -> None:
        """Mondays (or the first day you're around after): last week's focus score, once a week."""
        from datetime import timedelta
        from features import focusreport as Fr
        if not self.settings.get("focus_report"):
            return
        today = datetime.now().date()
        monday = today - timedelta(days=today.weekday())
        week_id = monday.isoformat()
        if self.settings.get("focus_report_week") == week_id:
            return
        last_sunday = monday - timedelta(days=1)
        if not Fr.worth_reporting(self.features.pomodoro.history, last_sunday):
            self.settings.set("focus_report_week", week_id)          # nothing to report this week
            return
        if (not self.pet.isVisible() or self.life.state != "awake" or self.life.busy() or self.quiet
                or self.playing or user_idle_seconds() > 60 or datetime.now().hour < 8):
            return
        self.settings.set("focus_report_week", week_id)
        self.act(self.commands.focus_report(end=last_sunday))

    # ----- habits (v2) ------------------------------------------------------------
    def _check_habits(self) -> None:
        """In the evening, a nudge for a habit you've kept up but haven't done today (once a day)."""
        from features import habits as H
        now = datetime.now()
        today = now.date()
        if now.hour < H.EVENING_HOUR or self.settings.get("habit_nudged") == today.isoformat():
            return
        due = H.evening_due(self.features.habits.items, today)
        if not due:
            return
        if (not self.pet.isVisible() or self.life.state != "awake" or self.life.busy() or self.quiet
                or self.playing or user_idle_seconds() > 60):
            return
        self.settings.set("habit_nudged", today.isoformat())
        h = max(due, key=lambda x: H.streak(x, today))
        mode, name = self.settings.get("mode"), self.memory.name or "friend"
        self.say(pick("habit_evening", mode, name=name, habit=h["name"], days=str(H.streak(h, today))),
                 "thinking", hold=4.5, lead="surprised")

    # ----- meeting mode (v2) -------------------------------------------------------
    @property
    def quiet(self) -> bool:
        """Focusing or on a call: no unasked-for talking, nudges, wandering or chaos."""
        meeting = getattr(self, "meeting", None)         # made partway through start-up
        return self.features.pomodoro.focusing or (meeting is not None and meeting.active)

    def _check_meeting(self) -> None:
        from features.meeting import mic_users
        if not self.settings.get("meeting_mode"):
            if self.meeting.active:
                self.meeting.active = False
                self._meeting_over(0)
            return
        event = self.meeting.update(mic_users(), time.monotonic())
        if event == "start":
            self._meeting_started()
        elif event == "end":
            self._meeting_over(self.meeting.minutes(time.monotonic()))

    def _meeting_started(self) -> None:
        if not self.walker.on_errand:
            self.walker.stop()
        self.peeker.cancel()
        self.friend.cancel()
        self._off_wall()
        self.voice.end_conversation()
        self.voice.stop()
        self.life.refresh_base()
        if self.pet.isVisible() and self.life.state == "awake":
            mode, name = self.settings.get("mode"), self.memory.name or "friend"
            self.animator.express("shh", hold=3.5)
            self.say(pick("meeting_start", mode, name=name, app=self.meeting.app), "shh", hold=3.0,
                     speak=False, lead="shh", lead_ms=900)

    def _meeting_over(self, minutes: int) -> None:
        self.life.refresh_base()
        if minutes >= 3 and self.pet.isVisible() and self.life.state == "awake":
            mode, name = self.settings.get("mode"), self.memory.name or "friend"
            self.say(pick("meeting_over", mode, name=name, minutes=str(minutes)), "happy", hold=3.5)
            self.animator.hop(24)
            self.diary.note("calls")

    # ----- git nag (v2) ------------------------------------------------------------
    def _git_nag(self, repo: str, changed: int, hours: float) -> None:
        if (not self.pet.isVisible() or self.life.state != "awake" or self.quiet
                or self.playing or self._stepped_aside):
            return
        mode, name = self.settings.get("mode"), self.memory.name or "friend"
        files = f"{changed} changed file{'s' if changed != 1 else ''}"
        if hours < 0:
            line = pick("git_nag_first", mode, name=name, repo=repo, files=files)
        else:
            line = pick("git_nag", mode, name=name, repo=repo, files=files, hours=str(int(hours)))
        self.say(line, "thinking", hold=5.0, lead="surprised")

    # ----- morning briefing (v2) ---------------------------------------------------
    def _morning_briefing(self) -> None:
        reply = self.commands.briefing(morning=True)
        if reply.card is None:
            return                                       # nothing planned: no need to say so
        self.act(reply)

    # ----- music (v2) --------------------------------------------------------------
    def _media_answer(self, cmd: str, result: str) -> None:
        from features.music import app_name
        mode, name = self.settings.get("mode"), self.memory.name or "friend"
        if not result:
            self.say(pick("music_nothing", mode, name=name), "confused", hold=3.0)
            return
        if cmd == "what":
            title, artist, app = (result.split("|") + ["", ""])[:3]
            key = "music_is" if artist else "music_is_untitled"
            self.say(pick(key, mode, name=name, title=title, artist=artist, app=app_name(app)), "happy", hold=4.0)

    def _check_music(self) -> None:
        """Every few seconds: groove now and then while music plays."""
        from features.music import groove, is_meeting
        if self.settings.get("music_dance"):
            self.media.start()                           # no-op once running
        playing = (self.settings.get("music_dance") and self.media.playing and not is_meeting(self.media.app_id))
        if not self._dance.update(bool(playing), time.monotonic()):
            return
        if (not self.pet.isVisible() or self.life.state != "awake" or self.life.busy() or self.playing
                or self.quiet or self.climber.off_floor or self.percher.active
                or self.friend.active or self._stepped_aside):
            return
        dur = groove(self.animator)
        QTimer.singleShot(int(dur * 1000) + 200, lambda: self.animator.effects.drop("notes", self.animator.now()))
        self.diary.note("danced")

    # ----- Bofrot's friend (v2) ----------------------------------------------------
    def _check_friend(self) -> None:
        if not self.settings.get("friend_visits") or self.friend.active:
            return
        if not self.friend.due(time.time()):
            return
        if (not self.pet.isVisible() or self.life.state != "awake" or self.life.busy() or self.playing
                or self.quiet or user_idle_seconds() > 60 or self.climber.off_floor
                or self.percher.active or self._stepped_aside):
            return
        self.friend.visit()

    def call_friend(self) -> None:
        if self.friend.active:
            return
        if not self.pet.isVisible():
            self.toggle_visible()
        self.friend.visit()

    # ----- mini games (v2) ---------------------------------------------------------
    @property
    def playing(self) -> bool:
        if getattr(self, "catch", None) is not None and self.catch.active:
            return True
        return getattr(self, "_game", None) is not None and self._game.isVisible()

    def start_game(self, name: str) -> None:
        if self.playing:
            self._game.raise_()
            self._game.activateWindow()
            return
        self.walker.stop()
        if self.life.state != "awake":
            self.life.wake(startled=False)
        if name == "catch":
            self.voice.end_conversation()
            self.catch.start()
            return
        if name == "typing":
            from ui.typing_dialog import TypingDialog
            from features.games.typing import START_WPM
            self._game = TypingDialog(lambda: int(self.settings.get("typing_wpm") or START_WPM),
                                      self._typing_start, self._typing_done)
        elif name == "rps":
            from features.games.rps import Rps
            from ui.rps_dialog import RpsDialog
            self._rps = Rps()
            self._game = RpsDialog(self._rps_move)
        else:
            return
        self._game.finished.connect(self._game_closed)
        pet = self.pet.frameGeometry()
        self._game.adjustSize()
        x = pet.left() - self._game.width() - 10
        if x < self.pet.screen().availableGeometry().left():
            x = pet.right() + 10
        self._game.move(x, max(self.pet.screen().availableGeometry().top(), pet.bottom() - self._game.height()))
        self._game.show()

    def _game_closed(self, *_):
        self._game = None
        if self.animator.effects.has("keyboard"):
            self.animator.effects.drop("keyboard", self.animator.now())
            self.animator.express(self.animator.base_expression)
        if getattr(self, "_rps", None) and (self._rps.you or self._rps.him):
            mode, name = self.settings.get("mode"), self.memory.name or "friend"
            r = self._rps
            key = "rps_bye_won" if r.you > r.him else "rps_bye_lost" if r.him > r.you else "rps_bye_tie"
            self.say(pick(key, mode, name=name, score=f"{r.you} to {r.him}"), None, hold=3.0)
            self.diary.note("games")
        self._rps = None

    def _typing_start(self) -> None:
        self.bubble.hide_now()
        self.animator.express("typing", hold=120.0)

    def _typing_done(self, you_won: bool, your_wpm: int, his_wpm: int) -> None:
        from features.games.typing import next_speed
        a = self.animator
        a.effects.drop("keyboard", a.now())
        self.settings.set("typing_wpm", next_speed(his_wpm, you_won))
        best = int(self.settings.get("typing_best") or 0)
        record = you_won and your_wpm > best
        if record:
            self.settings.set("typing_best", your_wpm)
        self.diary.note("games")
        mode, name = self.settings.get("mode"), self.memory.name or "friend"
        key = "typing_record" if record else "typing_you_won" if you_won else "typing_he_won"
        face = "grumpy" if you_won and not record else "surprised" if record else "celebrating"
        a.express(face, hold=2.5)
        self.say(pick(key, mode, name=name, wpm=str(your_wpm), his=str(his_wpm)), face, hold=3.5)

    def _rps_move(self, move: str) -> None:
        self.bubble.hide_now()
        a = self.animator
        a.express("smug", hold=1.6)
        for i in range(3):                                  # rock... paper... scissors...
            QTimer.singleShot(i * 380, lambda: a.hop(16))
        QTimer.singleShot(1250, lambda: self._rps_reveal(move))

    def _rps_reveal(self, move: str) -> None:
        if not self.playing or getattr(self, "_rps", None) is None:
            return
        him, res = self._rps.play(move)
        a = self.animator
        a.effects.add(f"rps_{him}", a.now())
        mode, name = self.settings.get("mode"), self.memory.name or "friend"
        face = {"win": "grumpy", "lose": "celebrating", "draw": "surprised"}[res]
        a.express(face, hold=2.2)
        if res == "lose":
            a.hop(30)
        caught = len(self._rps.history) >= 3 and len(set(self._rps.history[-3:])) == 1 and res == "lose"
        key = "rps_caught" if caught else f"rps_{res}"
        line = pick(key, mode, name=name, you=move, him=him)
        self.say(line, face, hold=2.4)
        verdict = {"win": "You win!", "lose": "He wins!", "draw": "A draw!"}[res]
        self._game.show_result(f"You: {move}. Bofrot: {him}. {verdict}", self._rps.score)

    # ----- weather mood (v2) -------------------------------------------------------
    def _locate_city(self, city: str) -> None:
        self._pending_city = city
        self._weather_worker.locate(city)

    def _city_found(self, place) -> None:
        mode, name = self.settings.get("mode"), self.memory.name or "friend"
        if not place:
            self.say(pick("weather_no_city", mode, name=name, city=self._pending_city), "confused", hold=3.5)
            return
        where = f"{place['name']}, {place['country']}" if place.get("country") else place["name"]
        self.settings.set("weather_place", {"name": where, "lat": place["lat"], "lon": place["lon"]})
        self.say(pick("weather_city_set", mode, name=name, city=where), "happy", hold=3.5)
        self.weather.state = "nice"                           # react to the first reading for the new place
        self._fetch_weather()

    def _fetch_weather(self) -> None:
        place = self.settings.get("weather_place")
        if isinstance(place, dict) and "lat" in place and self.settings.get("weather_mood"):
            self._weather_worker.fetch(place["lat"], place["lon"])

    def _weather_update(self, reading) -> None:
        turned = self.weather.update(reading)
        if not turned or not self.pet.isVisible() or self.life.state != "awake" or self.life.busy():
            return
        if self.quiet or user_idle_seconds() > 60:
            return
        mode, name = self.settings.get("mode"), self.memory.name or "friend"
        temp = f"{round(self.weather.temp)}°C"
        self.say(pick(f"weather_{turned}", mode, name=name, temp=temp), turned, hold=4.5)

    def _weather_now(self) -> dict | None:
        place = self.settings.get("weather_place")
        if not isinstance(place, dict):
            return None
        return {"place": place.get("name", ""), "temp": self.weather.temp, "code": self.weather.code,
                "feel": self.weather.state}

    # ----- getting older (v2) -----------------------------------------------------
    def _born_on(self):
        from datetime import date
        from data.storage import app_dir
        value = self.settings.get("born_on")
        try:
            return date.fromisoformat(value)
        except (TypeError, ValueError):
            pass
        try:                                             # an existing install: when his folder appeared
            born = datetime.fromtimestamp(os.path.getctime(app_dir())).date()
        except OSError:
            born = datetime.now().date()
        self.settings.set("born_on", born.isoformat())
        return born

    @property
    def veteran(self) -> bool:
        return self.age.veteran(datetime.now().date())

    def _check_age(self) -> None:
        """1 week, 30 days, 100 days, a year...: a little party (once each)."""
        today = datetime.now().date()
        due = self.age.milestone_due(today)
        if due is None:
            return
        if (not self.pet.isVisible() or self.life.state != "awake" or self.life.busy()
                or self.quiet or user_idle_seconds() > 60):
            return
        self.settings.set("age_celebrated", self.age.celebrate(due))
        mode, name = self.settings.get("mode"), self.memory.name or "friend"
        self.party()
        key = "age_veteran" if due == 30 else "age_milestone"
        self.say(pick(key, mode, name=name, days=str(due), age=describe_age(due)), "celebrating", hold=5.0)

    # ----- birthday (v2) ---------------------------------------------------------
    def _check_birthday(self) -> None:
        """On your birthday, the first time you're around: a party (once a year)."""
        from features import birthday as B
        today = datetime.now().date()
        if not B.is_today(self.memory.get("birthday"), today):
            return
        if self.settings.get("birthday_partied") == today.year:
            return
        if (not self.pet.isVisible() or self.life.busy() or self.quiet
                or user_idle_seconds() > 60):
            return
        if self.life.state == "asleep":
            self.life.wake(startled=False)
        self.birthday_party()

    def birthday_party(self) -> None:
        from ui.party import Party, DURATION
        self.settings.set("birthday_partied", datetime.now().year)
        if not self.pet.isVisible():
            self.toggle_visible()
        mode, name = self.settings.get("mode"), self.memory.name or "friend"
        screen = self.pet.screen().geometry()
        banner = f"Happy birthday, {self.memory.name}!" if self.memory.name else "Happy birthday!"
        if getattr(self, "_party", None) is not None:
            self._party.close()
        self._party = Party(screen, banner)
        self._party.show()
        self.party()                                        # his own confetti and hops
        for i in range(1, 5):
            QTimer.singleShot(i * 2400, lambda: (self.animator.effects.add("confetti", self.animator.now()),
                                                 self.animator.hop(30)))
        self.say(pick("bday_party", mode, name=name), "celebrating", hold=6.0)
        if self.settings.get("sounds"):
            sound.ding()
        QTimer.singleShot(int(DURATION * 1000) + 500, lambda: setattr(self, "_party", None))

    # ----- the desktop cleaner (v2) -----------------------------------------------
    def _check_tidy(self) -> None:
        """At most once a week, if the desktop is messy and you're around: offer to tidy it."""
        if not self.settings.get("tidy_offers") or self.tidy_folder is None:
            return
        last = self.settings.get("tidy_offered_at") or 0
        if time.time() - last < 7 * 24 * 3600:
            return
        if (not self.pet.isVisible() or self.life.state != "awake" or self.life.busy()
                or self.quiet or user_idle_seconds() > 60):
            return
        self.settings.set("tidy_offered_at", time.time())
        if len(tidy.loose_files(self.tidy_folder)) >= tidy.MESSY:
            self.offer_tidy(asked=False)

    def offer_tidy(self, asked: bool = True) -> None:
        """Show the plan. Nothing moves unless you click "Tidy up"."""
        from ui.tidy_dialog import TidyDialog
        mode, name = self.settings.get("mode"), self.memory.name or "friend"
        groups = tidy.plan(self.tidy_folder) if self.tidy_folder else {}
        count = sum(len(v) for v in groups.values())
        if count == 0:
            self.say(pick("tidy_clean", mode, name=name), "happy", hold=3.0)
            return
        self.say(pick("tidy_offer" if asked else "tidy_messy", mode, name=name, count=str(count)), "thinking",
                 hold=4.0)
        if self._tidy_dialog is not None:
            self._tidy_dialog.close()
        dlg = TidyDialog(groups, self._do_tidy)
        self._tidy_dialog = dlg
        QTimer.singleShot(1200, lambda: (dlg.show(), dlg.raise_(), dlg.activateWindow()))

    def _do_tidy(self, groups: dict) -> None:
        from data.storage import load_json, save_json
        moves = tidy.apply(self.tidy_folder, groups)
        if moves:
            log = load_json("tidy_log.json", [])
            log = (log if isinstance(log, list) else []) + [tidy.log_entry(moves)]
            save_json("tidy_log.json", log[-20:])
        mode, name = self.settings.get("mode"), self.memory.name or "friend"
        folders = len({os.path.dirname(m["to"]) for m in moves})
        self.say(pick("tidy_done", mode, name=name, count=str(len(moves)), folders=str(folders)), "celebrating",
                 hold=4.0)
        self.animator.hop(30)

    def undo_tidy(self) -> None:
        from data.storage import load_json, save_json
        mode, name = self.settings.get("mode"), self.memory.name or "friend"
        log = load_json("tidy_log.json", [])
        if not isinstance(log, list) or not log:
            self.say(pick("tidy_nothing_to_undo", mode, name=name), "confused", hold=3.0)
            return
        entry = log.pop()
        back, skipped = tidy.undo(entry.get("moves", []))
        save_json("tidy_log.json", log)
        key = "tidy_undone" if not skipped else "tidy_undone_some"
        self.say(pick(key, mode, name=name, count=str(back), skipped=str(skipped)), "happy", hold=4.0)

    def _off_wall(self) -> None:
        """Back on the floor at once (hiding, quitting, stepping aside)."""
        if self.climber.off_floor:
            floor = self.climber.floor()
            self.climber.cancel()
            self.pet.move_anchor_to(self.pet.clamp_anchor(floor))
            self.settings.set("position", [floor.x(), floor.y()])
        else:
            self.climber.cancel()

    def _peek_now(self) -> None:
        self.bubble.hide_now()
        if not self.peeker.start():
            self.say(self.commands._reply("peek_no_room", "confused").text, "confused", hold=3.0)

    def _perch_now(self) -> None:
        self.bubble.hide_now()
        if not self.percher.start():
            self.say(self.commands._reply("perch_no_room", "confused").text, "confused", hold=3.0)

    def _off_perch(self) -> None:
        """Back to the floor at once (hiding, quitting, stepping aside)."""
        if self.percher.active:
            floor = self.percher.floor()
            self.percher.cancel()
            self.pet.move_anchor_to(floor)
            self.settings.set("position", [floor.x(), floor.y()])

    # ----- feeding (v2) --------------------------------------------------------
    def _over_him(self, rect) -> bool:
        a, s = self.pet.anchor(), self.pet.scale * self.animator.pose.grow
        body = QRect(round(a.x() - 72 * s), round(a.y() - R.CHAR_HEIGHT * s), round(144 * s), round(R.CHAR_HEIGHT * s))
        return self.pet.isVisible() and body.intersects(rect)

    def feed(self, drop_on_him: bool = False) -> None:
        """Make a bofrot: by the mouse pointer to drag onto him (menu), or dropped
        straight into his hands (when you ask him in words)."""
        from PySide6.QtGui import QCursor
        from ui.snack import Snack
        if not self.pet.isVisible():
            self.toggle_visible()
        if self._snack is not None:
            self._snack.close()
        size = max(28, round(self.settings.size_px * 0.32))
        snack = Snack(size, self._over_him, lambda: self.pet.anchor().y())
        snack.eaten.connect(self._eat)
        snack.landed.connect(self._snack_landed)
        snack.gone.connect(lambda: setattr(self, "_snack", None))
        self._snack = snack
        if drop_on_him:
            a, s = self.pet.anchor(), self.pet.scale
            snack.move(a.x() + round(R.FACE_X * s) - size // 2, a.y() - round((R.CHAR_HEIGHT + 120) * s))
            snack.show()
            snack.drop()
        else:
            c = QCursor.pos()
            snack.move(c.x() - size // 2, c.y() - size // 2)
            snack.show()

    def _snack_landed(self, x: int) -> None:
        """It fell on the floor: he walks over and eats it."""
        self._go_for_snack()

    def _go_for_snack(self) -> None:
        snack = self._snack
        if snack is None or not snack.on_floor or self.life.state == "sulking":
            return
        if self.percher.active:
            self.percher.hop_down(then=self._go_for_snack)     # down from his perch first
            return
        if self.life.state == "asleep":
            self.life.wake(startled=False)
        a, s = self.pet.anchor(), self.pet.scale
        x = snack.centre().x()
        side = -1 if x > a.x() else 1                  # stand just beside it
        self.bubble.hide_now()
        self.walker.go_to(x + side * 60 * s, then=self._eat_if_close)

    def _eat_if_close(self) -> None:
        if self._snack is not None and self._over_him(self._snack.frameGeometry()):
            self._eat()

    def _eat(self) -> None:
        snack, self._snack = self._snack, None
        if snack is None:
            return
        snack.wobble()
        QTimer.singleShot(250, snack.close)
        self.walker.stop(face_front=False)
        if self.life.state == "asleep":
            self.life.wake(startled=False)
        if self.life.state == "sulking":
            self.life.unsulk(speak=False)
        self.bubble.hide_now()
        self.animator.express("eating", hold=1.7)
        self.animator.squish(0.6)
        result = self.hunger.feed()
        self.life.mood_event("fed_starving" if result == "starving" else "fed")
        mode, name = self.settings.get("mode"), self.memory.name or "friend"
        QTimer.singleShot(1800, lambda: self.say(pick(f"fed_{result}", mode, name=name), "love", hold=3.0))

    def check_hunger(self) -> bool:
        """From his life tick when he's free: a hint if he's peckish or hungry. True if he said one."""
        if not self.settings.get("hunger_on") or not self.hunger.hint_due():
            return False
        level = self.hunger.level
        self.hunger.hinted()
        if level == "hungry":
            self.life.mood_event("hungry")
        mode, name = self.settings.get("mode"), self.memory.name or "friend"
        self.say(pick(f"hunger_{level}", mode, name=name), "glum" if level == "hungry" else "thinking", hold=3.5)
        return True

    # ----- window awareness (v2) ------------------------------------------------
    APP_FACES = {"code": "excited", "terminal": "smug", "youtube": "excited", "video": "chill", "pdf": "thinking",
                 "music": None, "word": "content", "excel": "thinking", "slides": "content", "chat": "smug",
                 "game": "excited"}

    def _check_window(self) -> None:
        active = user_idle_seconds() < 60
        if not self.settings.get("window_aware"):
            if active:
                self.diary.active(3.0)
            self._step_back()
            return
        try:
            info = winwatch.foreground()
        except Exception:
            return
        if info is not None:
            self.diary.saw(info[0], winwatch.classify(*info), 3.0, active)
        elif active:
            self.diary.active(3.0)
        if info is None:
            if not self._stepped_aside:
                self.window_watch.update(time.monotonic(), None)
            return
        exe, title, full = info
        drifting = self._guard(exe, title)
        # Something fills the whole screen (a game, a fullscreen video): step aside.
        if full and self.settings.get("hide_fullscreen") and not self._snack and not drifting:
            if self.pet.isVisible() and not self.chaos.hiding:
                self._off_perch()
                self.peeker.cancel()
                self._off_wall()
                self.friend.cancel()
                self._stepped_aside = True
                self.walker.stop(face_front=False)
                self.bubble.hide_now()
                self.card.hide()
                self.chat.close_box()
                self.pet.hide()
                self.animator.stop()
        else:
            self._step_back()
        kind = self.window_watch.update(time.monotonic(), winwatch.classify(exe, title, full))
        if kind and not self._stepped_aside:
            self._react_to_app(kind)

    # ----- focus guard (v2) ------------------------------------------------------
    def _guard(self, exe: str, title: str) -> str | None:
        """Focusing, but on something distracting? He nags. Returns what it is."""
        from features.focusguard import distraction
        pomo = self.features.pomodoro
        if not (self.settings.get("focus_guard") and pomo.focusing) or self.meeting.active:
            self.guard.update(time.monotonic(), None)
            return None
        if self.chat.isVisible() or self.ai_pending or self._alerting or self.voice.busy:
            return self.guard.what                         # you're talking to him: the nagging can wait
        what = distraction(exe, title, self.settings.get("guard_extra") or [], self.settings.get("guard_allowed") or [])
        event = self.guard.update(time.monotonic(), what)
        mode, name = self.settings.get("mode"), self.memory.name or "friend"
        if event == "back":
            self.say(pick("guard_back", mode, name=name), "happy", hold=2.5)
        elif event == "nag":
            level = min(3, self.guard.level)
            self._step_back()                              # out he comes, even over a fullscreen video
            left = P.minutes_text(pomo.remaining(datetime.now()))
            self.say(pick(f"guard_nag_{level}", mode, name=name, what=what, left=left),
                     ("glum", "grumpy", "angry")[level - 1], hold=3.5)
            self.gesture(("shake", "shake big", "stomp, shake big")[level - 1])
        return what

    def _guard_report(self) -> str:
        """One line on how the session went, if you drifted off."""
        drifts = self.guard.drifts
        self.guard.reset()
        if not drifts:
            return ""
        times = {1: "once", 2: "twice"}.get(drifts, f"{drifts} times")
        return pick("guard_drifts", self.settings.get("mode"), name=self.memory.name or "friend", times=times)

    def _step_back(self) -> None:
        if self._stepped_aside:
            self._stepped_aside = False
            self.pet.show()
            self.animator.start()
            self._follow()

    def _react_to_app(self, kind: str) -> None:
        if (not self.pet.isVisible() or self.life.state != "awake" or self.life.busy()
                or self.quiet or user_idle_seconds() > 60):
            self.window_watch.not_now()                     # busy: try again in a moment
            return
        mode, name = self.settings.get("mode"), self.memory.name or "friend"
        self.say(pick(f"app_{kind}", mode, name=name), self.APP_FACES.get(kind), hold=3.0)
        if kind == "music":
            QTimer.singleShot(3200, lambda: not self.life.busy() and self.chaos.start("dance"))
        elif kind == "code":
            QTimer.singleShot(3400, lambda: not self.life.busy() and self.life.do_antic("tap_visor"))

    # ----- time of day (v2) ---------------------------------------------------
    def _check_daytime(self) -> None:
        """Morning hello, lunch reminder, late-night nagging. Only when you're at the
        PC (idle under a minute), he's free, and you're not in a focus session."""
        if not self.settings.get("time_of_day") or not self.pet.isVisible():
            return
        if (self.quiet or user_idle_seconds() > 60 or self.life.state != "awake"
                or self.life.busy()):
            return
        now = datetime.now()
        kind = self.daytime.due(now)
        if not kind:
            return
        self.daytime.done(kind, now)
        mode, name = self.settings.get("mode"), self.memory.name or "friend"
        if kind == "morning":
            self.say(pick("tod_morning", mode, name=name), "happy", hold=4.0)
            QTimer.singleShot(4500, lambda: not self.life.busy() and self.life.do_antic("stretch"))
            if self.settings.get("morning_briefing"):
                QTimer.singleShot(9500, self._morning_briefing)
        elif kind == "lunch":
            self.say(pick("tod_lunch", mode, name=name), "excited", hold=4.0)
            self.animator.hop(28)
        elif kind == "late":
            self.say(pick("tod_late", mode, name=name), "tired", hold=4.0)
        else:
            self.say(pick("tod_very_late", mode, name=name, time=now.strftime("%I:%M").lstrip("0")),
                     "tired", hold=5.0, lead="surprised")

    # ----- reminders ---------------------------------------------------------
    def _schedule_reminders(self) -> None:
        nxt = self.features.reminders.next_due()
        if nxt is None:
            self._reminder_timer.stop()
            return
        ms = (nxt - datetime.now()).total_seconds() * 1000
        self._reminder_timer.start(int(min(max(ms, 0), 60_000)))

    def _check_reminders(self, missed: bool = False) -> None:
        due = self.features.reminders.pop_due(datetime.now())
        if due:
            self._fire_reminders(due, missed)
        self._schedule_reminders()

    def _fire_reminders(self, items: list[dict], missed: bool) -> None:
        """He bounces, dings, gets bigger, and the bubble stays until clicked."""
        lines = [self.commands.productivity.fired_text(r, missed) for r in items[:1]]
        if len(items) > 1:
            lines.append("Also: " + "; ".join(r["text"] for r in items[1:]))
        self.card.hide()
        self.say("\n".join(lines), "excited", hold=60.0, lead="surprised", sticky=True, alert=True)
        self._alerting = True
        self.animator.set_grow(ALERT_GROW)
        self._follow()
        if self.settings.get("sounds"):
            sound.ding()
        self._alert_hops = 0
        self._alert_hop()
        self._alert_timer.start(ALERT_HOP_MS)

    def _alert_hop(self) -> None:
        self._alert_hops += 1
        if self._alert_hops > ALERT_HOPS:
            self._alert_timer.stop()            # keep the bubble up, stop bouncing
            return
        self.animator.hop(34)

    def _end_alert(self) -> None:
        if not self._alerting:
            return
        self._alerting = False
        self._alert_timer.stop()
        self.animator.set_grow(1.0)
        self.animator.express(self.animator.base_expression)
        QTimer.singleShot(300, self._follow)

    def _clicked(self) -> None:
        if self.catch.active:
            return                                       # the catch game already counted it
        if self.thief.carrying:
            self.walker.stop()
            self.thief.caught()                          # red-handed
            return
        if self.chaos.hiding:
            self.chaos.found()                           # hide and seek: you found him!
            return
        if self.peeker.active:
            self.peeker.spotted()                        # peekaboo: you spotted him
            return
        self.walker.stop()
        self.voice.end_conversation()
        if self.life.clicked():
            return                                        # woke him, unsulked him, or annoyed him
        if self.features.pomodoro.focusing:
            self.say(self.commands.focus.click_text())    # he stays seated, but answers
            return
        if random.random() < 0.35:                         # sometimes he just reacts, no words
            improv.perform(self.animator, improv.improvise(
                self.mind.traits, self.life.mood.level, style=random.choice(("playful", "jumpy", "sly", "curious"))))
            return
        self.say(pick("click", self.settings.get("mode")), random.choice((None, "happy", "smug", "content")),
                 hold=2.0, lead=random.choice(("surprised", "happy", "confused", None)))

    def open_chat(self) -> None:
        if self.catch.active:
            return
        self.life.attention()
        if not self.pet.isVisible():
            self.toggle_visible()
        self._follow()
        self.chat.open_box()

    def toggle_chat(self) -> None:
        if self.chat.isVisible() and self.chat.isActiveWindow():
            self.chat.close_box()
        else:
            self.open_chat()

    def _follow(self) -> None:
        """Keep the bubble and chat box next to Bofrot wherever he goes."""
        a = self.pet.anchor()
        s = self.pet.scale
        g = ALERT_GROW if self._alerting else 1.0
        head = QPoint(a.x() + round(R.FACE_X * s * g), a.y() + round(R.EYE_CY * s * g))
        self.bubble.point_at(self.pet.head_top(g), head, round(82 * s * g))
        chat_feet = a
        if self.badge.isVisible():
            self.badge.place(a, round(85 * s * g))
            if self.badge.below:
                chat_feet = QPoint(a.x(), a.y() + self.badge.height())   # chat box goes under the timer
        self.chat.follow(chat_feet, round(85 * s), round(R.CHAR_HEIGHT * s))
        self.text.offer.follow(a, round(85 * s * g),
                               [w.frameGeometry() for w in (self.bubble, self.badge) if w.isVisible()])
        self.card.follow(a, round(85 * s * g),
                         [w.frameGeometry() for w in (self.bubble, self.badge) if w.isVisible()])

    def _on_quit(self) -> None:
        self.text.close()
        self.thief.cancel()
        self.thief.put_back()
        self.media.stop()
        self.friend.cancel()
        self.catch.stop()
        self.thrower.cancel()
        self.peeker.cancel()
        self._off_wall()
        if self._note is not None:
            self._note.close()
        self.diary.flush()
        self.chaos.cancel()
        self._off_perch()
        if self._snack is not None:
            self._snack.close()                    # back from hiding before saving where he is
        # Qt has already closed the windows by now, but pos() is still valid.
        a = self.pet.anchor()
        self.settings.set("position", [a.x(), a.y()], save=False)
        self.settings.set("mood", round(self.life.mood.value, 1), save=False)
        self.settings.save()
        self.hotkeys.unregister_all()
        self.voice.shutdown()
        self.bubble.hide_now()
        self.card.hide()
        self.badge.hide()
        self.tray.hide()
