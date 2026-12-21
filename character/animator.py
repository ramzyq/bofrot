"""Bofrot's frame loop: turns time, the cursor and his movement into a Pose.

Each frame layers, in order:
  breathing (never stops) -> expression pose (springs toward each
  expression's targets) -> scripted timelines (hop, ...) -> physics springs
  (squash overshoot, head follow-through, antenna wobble) -> eye tracking
  -> blinking -> drag lean. Faces swap during a quick blink.

Springs are driven by how fast Bofrot's head actually moves on screen, so
dragging him, hopping, or tilting all make the antenna wobble for free.

Frame rate adapts to keep idle CPU low:
  active  60 fps     hop, drag, springs or an expression still settling
  light   15-30 fps  eyes, blinks, a talking mouth or effects moving
  calm    ~9 fps     only breathing
In light and calm, breathing snaps to CALM_PHASES poses per breath and
`cache_key` = (breathing step, expression) names the body pose, so the
window reuses a cached image of it and draws only the face and effects live.
"""
from __future__ import annotations

import math
import random
from typing import Callable

from PySide6.QtCore import QElapsedTimer, QObject, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QCursor

from character import faces
from character import rig as R
from character import sprites as S
from character.effects import EffectLayer
from character.expressions import EXPRESSIONS, Expression
from character.physics import Spring
from character.renderer import BofrotRenderer
from character.rig import Pose
from character.tween import (Player, Timeline, ease_in_out_sine, ease_out_back,
                             ease_out_quad)

ACTIVE_MS = 16          # hops, drags, springs settling
LIGHT_MS = 33           # only the eyes or a blink are moving
CALM_MS = 50            # only breathing: poll, repaint on phase steps

# When calm, breathing snaps to this many poses per breath. Each pose is
# rendered once and reused from the window's frame cache (cache_key).
CALM_PHASES = 32

BREATH_PERIOD = 3.4      # seconds per breath
BREATH_SQUASH = 0.022    # +-2.2% height

BLINK_CLOSE, BLINK_HOLD, BLINK_OPEN = 0.055, 0.035, 0.08
FACE_SWAP = 0.18         # seconds for the blink that hides a face change

# Expression body channels: (stiffness, damping, settle tolerance).
EXPR_CHANNELS = {
    "arm_l": (150, 14, 0.1), "arm_r": (150, 14, 0.1),
    "lean": (150, 15, 0.05), "head_tilt": (160, 14, 0.05),
    "head_dy": (180, 16, 0.05), "squash": (200, 16, 0.001),
    "turn": (90, 13, 0.003),
    "antenna": (60, 9, 0.1),           # v2: a drooping antenna (no Wi-Fi)
}
INTERRUPTS = {"talking", "listening", "thinking", "dizzy", "sleeping", "sulk", "angry", "grumpy"}
SLEEP_MS = 100          # asleep: at most 10 fps (spec: lower the frame rate)
SAVER_MS = 50           # v2 power saving (on battery): at most 20 fps
CURSOR_IDLE_LOOK_BACK = 6.0  # s of a still cursor before he looks at you


def p_frame_mode(pose: Pose) -> bool:
    """Drawing an animated clip frame rather than the cut-out puppet or a sticker."""
    return bool(pose.frame) and not pose.sprite or pose.sprite.startswith("anim:")


def _clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else hi if v > hi else v


