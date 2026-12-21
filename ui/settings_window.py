"""The Settings window: everything you can change about Bofrot, in one place.

Changes apply straight away (and are saved); there is no OK/Cancel.
"""
from __future__ import annotations

import sys
from datetime import datetime
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
                               QPushButton, QScrollArea, QSpinBox, QTabWidget, QVBoxLayout, QWidget)
from data.computer import words

from brain.reply import Reply
from brain.text_cmds import LANGUAGES
from brain import shared
from brain.secrets import mask, unprotect
from data.settings import SIZES
from features import startup
from features.focusguard import tidy_name
from features.nudges import KINDS, MAX_MINUTES, MIN_MINUTES

if TYPE_CHECKING:
    from app import BofrotApp


def _note(text: str) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    label.setStyleSheet("color: #666;")
    return label


def _scrolling(page: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QScrollArea.Shape.NoFrame)
    area.setWidget(page)
    area.setMinimumWidth(page.minimumSizeHint().width() + area.verticalScrollBar().sizeHint().width())
    return area


class SettingsWindow(QDialog):
    def __init__(self, app: "BofrotApp") -> None:
        super().__init__(None)
        self.app = app
        self.setWindowTitle("Bofrot settings")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.setMinimumWidth(440)

        title = QLabel("Bofrot settings")
        f = QFont("Segoe UI", 12)
        f.setWeight(QFont.Weight.Bold)
        title.setFont(f)

        tabs = QTabWidget()
        tabs.addTab(_scrolling(self._general()), "General")      # taller than a small laptop screen
        tabs.addTab(self._nudges(), "Breaks")
        tabs.addTab(self._voice(), "Voice")
        tabs.addTab(self._helpers(), "Helpers")
        tabs.addTab(self._brain(), "AI brain")
        if sys.platform == "darwin":
            tabs.addTab(self._mac(), "Mac")

        close = QPushButton("Close")
        close.setDefault(True)
        close.clicked.connect(self.close)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(close)

        lay = QVBoxLayout(self)
        lay.addWidget(title)
        lay.addWidget(tabs)
        lay.addLayout(buttons)
        room = self.screen().availableGeometry()
        wide = max(620, tabs.widget(0).widget().minimumSizeHint().width() + 70)
        self.resize(min(wide, room.width() - 40), min(600, room.height() - 60))

    # ----- tabs -------------------------------------------------------------------
    def _general(self) -> QWidget:
        s = self.app.settings
        w = QWidget()
        form = QFormLayout(w)

        size = QComboBox()
        for key in SIZES:
            size.addItem(key.capitalize(), key)
        size.setCurrentIndex(max(0, size.findData(s.get("size"))))
        size.currentIndexChanged.connect(lambda _i: self.app.set_size(size.currentData()))
        form.addRow("Size:", size)

        mode = QComboBox()
        mode.addItem("Chill: calm and encouraging", "chill")
        mode.addItem("Sass: cheeky, with playful roasts", "sass")
        mode.setCurrentIndex(max(0, mode.findData(s.get("mode"))))
        mode.currentIndexChanged.connect(lambda _i: self.app.switch_mode(mode.currentData()))
        form.addRow("Tone:", mode)

        sounds = QCheckBox("Ding for reminders, timers and warnings")
        sounds.setChecked(bool(s.get("sounds")))
        sounds.toggled.connect(lambda on: s.set("sounds", on))
        form.addRow("Sounds:", sounds)

        reduce_motion = QCheckBox("Use static poses and skip bubble typing and fades")
        reduce_motion.setToolTip("Bofrot and Pip can still move around the screen.")
        reduce_motion.setChecked(bool(s.get("reduce_motion")))
        reduce_motion.toggled.connect(self.app.apply_reduce_motion)
        form.addRow("Reduce motion:", reduce_motion)

        walk = QCheckBox("Walk around and play along the bottom of the screen")
        walk.setChecked(bool(s.get("walk_around")))

        def toggle_walk(on: bool) -> None:
            s.set("walk_around", on)
            if not on:
                self.app.walker.stop()
        walk.toggled.connect(toggle_walk)
        form.addRow("Walking:", walk)

        tod = QCheckBox("Morning hello, lunch reminder, and telling me to sleep late at night")
        tod.setChecked(bool(s.get("time_of_day")))
        tod.toggled.connect(lambda on: s.set("time_of_day", on))
        form.addRow("Time of day:", tod)

        unplug = QCheckBox("Shout when the charger is pulled out, and save power on battery")
        unplug.setChecked(bool(s.get("unplugged_mode")))

        def toggle_unplug(on: bool) -> None:
            s.set("unplugged_mode", on)
            self.app._apply_power_saving()
        unplug.toggled.connect(toggle_unplug)
        form.addRow("Unplugged:", unplug)

        pranks = QCheckBox("Little pranks: sneaks up on the pointer, knocks on the glass, fakes a nap")
        pranks.setChecked(bool(s.get("mischief")))
        pranks.toggled.connect(lambda on: s.set("mischief", on))
        form.addRow("", pranks)
        moves = QCheckBox("...and really move desktop icons (he puts them back)")
        moves.setChecked(bool(s.get("move_icons")))
        moves.toggled.connect(lambda on: s.set("move_icons", on))
        form.addRow("", moves)

        chaos = QCheckBox("Chaos mode: random silliness (dancing, fake errors, hide and seek)")
        chaos.setChecked(bool(s.get("chaos_mode")))
        chaos.toggled.connect(lambda on: s.set("chaos_mode", on))
        form.addRow("Chaos:", chaos)

        hungry = QCheckBox("Gets hungry and asks for a bofrot (right-click > Feed him a bofrot)")
        hungry.setChecked(bool(s.get("hunger_on")))
        hungry.toggled.connect(lambda on: s.set("hunger_on", on))
        form.addRow("Hunger:", hungry)

        aware = QCheckBox("React to the app I'm using (coding, YouTube, PDFs, games...)")
        aware.setChecked(bool(s.get("window_aware")))
        aware.toggled.connect(lambda on: s.set("window_aware", on))
        form.addRow("Apps:", aware)
        full = QCheckBox("Step aside while a game or video fills the screen")
        full.setChecked(bool(s.get("hide_fullscreen")))
        full.toggled.connect(lambda on: s.set("hide_fullscreen", on))
        form.addRow("", full)
        perch = QCheckBox("Sit on top of the window I'm using now and then")
        perch.setChecked(bool(s.get("perch")))

        def toggle_perch(on: bool) -> None:
            s.set("perch", on)
            if not on:
                self.app.percher.hop_down()
        perch.toggled.connect(toggle_perch)
        form.addRow("Perching:", perch)
        peek = QCheckBox("Hide behind my window now and then and peek out")
        peek.setChecked(bool(s.get("peek")))
        peek.toggled.connect(lambda on: s.set("peek", on))
        form.addRow("Peekaboo:", peek)
        climb = QCheckBox("Climb the screen edges and hang from the top now and then")
        climb.setChecked(bool(s.get("climb")))
        climb.toggled.connect(lambda on: s.set("climb", on))
        form.addRow("Climbing:", climb)

        diary = QCheckBox("Write a diary entry about the day each evening")
        diary.setChecked(bool(s.get("diary")))
        diary.toggled.connect(lambda on: s.set("diary", on))
        form.addRow("Diary:", diary)

        levels = QCheckBox("Level up from focus sessions and tasks, and unlock tricks")
        levels.setChecked(bool(s.get("streaks_on")))
        levels.toggled.connect(lambda on: s.set("streaks_on", on))
        form.addRow("Streaks:", levels)

        pc = QCheckBox("React to my PC (waking from sleep, Wi-Fi, USB drives, downloads, volume...)")
        pc.setChecked(bool(s.get("pc_reactions")))
        pc.toggled.connect(lambda on: s.set("pc_reactions", on))
        form.addRow("My PC:", pc)

        notes = QCheckBox("Leave me a sticky note when I come back after a while")
        notes.setChecked(bool(s.get("away_notes")))
        notes.toggled.connect(lambda on: s.set("away_notes", on))
        form.addRow("Notes:", notes)

        tidy_box = QCheckBox("Offer to tidy my desktop when it's messy (he always asks first)")
        tidy_box.setChecked(bool(s.get("tidy_offers")))
        tidy_box.toggled.connect(lambda on: s.set("tidy_offers", on))
        form.addRow("Desktop:", tidy_box)

        mm = QCheckBox("Meeting mode: go quiet while I'm on a call (another app using the mic)")
        mm.setChecked(bool(s.get("meeting_mode")))
        mm.toggled.connect(lambda on: s.set("meeting_mode", on))
        form.addRow("Calls:", mm)

        gn = QCheckBox("Git nag: remind me if I haven't committed in 2 hours")
        gn.setChecked(bool(s.get("git_nag")))
        gn.toggled.connect(lambda on: s.set("git_nag", on))
        form.addRow("Coding:", gn)

        fs = QCheckBox("Weekly focus score on Mondays (roasted in sass mode)")
        fs.setChecked(bool(s.get("focus_report")))
        fs.toggled.connect(lambda on: s.set("focus_report", on))
        form.addRow("Focus:", fs)

        mb = QCheckBox("Morning briefing: after good morning, tell me what's on today")
        mb.setChecked(bool(s.get("morning_briefing")))
        mb.toggled.connect(lambda on: s.set("morning_briefing", on))
        form.addRow("Mornings:", mb)

        md = QCheckBox("Dance while music is playing")
        md.setChecked(bool(s.get("music_dance")))
        md.toggled.connect(lambda on: s.set("music_dance", on))
        form.addRow("Music:", md)

        fr = QCheckBox("His friend Pip drops by for a chat every few hours")
        fr.setChecked(bool(s.get("friend_visits")))
        fr.toggled.connect(lambda on: s.set("friend_visits", on))
        form.addRow("Friends:", fr)

        wx = QCheckBox("Weather mood: sweat when it's hot, shiver when it's cold")
        wx.setChecked(bool(s.get("weather_mood")))
        wx.toggled.connect(lambda on: s.set("weather_mood", on))
        form.addRow("Weather:", wx)
        place = s.get("weather_place")
        form.addRow("", _note(f"City: {place['name']}. Say \"my city is ...\" to change it."
                              if isinstance(place, dict) else
                              "Tell him \"my city is ...\" first. Only the city (then its rounded coordinates) "
                              "is sent, to Open-Meteo."))
        form.addRow("", _note("He only looks at the name and title of the window in front. "
                              "It never leaves your PC."))

        start = QCheckBox(words("Start Bofrot when I sign in to Windows"))
        start.setChecked(startup.enabled())
        self._start_note = _note("")

        def toggle_start(on: bool) -> None:
            if not startup.set_enabled(on):
                self._start_note.setText(words("Windows didn't allow that. Try again, or add him to Startup yourself."))
                start.blockSignals(True)
                start.setChecked(startup.enabled())
                start.blockSignals(False)
            else:
                self._start_note.setText("")
        start.toggled.connect(toggle_start)
        form.addRow("Startup:", start)
        form.addRow("", self._start_note)
        return w

    def _nudges(self) -> QWidget:
        nudges = self.app.features.nudges
        w = QWidget()
        form = QFormLayout(w)
        labels = {"water": "Drink water", "stretch": "Stretch"}
        for kind in KINDS:
            on = QCheckBox("every")
            on.setChecked(nudges.enabled(kind))
            mins = QSpinBox()
            mins.setRange(MIN_MINUTES, MAX_MINUTES)
            mins.setSingleStep(5)
            mins.setSuffix(" min")
            mins.setValue(abs(nudges.config.get(kind, 60)) or 60)
            mins.setEnabled(on.isChecked())

            def changed(_=None, kind=kind, on=on, mins=mins) -> None:
                now = datetime.now()
                mins.setEnabled(on.isChecked())
                if on.isChecked():
                    nudges.set_interval(kind, mins.value(), now)
                else:
                    nudges.disable(kind)
            on.toggled.connect(changed)
            mins.editingFinished.connect(changed)
            row = QHBoxLayout()
            row.addWidget(on)
            row.addWidget(mins)
            row.addStretch(1)
            form.addRow(f"{labels[kind]}:", row)
        form.addRow("", _note("He waits while you're away from the PC and during focus sessions."))
        return w

    def _voice(self) -> QWidget:
        app, s = self.app, self.app.settings
        voice = app.voice
        w = QWidget()
        form = QFormLayout(w)

        speak = QCheckBox("Read everything he says out loud")
        speak.setChecked(bool(s.get("voice_out")))
        speak.setEnabled(voice.speaker.available)
        speak.toggled.connect(lambda on: voice.do(Reply("", None, "voice:on" if on else "voice:off")))
        form.addRow("Speak:", speak)

        which = QComboBox()

        def fill(voices) -> None:
            try:
                which.blockSignals(True)
            except RuntimeError:                   # this window was closed and deleted
                return
            which.clear()
            for v in voices:
                which.addItem(v.name, v.id)
            which.setCurrentIndex(max(0, which.findData(s.get("voice_id"))))
            which.setEnabled(bool(voices))
            which.blockSignals(False)
        fill(voice.speaker.voices)
        if not voice.speaker.voices:
            which.addItem("Loading voices…")
            voice.speaker.ready.connect(fill)     # Windows lists them a moment after start
        which.currentIndexChanged.connect(
            lambda _i: which.currentData() and voice.set_voice(which.currentData()))
        form.addRow("Voice:", which)

        from voice.controller import RATES
        rate = QComboBox()
        for label, value in RATES.items():
            rate.addItem(label, value)
        current = s.get("voice_rate") or 0
        rate.setCurrentIndex(min(range(rate.count()), key=lambda i: abs(rate.itemData(i) - current)))
        rate.currentIndexChanged.connect(lambda _i: voice.set_rate(rate.currentData()))
        form.addRow("Speed:", rate)

        robot = QCheckBox("Cute robot voice (small and high)")
        robot.setChecked(bool(s.get("robot_voice")))
        robot.toggled.connect(voice.set_robot)
        form.addRow("Robot voice:", robot)

        wake = QCheckBox("Listen for “Hey Bofrot”")
        wake.setChecked(bool(s.get("wake_word")))
        wake.toggled.connect(voice.set_wake)
        form.addRow("Wake word:", wake)
        learn = QPushButton("Teach him how you say it")
        learn.clicked.connect(lambda: app.act(Reply("", "listening", "wake:learn", line="wake_learn")))
        form.addRow("", learn)

        convo = QCheckBox("Keep listening after he answers")
        convo.setChecked(bool(s.get("conversation")))
        convo.toggled.connect(lambda on: voice.do(Reply("", None, "convo:on" if on else "convo:off")))
        form.addRow("Conversation:", convo)
        draft = QCheckBox("Put what I say in the chat box to edit before sending")
        draft.setChecked(bool(s.get("voice_draft_only")))
        draft.toggled.connect(lambda on: s.set("voice_draft_only", on))
        form.addRow("Review voice:", draft)
        if sys.platform == "darwin":
            self._offline_speech(form, wake, learn, convo)
        form.addRow("", _note(words("Hold Ctrl+Space to talk to him any time.")))
        return w

    def _offline_speech(self, form, wake, learn, convo) -> None:
        from mac.whisper_local import decoder_available

        voice = self.app.voice
        installed = decoder_available()
        if not installed and not voice.offline_voice:
            return
        # An already-enabled offline preference must stay fail closed, but can always be turned off.
        local_voice = QCheckBox("Use on-device dictation only (Apple Silicon)")
        local_voice.setChecked(voice.offline_voice)
        offline_note = ("When on, Bofrot uses only the offline model for the chat mic or push-to-talk. "
                        "Wake word and hands-free follow-ups pause. Your AI chat setting is unchanged." if installed else
                        "The offline speech decoder is unavailable in this build. No audio will be sent online "
                        "unless you turn Offline voice off.")
        voice_note = _note(offline_note)

        def refresh() -> None:
            local_voice.setEnabled(installed or voice.offline_voice)
            for widget in (wake, learn, convo):
                widget.setEnabled(not voice.offline_voice)

        def set_local_voice(on: bool) -> None:
            if not voice.set_offline_voice(on):
                local_voice.blockSignals(True)
                local_voice.setChecked(voice.offline_voice)
                local_voice.blockSignals(False)
                voice_note.setText("Finish or cancel the current dictation before changing this setting.")
            else:
                voice_note.setText(offline_note)
            refresh()

        local_voice.toggled.connect(set_local_voice)
        refresh()
        form.addRow("Offline voice:", local_voice)
        form.addRow("", voice_note)
        if installed:
            offline = QPushButton("Offline speech model…")
            offline.clicked.connect(self._open_offline_model)
            form.addRow("On-device:", offline)

    def _open_offline_model(self) -> None:
        from mac.speech_model_dialog import SpeechModelDialog
        from mac.whisper_local import decoder_available, default_model_dir
        if not decoder_available():
            return
        if getattr(self, "_model_dialog", None) is None:
            self._model_dialog = SpeechModelDialog(default_model_dir(), parent=self)
        self._model_dialog.show()

    def _helpers(self) -> QWidget:
        s = self.app.settings
        w = QWidget()
        form = QFormLayout(w)

        def box(label: str, text: str, key: str) -> None:
            b = QCheckBox(text)
            b.setChecked(bool(s.get(key)))
            b.toggled.connect(lambda on: s.set(key, on))
            form.addRow(label, b)

        box("Focus guard:", "Nag me if I drift off during a focus session", "focus_guard")
        for key, label, hint in (("guard_extra", "Also nag about:", "e.g. whatsapp, discord"),
                                 ("guard_allowed", "These are fine:", "e.g. youtube")):
            line = QLineEdit(", ".join(s.get(key) or []))
            line.setPlaceholderText(hint)
            line.editingFinished.connect(lambda k=key, e=line: s.set(
                k, sorted({tidy_name(p) for p in e.text().split(",") if p.strip()})))
            form.addRow(label, line)
        form.addRow("", _note("He never closes or blocks anything. It only works while \"React to the app I'm "
                              "using\" is on (General tab)."))
        box("Clipboard:", "Offer to help when I copy a long text", "clipboard_helper")
        box("Code buddy:", "Offer to explain Python errors I copy", "code_buddy")
        form.addRow("", _note("These two look at what you copy, so they're off until you switch them on. Nothing is "
                              "sent to the AI until you click, and passwords and keys are left alone."))
        lang = QComboBox()
        lang.addItems([x.title() for x in LANGUAGES])
        lang.setCurrentText(str(s.get("translate_to") or "English"))
        lang.currentTextChanged.connect(lambda t: s.set("translate_to", t))
        form.addRow("Translate to:", lang)
        form.addRow("", _note("Highlight text in any app, then tell him: read this, translate this to French, "
                              "summarise this, explain this, or save this."))
        return w

    def _mac(self) -> QWidget:
        """Extra Mac permissions: each one asked for only when you tick it."""
        from mac import access
        s = self.app.settings
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addWidget(_note("He works without these. Each one makes macOS ask you, and you can take it back any time "
                            "in System Settings > Privacy & Security."))

        def option(text: str, note: str, key: str, granted, attr: str) -> None:
            box = QCheckBox(text)
            box.setChecked(bool(s.get(key)))
            status = _note("")

            def show() -> None:
                if box.isChecked() and not granted(False):
                    status.setText("Waiting for macOS: switch Bofrot on in the window that opened, then come back.")
                else:
                    status.setText(note)

            def toggled(on: bool) -> None:
                s.set(key, on)
                setattr(access, attr, on)
                if on:
                    granted(True)
                show()
            box.toggled.connect(toggled)
            show()
            lay.addWidget(box)
            lay.addWidget(status)
            lay.addSpacing(6)

        option("Let him use the keyboard and windows (Accessibility)",
               "\"Read this\" copies what you've highlighted, and \"maximise Chrome\" works.", "mac_keys", access.keys_ok, "KEYS")
        option("Let him see window titles (Screen Recording)",
               "He knows it's YouTube, not just Chrome. Titles stay on this Mac. He never records the screen.",
               "mac_titles", access.titles_ok, "TITLES")
        lay.addStretch(1)
        return w

    def _brain(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        key = unprotect(self.app.settings.get("ai_key") or "")
        self._brain_status = QLabel("Using Bofrot's free brain." if shared.using_shared(self.app.settings) else
                                    f"Using your own key ({mask(key)})." if key else
                                    "No AI brain yet: he uses his built-in commands.")
        self._brain_status.setWordWrap(True)
        setup = QPushButton("Set up the AI brain…")
        setup.clicked.connect(self.app.open_ai_settings)
        lay.addWidget(_note("With a brain, anything he doesn't have a command for goes to an AI model, "
                            "so you can chat about anything. Use Bofrot's free one, or your own key."))
        lay.addWidget(self._brain_status)
        row = QHBoxLayout()
        row.addWidget(setup)
        row.addStretch(1)
        lay.addLayout(row)

        s, mind = self.app.settings, self.app.mind
        lay.addSpacing(8)
        lay.addWidget(QLabel("Who he is, in your words:"))
        persona = QLineEdit(mind.persona)
        persona.setPlaceholderText("e.g. a dramatic little butler who thinks he runs the place")
        persona.setMaxLength(400)

        def become() -> None:
            if persona.text().strip() != mind.persona:
                mind.become(persona.text())
                self.app.spirit.persona_changed()
        persona.editingFinished.connect(become)
        lay.addWidget(persona)
        lay.addWidget(_note("Or just tell him: \"talk like a pirate from now on\". Leave it empty and he's himself."))

        free = QCheckBox("Let him think for himself: his own lines, thoughts and ideas")
        free.setChecked(bool(s.get("free_will")))
        free.toggled.connect(lambda on: s.set("free_will", on))
        lay.addWidget(free)
        sees = QCheckBox("...and let those thoughts know what kind of app I'm in (sent to the AI)")
        sees.setChecked(bool(s.get("free_will_sees_app")))
        sees.toggled.connect(lambda on: s.set("free_will_sees_app", on))
        lay.addWidget(sees)

        facts = QPushButton("Forget what he knows about me")
        knows = QLabel()

        def count() -> None:
            n = len(mind.facts)
            knows.setText(f"He remembers {n} thing{'s' if n != 1 else ''} about you." if n
                          else "He hasn't learned anything about you yet.")
            facts.setEnabled(n > 0)
        facts.clicked.connect(lambda: (mind.forget_all(), count()))
        count()
        lay.addWidget(knows)
        row2 = QHBoxLayout()
        row2.addWidget(facts)
        row2.addStretch(1)
        lay.addLayout(row2)
        lay.addStretch(1)
        return w
