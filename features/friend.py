"""v2: Bofrot's friend. Every few hours Pip, a teal Bofrot, walks in from the edge of
the screen, they have a little chat, wave, and Pip walks off again.

Pip is a second pet window with its own animator and speech bubble, drawn from the
same artwork with the warm colours turned teal (recoloured once, when the art loads).
"""
from __future__ import annotations

import math
import random
import time
from typing import TYPE_CHECKING, Callable

import numpy as np
from PySide6.QtCore import QPoint, QTimer
from PySide6.QtGui import QGuiApplication, QImage

from brain.lines import pick
from character.animator import Animator
from character.rig import Pose
from character.renderer import BofrotRenderer
from ui.bubble import SpeechBubble
from ui.pet_window import PetWindow

if TYPE_CHECKING:
    from app import BofrotApp

NAME = "Pip"
HUE = 172.0                       # teal
GAP_HOURS = (3.0, 6.0)            # between visits
WALK_SPEED = 150.0                # design units per second
MAX_WALK_S = 4.0                  # longest walk in or out
STEP_TIME = 0.15
CYCLE = ("walk1", "walk2", "walk1", "walk3")
LINE_GAP_MS = 3400                # between lines when they can't talk out loud
ANSWER_GAP_MS = 350               # and when they can: a breath

# Little chats: (who, line). "B" is Bofrot, "P" is Pip. {name} is you.
CHATS = (
    (("P", "Hey Bofrot! Just passing through."), ("B", "Pip! Hi! Want to see my desktop?"),
     ("P", "Ooh, nice icons. Very... organised."), ("B", "Thanks! {name} keeps it tidy. Mostly.")),
    (("P", "Bofrot! Guess what I ate today?"), ("B", "A bofrot?"), ("P", "THREE bofrots!"),
     ("B", "Not fair! {name}, I'm hungry too!")),
    (("P", "How's your human treating you?"), ("B", "{name}? The best! Lots of clicks."),
     ("P", "Mine keeps forgetting to feed me."), ("B", "Oh no! Come back any time for snacks.")),
    (("P", "Did you hear? There's a new update coming."), ("B", "An update? Will it hurt?"),
     ("P", "Only a little restart."), ("B", "Phew. I'll hold my breath. Do I breathe?")),
    (("P", "Race you to the other side of the screen!"), ("B", "Not now, I'm on duty."),
     ("P", "Duty? You were napping."), ("B", "Resting my eyes. Very important work.")),
    (("P", "Your antenna looks shiny today."), ("B", "I polished it! Thanks, Pip."),
     ("P", "Mine picks up radio stations sometimes."), ("B", "Ooh! Play some music!")),
    (("P", "Hi {name}! Bofrot talks about you a lot."), ("B", "Pip! Shh! That's a secret!"),
     ("P", "All good things, I promise."), ("B", "...Mostly good things.")),
    (("P", "I saw a cursor this big on my screen."), ("B", "No way. Bigger than me?"),
     ("P", "Okay, maybe a normal cursor."), ("B", "Classic Pip.")),
)


def recolor(hue: float = HUE):
    """A function turning Bofrot's warm colours (orange trim, cream body) to `hue`."""
    def run(img: QImage) -> QImage:
        img = img.convertToFormat(QImage.Format.Format_ARGB32)
        w, h = img.width(), img.height()
        buf = np.frombuffer(img.constBits(), dtype=np.uint8, count=img.sizeInBytes()).reshape(h, img.bytesPerLine())
        px = buf[:, :w * 4].reshape(h, w, 4).astype(np.float32) / 255.0     # B, G, R, A
        b, g, r, a = px[..., 0], px[..., 1], px[..., 2], px[..., 3]
        mx, mn = np.maximum(np.maximum(r, g), b), np.minimum(np.minimum(r, g), b)
        delta = mx - mn
        sat = np.where(mx > 0, delta / np.maximum(mx, 1e-6), 0)
        hue_now = np.zeros_like(mx)
        nz = delta > 1e-6
        rc = np.where(nz & (mx == r), ((g - b) / np.maximum(delta, 1e-6)) % 6, 0)
        gc = np.where(nz & (mx == g) & (mx != r), (b - r) / np.maximum(delta, 1e-6) + 2, 0)
        bc = np.where(nz & (mx == b) & (mx != r) & (mx != g), (r - g) / np.maximum(delta, 1e-6) + 4, 0)
        hue_now = (rc + gc + bc) * 60.0
        warm = nz & ((hue_now < 60) | (hue_now > 340)) & (mx > 0.25) & (a > 0)
        # Pastel body (low saturation) gets a little more colour so the difference shows.
        new_s = np.where(sat < 0.2, np.minimum(1.0, sat * 2.2 + 0.05), sat)
        hh = np.full_like(mx, hue / 60.0)
        c = mx * new_s
        x = c * (1 - np.abs(hh % 2 - 1))
        m = mx - c
        sector = int(hh.flat[0]) % 6 if hh.size else 0
        r1, g1, b1 = {0: (c, x, 0 * c), 1: (x, c, 0 * c), 2: (0 * c, c, x),
                      3: (0 * c, x, c), 4: (x, 0 * c, c), 5: (c, 0 * c, x)}[sector]
        out = px.copy()
        out[..., 2] = np.where(warm, r1 + m, r)
        out[..., 1] = np.where(warm, g1 + m, g)
        out[..., 0] = np.where(warm, b1 + m, b)
        data = (np.clip(out, 0, 1) * 255 + 0.5).astype(np.uint8)
        res = QImage(data.tobytes(), w, h, w * 4, QImage.Format.Format_ARGB32)
        return res.copy()                                   # own the pixels
    return run