class Animator(QObject):
    frame = Signal()

    def __init__(self, get_anchor: Callable[[], QPoint], get_scale: Callable[[], float]) -> None:
        super().__init__()
        self.pose = Pose()
        self._get_anchor = get_anchor
        self._get_scale = get_scale

        self._clock = QElapsedTimer()
        self._clock.start()
        self._last = 0.0
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._tick)
        self._reduce_motion = False

        self.player = Player()
        self.squash = Spring(stiffness=320, damping=12, limit=0.35)
        self.head = Spring(stiffness=240, damping=13, limit=14)
        self.antenna = Spring(stiffness=170, damping=6.5, limit=48)
        self.grow = Spring(stiffness=140, damping=9)    # size: x is the offset from _grow_target
        self._grow_target = 1.0

        self._prev_head: tuple[float, float] | None = None
        self._prev_vel = (0.0, 0.0)
        self._prev_angle = 0.0
        self._prev_ang_vel = 0.0

        self._look = [0.0, 0.0]
        self._look_target = (0.0, 0.0)
        self._cursor = QCursor.pos()
        self._cursor_moved_at = 0.0

        self._blink_start = -1.0
        self._next_blink = random.uniform(1.0, 3.0)
        self._double_blink = False

        self._dragging = False
        self._drag_lean = 0.0
        self.throw_lean = 0.0                    # v2: tilt while flying through the air
        self._drag_arms = 0.0

        # Expressions
        self.effects = EffectLayer(lambda: BofrotRenderer.antenna_tip(self.pose))
        self.expression: Expression = EXPRESSIONS["neutral"]
        self.base_expression = "neutral"          # what timed expressions return to
        self._expr_started = 0.0
        self._expr_until: float | None = None
        self._expr_revert = "neutral"
        self._expr: dict[str, tuple[float, Spring]] = {
            name: (0.0, Spring(k, c)) for name, (k, c, _tol) in EXPR_CHANNELS.items()}
        self._swap_start = -1.0
        self._swap_done = True
        self._glow = 0.0
        self._phase = 0.0

        # Breathing step when the body is a repeatable pose (calm/light), so
        # the window can reuse a cached image of everything but the eyes.
        # None while active. Anything else that changes the body drawing
        # (expressions) must join this key in later stages.
        self.cache_key: int | None = None
        self._last_eyes: tuple = ()
        self._level = "active"

        # Stage 10
        self.bounce = 1.0                 # mood: how springy hops and pokes are
        self.sleepy = False               # asleep: cap the frame rate
        self.saver = False                # v2: on battery, cap the frame rate
        self.drag_speed = 0.0             # smoothed drag speed, design units/s
        self.drag_peak = 0.0              # fastest during the current/last drag
        self._ch: dict[str, float] = {}
        self.antic_serial = 0             # bumped when something interrupts an antic

        # AI-animated clips: the idle loop replaces the puppet body, and
        # expressions with a `clip` play it once, then go back to the base.
        self._idle_t = 0.0
        self._clip_start = -1.0

        # Stage 13: walking. The walker sets a walk frame, a bounce and a lean.
        self.walk_sprite = ""
        self._walk_bob = 0.0
        self._walk_lean = 0.0

    # ----- control --------------------------------------------------------
    def now(self) -> float:
        return self._clock.elapsed() / 1000.0

    def set_reduce_motion(self, on: bool) -> None:
        """Prevent all starts, including feature-specific resumes."""
        self._reduce_motion = on
        if on:
            self.stop()

    def start(self) -> None:
        if self._reduce_motion:
            return
        self._last = self.now()
        self._prev_head = None         # don't treat time away as a jolt
        self._prev_vel = (0.0, 0.0)
        self._timer.start(ACTIVE_MS)

    def stop(self) -> None:
        self._timer.stop()

    def play(self, tl: Timeline) -> None:
        self.player.play(tl, self.now())
        self._wake()

    def _sync_timer(self, interval_ms: int) -> None:
        want = Qt.TimerType.CoarseTimer if self._level == "calm" else Qt.TimerType.PreciseTimer
        if self._timer.timerType() != want:
            self._timer.setTimerType(want)
        self._timer.setInterval(interval_ms)

    def _wake(self) -> None:
        self._level = "active"
        self.cache_key = None
        self._sync_timer(ACTIVE_MS)

    # ----- expressions -----------------------------------------------------
    @staticmethod
    def _sprite_of(e: Expression) -> str:
        """The sprite an expression starts on: its clip's first frame, or its sheet pose."""
        if e.clip in S.CLIPS:
            return S.CLIPS[e.clip]["frames"][0]
        return e.sprite

    def express(self, name: str, hold: float | None = None, then: str | None = None) -> None:
        """Switch expression. With `hold`, go to `then` (default base) after that many s."""
        e = EXPRESSIONS[name]
        now = self.now()
        if name in INTERRUPTS:
            self.interrupt()
        for ch, (old, spring) in self._expr.items():
            new = e.body.get(ch, 0.0)
            spring.x += old - new              # keep the value continuous
            self._expr[ch] = (new, spring)
        if name != self.expression.name:
            self.effects.set(e.effects, now)
            self._expr_started = now
            if e.clip in S.CLIPS or (e.face, e.mouth, self._sprite_of(e)) != (
                    self.pose.face, self.pose.mouth, self.pose.sprite):
                self._swap_start, self._swap_done = now, False
        self.expression = e
        self._expr_until = now + hold if hold else None
        self._expr_revert = then or self.base_expression
        self._wake()

    def interrupt(self) -> None:
        """Cancel the later steps of an idle antic (its moves just finish, so nothing snaps)."""
        self.antic_serial += 1

    def set_base_expression(self, name: str) -> None:
        """The resting expression (e.g. sitting quietly during a focus session)."""
        old, self.base_expression = self.base_expression, name
        if self._expr_until is not None:
            if self._expr_revert == old:
                self._expr_revert = name            # a held expression returns to the new base
        elif self.expression.name in (old, "neutral") and name != self.expression.name:
            self.express(name)                      # don't cut off talking or listening

    # ----- actions ---------------------------------------------------------
    def squish(self, strength: float = 1.0) -> None:
        """A quick squash with a wobbly rebound (clicks, pokes)."""
        strength *= self.bounce
        self.squash.kick(-3.2 * strength)
        self.head.kick(40 * strength)
        self.antenna.kick(140 * strength * random.choice((-1, 1)))
        self._wake()

    def hop(self, height: float = 38.0) -> None:
        """Crouch (anticipation), jump (stretch), land (squash + wobble)."""
        height *= self.bounce
        a, launch, air = 0.13, 0.07, 0.42 * min(1.15, max(0.85, self.bounce))
        land = a + air
        tl = Timeline()
        # Anticipation: crouch, arms back, head sinks.
        tl.to("squash", 0, a, 0, -0.16, ease_out_quad)
        tl.to("head_dy", 0, a, 0, 4, ease_out_quad)
        tl.to("arm_l", 0, a, 0, -12, ease_out_quad)
        tl.to("arm_r", 0, a, 0, -12, ease_out_quad)
        # Launch: snap into a stretch, arms fling up.
        tl.to("squash", a, a + launch, -0.16, 0.14, ease_out_quad)
        tl.to("squash", a + launch, land, 0.14, 0.0, ease_in_out_sine)
        tl.to("head_dy", a, a + launch, 4, -3, ease_out_quad)
        tl.to("head_dy", a + launch, land, -3, 0, ease_in_out_sine)
        for arm in ("arm_l", "arm_r"):
            tl.to(arm, a, a + 0.14, -12, 40, ease_out_back)
            tl.to(arm, a + 0.14, land, 40, 0, ease_in_out_sine)
        # Constant-gravity arc.
        tl.curve("lift", a, land, lambda u: height * 4 * u * (1 - u))
        tl.at(land, lambda: self.squish(1.3))
        self.play(tl)

    def walk(self, sprite: str, bob: float, lean: float) -> None:
        """One frame of walking: the sheet's walk pose, bouncing a little, leaning in."""
        self.walk_sprite = sprite
        self._walk_bob = bob
        self._walk_lean = lean
        self._wake()

    def end_walk(self) -> None:
        if self.walk_sprite:
            self.walk_sprite = ""
            self.pose.sprite = self._sprite_of(self.expression)
            self.squash.kick(-0.8)                     # settles onto his feet
        self._walk_bob = self._walk_lean = 0.0

    def set_grow(self, size: float) -> None:
        """Ease to `size` times his normal size, with a springy overshoot."""
        self.grow.x += self._grow_target - size
        self._grow_target = size
        self._wake()

    def set_dragging(self, dragging: bool) -> None:
        if dragging == self._dragging:
            return
        self._dragging = dragging
        if dragging:
            self.drag_speed = self.drag_peak = 0.0
            self.squash.kick(2.0)          # stretch as he's picked up
        else:
            self.squish(1.2)               # thump when dropped
        self._wake()

    # ----- frame -----------------------------------------------------------
    def _tick(self) -> None:
        now = self.now()
        dt = _clamp(now - self._last, 0.001, 0.05)
        self._last = now
        if self._expr_until is not None and now >= self._expr_until:
            self.express(self._expr_revert)
        e = self.expression
        ch = self.player.update(now)
        self._ch = ch
        self.effects.update(now)
        scale = max(0.05, self._get_scale())
        anchor = self._get_anchor()
        lift = ch.get("lift", 0.0)

        for _target, spring in self._expr.values():
            spring.step(dt)
        self.grow.step(dt)
        ex = {name: target + spring.x for name, (target, spring) in self._expr.items()}
        wob_tilt = 9 * math.sin(now * 5.0) if e.wobble else 0.0
        wob_lean = 3 * math.sin(now * 5.0 + 1.1) if e.wobble else 0.0

        self._drive_springs(anchor, scale, lift, ch, ex, wob_tilt + wob_lean, dt)
        self._track_cursor(anchor, scale, lift, now, dt)
        blink = self._blink(now)
        swap = self._face_swap(now)
        target_lean = _clamp(-self._prev_vel[0] * 0.012, -14, 14) if self._dragging else 0.0
        self._drag_lean += (target_lean - self._drag_lean) * (1 - math.exp(-dt * 10))
        arms_target = 28.0 if self._dragging else 0.0
        self._drag_arms += (arms_target - self._drag_arms) * (1 - math.exp(-dt * 12))
        glow_target = 1.0 if e.glow else 0.0
        self._glow += (glow_target - self._glow) * (1 - math.exp(-dt * 8))
        self._phase = (self._phase + dt * 2 * math.pi / (BREATH_PERIOD * e.breath)) % (2 * math.pi)
        self._idle_t += dt / e.breath
        if self._clip_start >= 0 and self._swap_done:
            t = now - self._clip_start
            if t >= S.clip_length(e.clip):
                self._clip_start = -1.0
                self.express(self.base_expression if self._expr_until is None else self._expr_revert)
            else:
                self.pose.sprite = S.clip_frame(e.clip, t)
        self.pose.frame = S.clip_frame("idle", self._idle_t) if "idle" in S.CLIPS else ""
        if e.body.get("antenna"):
            self.pose.frame = ""                         # the jointed puppet, so the antenna can droop
        if self.walk_sprite:
            self.pose.sprite = self.walk_sprite

        self._level = self._activity()
        if self._level == "active":
            phase = self._phase
            self.cache_key = None
        else:
            # Body is a repeatable breathing pose (cacheable); face and effects are live.
            step = int(self._phase / (2 * math.pi) * CALM_PHASES) % CALM_PHASES
            phase = 2 * math.pi * step / CALM_PHASES
            for spring in (self.squash, self.head, self.antenna):
                spring.x = spring.v = 0.0
            for name, (target, spring) in self._expr.items():
                spring.x = spring.v = 0.0
                ex[name] = target
            self._drag_lean = self._drag_arms = 0.0
            if self._level == "calm":
                self._look = [round(v / 0.02) * 0.02 for v in self._look_target]
            self.grow.x = self.grow.v = 0.0
            key = (step, e.name, self._grow_target, self.pose.facing,
                   self.pose.sprite, "" if self.pose.sprite else self.pose.frame)
            live = (round(self._look[0], 3), round(self._look[1], 3), round(blink, 3))
            if self._level == "calm" and key == self.cache_key and live == self._last_eyes:
                self._sync_timer(SLEEP_MS if self.sleepy else CALM_MS)
                return                                   # nothing visible changed
            self.cache_key = key
            self._last_eyes = live
        breathe = math.sin(phase)

        p = self.pose
        # The idle clip breathes by itself: keep only a little of the code breathing.
        breath_amt = BREATH_SQUASH * (0.35 if p_frame_mode(self.pose) else 1.0)
        p.squash = _clamp(1 + breath_amt * breathe + self.squash.x + ch.get("squash", 0.0)
                          + ex["squash"], 0.6, 1.4)
        p.lift = lift + self._walk_bob
        p.grow = max(0.3, self._grow_target + self.grow.x)
        p.lean = (self._drag_lean + ch.get("lean", 0.0) + ex["lean"] + wob_lean + self._walk_lean
                  + self.throw_lean)
        p.turn = _clamp(ex["turn"], 0.0, 1.0)
        p.head_tilt = ch.get("head_tilt", 0.0) + ex["head_tilt"] + wob_tilt
        p.head_dy = 1.1 * math.sin(phase - 0.7) + self.head.x + ch.get("head_dy", 0.0) + ex["head_dy"]
        sway = 3.0 * math.sin(phase - 1.2)
        p.arm_l = sway + self._drag_arms + ch.get("arm_l", 0.0) + ex["arm_l"]
        p.arm_r = sway + self._drag_arms + ch.get("arm_r", 0.0) + ex["arm_r"]
        p.antenna = self.antenna.x + 1.5 * math.sin(phase - 1.6) + ch.get("antenna", 0.0) + ex["antenna"]
        p.look_x, p.look_y = self._look
        p.blink = blink
        p.face_squash = swap
        p.face_time = now - self._expr_started
        p.glow = self._glow * (0.65 + 0.35 * math.sin(now * 5.0)) if self._glow > 0.01 else 0.0
        if e.talk:
            p.mouth_open = 0.25 + 0.5 * abs(math.sin(now * 11.0)) + 0.25 * abs(math.sin(now * 17.0 + 1.0))

        self._sync_timer(self._interval())
        self.frame.emit()

    def _face_swap(self, now: float) -> float:
        """Blink amount hiding a face change; swaps the face at the midpoint."""
        if self._swap_start < 0:
            return 0.0
        u = (now - self._swap_start) / FACE_SWAP
        if u >= 0.5 and not self._swap_done:
            e = self.expression
            sprite = self._sprite_of(e)
            if sprite != self.pose.sprite and not e.clip:
                self.squash.kick(-2.2)          # a little "boing" as he pops into the pose
                self.antenna.kick(90 * random.choice((-1, 1)))
            self.pose.face, self.pose.mouth, self.pose.sprite = e.face, e.mouth, sprite
            self._clip_start = self.now() if e.clip in S.CLIPS else -1.0
            self.pose.mouth_open = 0.0
            self._swap_done = True
        if u >= 1.0:
            self._swap_start = -1.0
            return 0.0
        return math.sin(math.pi * u)

    def _drive_springs(self, anchor: QPoint, scale: float, lift: float,
                       ch: dict[str, float], ex: dict[str, float], wobble: float,
                       dt: float) -> None:
        # Head position in design units, including window movement.
        hx = anchor.x() / scale
        hy = anchor.y() / scale - lift
        if self._prev_head is None:
            self._prev_head = (hx, hy)
        vx = (hx - self._prev_head[0]) / dt
        vy = (hy - self._prev_head[1]) / dt
        self._prev_head = (hx, hy)
        dvx = _clamp(vx - self._prev_vel[0], -2500, 2500)
        dvy = _clamp(vy - self._prev_vel[1], -2500, 2500)
        self._prev_vel = (vx, vy)
        if self._dragging:
            k = 1 - math.exp(-dt * 12)                 # ~80 ms smoothing: ignore single-frame jumps
            self.drag_speed += (math.hypot(vx, vy) - self.drag_speed) * k
            self.drag_peak = max(self.drag_peak, self.drag_speed)

        # Rotation of the head (lean + tilt) also swings the antenna.
        angle = (self._drag_lean + ch.get("lean", 0.0) + ch.get("head_tilt", 0.0)
                 + ex["lean"] + ex["head_tilt"] + wobble)
        ang_vel = (angle - self._prev_angle) / dt
        self._prev_angle = angle
        d_ang = _clamp(ang_vel - self._prev_ang_vel, -600, 600)
        self._prev_ang_vel = ang_vel

        # The antenna tip lags behind acceleration: sideways jolts swing it,
        # upward jolts (take-off, landing) make the tilted antenna droop.
        self.antenna.kick(-dvx * 0.22 - dvy * 0.6 - d_ang * 0.6)
        self.head.kick(dvy * 0.05)
        for s in (self.squash, self.head, self.antenna):
            s.step(dt)

    def _track_cursor(self, anchor: QPoint, scale: float, lift: float,
                      now: float, dt: float) -> None:
        cur = QCursor.pos()
        if cur != self._cursor:
            self._cursor = cur
            self._cursor_moved_at = now
        local = False
        if "look_x" in self._ch or "look_y" in self._ch:
            tx, ty = self._ch.get("look_x", 0.0), self._ch.get("look_y", 0.0)   # an antic
            local = True
        elif self.expression.look is not None:
            tx, ty = self.expression.look            # eyes held still (sleeping, dizzy)
            local = self.expression.look_local
        elif now - self._cursor_moved_at > CURSOR_IDLE_LOOK_BACK and not self._dragging:
            tx, ty = 0.0, 0.15                       # look back at you
        else:
            eye_y = anchor.y() + (R.EYE_CY * self.pose.squash - lift) * scale
            eye_x = anchor.x() + R.FACE_X * self.pose.facing * scale
            dx = cur.x() - eye_x
            dy = cur.y() - eye_y
            dist = math.hypot(dx, dy)
            if dist < 1:
                tx, ty = 0.0, 0.0
            else:
                reach = min(1.0, dist / (140 * scale + 40))
                tx, ty = dx / dist * reach, dy / dist * reach
        if not local:
            tx *= self.pose.facing
        k = 1 - math.exp(-dt * 14)
        self._look[0] += (tx - self._look[0]) * k
        self._look[1] += (ty - self._look[1]) * k
        self._look_target = (tx, ty)

    def _blink(self, now: float) -> float:
        if self._blink_start < 0 and now >= self._next_blink:
            self._blink_start = now
        if self._blink_start < 0:
            return 0.0
        t = now - self._blink_start
        if t < 0:
            return 0.0                               # gap before a double blink
        if t < BLINK_CLOSE:
            return ease_out_quad(t / BLINK_CLOSE)
        t -= BLINK_CLOSE
        if t < BLINK_HOLD:
            return 1.0
        t -= BLINK_HOLD
        if t < BLINK_OPEN:
            return 1.0 - ease_in_out_sine(t / BLINK_OPEN)
        # Blink finished: sometimes do a quick second one.
        if not self._double_blink and random.random() < 0.18:
            self._double_blink = True
            self._blink_start = now + 0.08
            self._next_blink = self._blink_start
        else:
            self._double_blink = False
            self._blink_start = -1.0
            self._next_blink = now + random.uniform(2.0, 6.0)
        return 0.0

    def _activity(self) -> str:
        if (self.player.busy or self._dragging or self._swap_start >= 0 or self.expression.wobble
                or self.walk_sprite):
            return "active"
        if not (self.squash.settled() and self.head.settled(0.05) and self.antenna.settled(0.2)
                and self.grow.settled(0.002)):
            return "active"
        for name, (_target, spring) in self._expr.items():
            if not spring.settled(EXPR_CHANNELS[name][2]):
                return "active"
        if abs(self._drag_lean) > 0.05 or self._drag_arms > 0.1:
            return "active"
        if abs(self._glow - (1.0 if self.expression.glow else 0.0)) > 0.02:
            return "active"
        tx, ty = self._look_target
        if (self._blink_start >= 0 or self.effects or self.expression.talk or self._glow > 0.01
                or abs(tx - self._look[0]) + abs(ty - self._look[1]) > 0.01):
            return "light"
        return "calm"

    def _interval(self) -> int:
        ms = self._interval_awake()
        if self.saver:
            ms = max(ms, SAVER_MS)
        return max(ms, SLEEP_MS) if self.sleepy and self._level != "active" else ms

    def set_facing(self, facing: int) -> None:
        if facing != self.pose.facing:
            self.pose.facing = 1 if facing >= 0 else -1
            self.squash.kick(-1.2)
            self._wake()

    def _interval_awake(self) -> int:
        if self._level == "active":
            return ACTIVE_MS
        if self._level == "calm":
            return CALM_MS
        fps = self.effects.fps()
        if self.expression.talk or self._glow > 0.01 or self._blink_start >= 0:
            fps = max(fps, 30)
        tx, ty = self._look_target
        if abs(tx - self._look[0]) + abs(ty - self._look[1]) > 0.01:
            fps = max(fps, 30)
        return round(1000 / fps) if fps else LIGHT_MS