_RENDERER: BofrotRenderer | None = None


def _renderer() -> BofrotRenderer:
    """Pip's recoloured art, made once (about half a second) and kept for later visits."""
    global _RENDERER
    if _RENDERER is None:
        _RENDERER = BofrotRenderer(recolor())
    return _RENDERER


def next_gap(rng: random.Random) -> float:
    return rng.uniform(*GAP_HOURS) * 3600


class Visitor:
    """Pip's window, animator and speech bubble."""

    def __init__(self, size_px: int, *, reduce_motion: bool = False) -> None:
        # Recolouring every clip frame up front takes seconds: Pip's are done as they're first shown.
        self.pet = PetWindow(size_px, renderer=_renderer(), preload=False)
        self.pet.setWindowTitle(NAME)
        self.a = Animator(self.pet.anchor, lambda: self.pet.scale)
        self.pet.pose = self.a.pose
        self.pet.effects = self.a.effects
        self.pet.clock = self.a.now
        self.a.frame.connect(lambda: self.pet.show_frame(self.a.cache_key))
        self.bubble = SpeechBubble()
        self.pet.geometry_moved.connect(self._follow)
        if reduce_motion:
            self.apply_reduce_motion(True)

    def apply_reduce_motion(self, on: bool) -> None:
        self.a.set_reduce_motion(on)
        self.bubble.reduce_motion = on
        self.pet.pose = Pose() if on else self.a.pose
        self.pet.effects = None if on else self.a.effects
        self.pet.show_frame(("still",) if on else self.a.cache_key)
        if not on and self.pet.isVisible():
            self.a.start()

    def _follow(self) -> None:
        from character import rig as R
        a, s = self.pet.anchor(), self.pet.scale
        head = QPoint(a.x() + round(R.FACE_X * s), a.y() + round(R.EYE_CY * s))
        self.bubble.point_at(self.pet.head_top(), head, round(82 * s))

    def say(self, text: str, seconds: float = 0.0) -> None:
        self._follow()
        self.bubble.say(text, seconds=seconds)
        self.a.express("talking", hold=seconds or max(1.5, len(text) / 18), then="happy")

    def close(self) -> None:
        self.a.stop()
        self.bubble.hide_now()
        self.bubble.close()
        self.pet.close()


class Friend:
    def __init__(self, app: "BofrotApp") -> None:
        self.app = app
        self.rng = random.Random()
        self.v: Visitor | None = None
        self._timer = QTimer()
        self._timer.timeout.connect(self._tick)
        self._phase = ""
        self._x = 0.0
        self._target = 0.0
        self._walk_t = 0.0
        self._last = 0.0
        self._script: list[tuple[str, str]] = []
        self._serial = 0

    @property
    def active(self) -> bool:
        return self.v is not None

    # ----- scheduling ----------------------------------------------------------------------
    def due(self, now: float) -> bool:
        nxt = self.app.settings.get("friend_next_at")
        if not nxt:
            self.app.settings.set("friend_next_at", now + next_gap(self.rng) / 2)   # first visit sooner
            return False
        return now >= float(nxt)

    # ----- the visit -----------------------------------------------------------------------
    def visit(self) -> bool:
        if self.v is not None:
            return False
        app = self.app
        self.app.settings.set("friend_next_at", time.time() + next_gap(self.rng))
        me = app.pet.anchor()
        s = app.pet.scale
        area = (QGuiApplication.screenAt(me) or QGuiApplication.primaryScreen()).availableGeometry()
        gap = 210 * s
        # Pip comes from whichever side has room to stand next to him.
        side = 1 if me.x() + gap + 110 * s < area.right() else -1
        if side == 1 and me.x() - gap - 110 * s > area.left() and self.rng.random() < 0.5:
            side = -1
        self.v = Visitor(app.settings.size_px, reduce_motion=bool(app.settings.get("reduce_motion")))
        self.v.pet.clicked.connect(self.poked)
        self.v.pet.pressed.connect(lambda: self.v is not None and self.v.a.squish(0.7))
        start_x = area.right() + 120 * s if side == 1 else area.left() - 120 * s
        self._x, self._target = start_x, me.x() + side * gap
        self._y = me.y()
        self._side = side
        self._place()
        self.v.pet.show()
        self.v.a.start()
        self.v.a.set_facing(-side)
        app.walker.stop()
        app.animator.set_facing(side)                       # Bofrot turns to look
        app.animator.express("surprised", hold=0.8, then="happy")
        self._phase = "in"
        self._dist = abs(self._target - self._x)
        self._last = time.monotonic()
        self._walk_t = 0.0
        self._timer.start(16)
        app.diary.note("friend")
        return True

    def _place(self) -> None:
        self.v.pet.move_anchor_to(QPoint(round(self._x), round(self._y)))

    def _tick(self) -> None:
        if self.v is None:
            self._timer.stop()
            return
        now = time.monotonic()
        dt = min(0.05, now - self._last)
        self._last = now
        if self._phase not in ("in", "out"):
            return
        # Never more than ~4 s to cross: from far away Pip hurries (a run, really).
        speed = max(WALK_SPEED * self.v.pet.scale, self._dist / MAX_WALK_S)
        px = speed * dt
        d = self._target - self._x
        if abs(d) <= px:
            self._x = self._target
            self._place()
            self.v.a.end_walk()
            if self._phase == "in":
                self._arrived()
            else:
                self._gone()
            return
        self._x += math.copysign(px, d)
        self._place()
        self._walk_t += dt
        n = int(self._walk_t / STEP_TIME)
        phase = (self._walk_t % STEP_TIME) / STEP_TIME
        self.v.a.walk(CYCLE[n % len(CYCLE)], 2.6 * abs(math.sin(math.pi * (n + phase) / 2)),
                      math.copysign(3.0, d))

    def _arrived(self) -> None:
        self._phase = "chat"
        self._timer.stop()
        self.v.a.set_facing(-self._side)
        self.v.a.hop(20)
        name = self.app.memory.name or "friend"
        chat = self.rng.choice(CHATS)
        self._script = [(who, line.format(name=name)) for who, line in chat]
        self._serial += 1
        self._next_line(self._serial)

    def _next_line(self, serial: int) -> None:
        if self.v is None or serial != self._serial:
            return
        if not self._script:
            self._goodbye()
            return
        voice = self.app.voice
        if voice.busy:                                      # you're talking: they wait
            QTimer.singleShot(400, lambda: self._next_line(serial))
            return
        who, line = self._script.pop(0)
        out_loud = voice.enabled and not self.app.meeting.active
        if who == "P":
            self._pip_says(line, lambda: self._next_line(serial))
            return
        self.app.animator.set_facing(self._side)
        self.app.say(line, "happy", hold=2.6, then=(lambda: self._next_line(serial)) if out_loud else None,
                     then_ms=ANSWER_GAP_MS)
        if not out_loud:
            QTimer.singleShot(LINE_GAP_MS, lambda: self._next_line(serial))

    def _pip_says(self, line: str, then: Callable[[], None]) -> None:
        """Out loud in Pip's own voice if possible, with the words along with it."""
        v = self.v

        def started(seconds: float) -> None:
            if v is self.v:
                v.say(line, seconds)

        if not self.app.voice.friend_says(line, started, lambda: QTimer.singleShot(ANSWER_GAP_MS, then)):
            v.say(line)
            QTimer.singleShot(LINE_GAP_MS, then)

    def _goodbye(self) -> None:
        mode, name = self.app.settings.get("mode"), self.app.memory.name or "friend"
        serial = self._serial
        self._pip_says(pick("friend_bye", mode, name=name), lambda: serial == self._serial and self._leave())
        self.app.animator.express("happy", hold=2.0)
        self.app.life.do_antic("wave")

    def _leave(self) -> None:
        if self.v is None:
            return
        self.v.bubble.dismiss()
        me = self.app.pet.anchor()
        area = (QGuiApplication.screenAt(me) or QGuiApplication.primaryScreen()).availableGeometry()
        s = self.v.pet.scale
        self._target = area.right() + 140 * s if self._side == 1 else area.left() - 140 * s
        self.v.a.set_facing(self._side)
        self._phase = "out"
        self._dist = abs(self._target - self._x)
        self._last = time.monotonic()
        self._timer.start(16)

    def _gone(self) -> None:
        self._timer.stop()
        self.cancel()
        self.app.animator.set_facing(1)

    def poked(self) -> None:
        """You clicked Pip."""
        if self.v is not None:
            mode, name = self.app.settings.get("mode"), self.app.memory.name or "friend"
            self._pip_says(pick("friend_poked", mode, name=name), lambda: None)

    def cancel(self) -> None:
        self._serial += 1
        self._timer.stop()
        self._phase = ""
        if self.v is not None:
            v, self.v = self.v, None
            v.close()
