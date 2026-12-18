"""Comic-style speech bubble above Bofrot's head, with a typewriter effect.

A separate frameless, transparent, always-on-top window that never takes
focus. The whole text is laid out once (so words never jump lines while
typing) and the untyped part is drawn transparent. The timer only runs
while typing; once a line is shown the bubble costs nothing until it hides
itself (after a time scaled to the text length), unless it's sticky, in
which case it stays until clicked.
"""
from __future__ import annotations

from PySide6.QtCore import (QEasingCurve, QPoint, QPointF, QPropertyAnimation, QRect,
                            QRectF, Qt, QTimer, Signal)
from PySide6.QtGui import (QColor, QFont, QGuiApplication, QPainter, QPainterPath, QPen,
                           QTextCharFormat, QTextLayout, QTextOption)
from PySide6.QtWidgets import QWidget

from character import palette as C

MAX_TEXT_W = 230          # px, before wrapping
PAD_X, PAD_Y = 14, 10
TAIL_H, TAIL_W = 13, 18
OUTLINE_W = 2.6
SHADOW = 3                # comic offset shadow
MARGIN = 4                # around the bubble inside the window
CHAR_MS = 26              # typing speed
PAUSE_MS = {".": 220, "!": 220, "?": 220, ",": 110, ":": 110}


class SpeechBubble(QWidget):
    typing_started = Signal()
    typing_finished = Signal()
    dismissed = Signal()           # hidden, by timeout or click

    def __init__(self) -> None:
        super().__init__(None)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                            | Qt.WindowType.Tool | Qt.WindowType.NoDropShadowWindowHint
                            | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self.font_ = QFont("Segoe UI", 10)
        self.font_.setWeight(QFont.Weight.DemiBold)
        self._layout: QTextLayout | None = None
        self._text = ""
        self._shown = 0
        self._pace = 1.0                     # typing speed for this line
        self._sticky = False
        self._side = "down"                  # which way the tail points
        self._tail_pos = 0.0                 # where the tail sits along that edge
        self._target = QPoint()              # tail tip above his head, screen coords
        self._head = QPoint()                # centre of his head, screen coords
        self._half_w = 60                    # half his head's width, px
        self._body_w = self._body_h = 0

        self._typer = QTimer(self)
        self._typer.setSingleShot(True)
        self._typer.timeout.connect(self._type_next)
        # A static line is immediately readable, but its completion must run
        # after say() returns, just like a typed line. Cancel on replace/hide.
        self._instant_done = QTimer(self)
        self._instant_done.setSingleShot(True)
        self._instant_done.timeout.connect(self.typing_finished.emit)
        self._pinned = False
        self.reduce_motion = False
        self._hider = QTimer(self)
        self._hider.setSingleShot(True)
        self._hider.timeout.connect(self.dismiss)
        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade.finished.connect(self._hide_now)       # the fade only ever fades out

    # ----- public -------------------------------------------------------------
    @property
    def typing(self) -> bool:
        return self.isVisible() and self._shown < len(self._text)

    @property
    def closing(self) -> bool:
        """You just clicked it away (it's fading out)."""
        return self._fade.state() == QPropertyAnimation.State.Running

    def say(self, text: str, sticky: bool = False, seconds: float = 0.0) -> None:
        """Show `text`, typed out. Sticky bubbles stay until clicked.
        seconds: how long he takes to say it out loud, so the words keep up with his voice."""
        natural = sum(CHAR_MS + PAUSE_MS.get(ch, 0) for ch in text) / 1000
        self._pace = min(2.0, max(0.3, 0.92 * seconds / natural)) if seconds and natural else 1.0
        self._instant_done.stop()
        self._fade.stop()
        self._text = text
        self._shown = len(text) if self.reduce_motion else 0
        self._sticky = sticky
        self._hider.stop()
        self._layout_text()
        self._place()
        self.setWindowOpacity(1.0)
        self.show()
        self.raise_()
        if self.reduce_motion:
            self._typer.stop()
            self._instant_done.start(0)
            if not sticky and not self._pinned:
                self._hider.start(self._read_time_ms())
        else:
            self.typing_started.emit()
            self._typer.start(60)

    def pin(self, on: bool) -> None:
        """While pinned (he's still speaking) the bubble doesn't time out."""
        self._pinned = on
        if on:
            self._hider.stop()
        elif self.isVisible() and not self.typing and not self._sticky:
            self._hider.start(2000)

    def point_at(self, above: QPoint, head: QPoint, half_w: int) -> None:
        """Where the tail points: just above Bofrot's head, or at the side of his
        head (`head` centre, `half_w` wide) if there's no room above. Screen coords."""
        self._target, self._head, self._half_w = above, head, half_w
        if self.isVisible():
            self._place()

    def dismiss(self) -> None:
        if not self.isVisible() or self._fade.state() == QPropertyAnimation.State.Running:
            return
        self._typer.stop()
        self._hider.stop()
        finished_typing = self._shown >= len(self._text) and not self._instant_done.isActive()
        self._instant_done.stop()
        self._shown = len(self._text)
        if not finished_typing:
            self.typing_finished.emit()
        if self.reduce_motion:
            self._hide_now()
            return
        self._fade.setDuration(160)
        self._fade.setStartValue(self.windowOpacity())
        self._fade.setEndValue(0.0)
        self._fade.start()

    def hide_now(self) -> None:
        self._instant_done.stop()
        self._typer.stop()
        self._hider.stop()
        self._fade.stop()
        if self.isVisible():
            self._shown = len(self._text)
            self.hide()

    # ----- typing -------------------------------------------------------------
    def _type_next(self) -> None:
        self._shown += 1
        self.update()
        if self._shown >= len(self._text):
            self.typing_finished.emit()
            if not self._sticky and not self._pinned:
                self._hider.start(self._read_time_ms())
            return
        ch = self._text[self._shown - 1]
        self._typer.start(round((CHAR_MS + PAUSE_MS.get(ch, 0)) * self._pace))

    def _read_time_ms(self) -> int:
        return int(min(12000, max(3000, 2200 + 55 * len(self._text))))

    def _hide_now(self) -> None:
        self.hide()
        self.setWindowOpacity(1.0)
        self.dismissed.emit()

    # ----- layout ---------------------------------------------------------------
    def _layout_text(self) -> None:
        # QTextLayout breaks lines on U+2028, not on "\n".
        layout = QTextLayout(self._text.replace("\n", "\u2028"), self.font_)
        opt = QTextOption()
        opt.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(opt)
        layout.beginLayout()
        y, widest = 0.0, 0.0
        while True:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(MAX_TEXT_W)
            line.setPosition(QPointF(0, y))
            y += line.height()
            widest = max(widest, line.naturalTextWidth())
        layout.endLayout()
        self._layout = layout
        self._body_w = max(round(widest + 2 * PAD_X), 52)
        self._body_h = round(y + 2 * PAD_Y)
        # Room for the tail on any side; unused transparent space is click-through.
        self.setFixedSize(self._body_w + TAIL_H + 2 * MARGIN + SHADOW,
                          self._body_h + TAIL_H + 2 * MARGIN + SHADOW)

    def _body_rect(self) -> QRectF:
        left = MARGIN + (TAIL_H if self._side == "left" else 0)
        return QRectF(left, MARGIN, self._body_w, self._body_h)

    def _place(self) -> None:
        """Above his head if it fits, otherwise beside his head (never over the
        chat box, which sits under or beside his feet)."""
        tip = self._target
        screen = QGuiApplication.screenAt(tip) or QGuiApplication.primaryScreen()
        area: QRect = screen.availableGeometry()
        bw, bh = self._body_w, self._body_h
        top = tip.y() - bh - TAIL_H - MARGIN
        if top >= area.top():
            self._side = "down"
            bx = max(area.left() + 2, min(tip.x() - bw // 2, area.right() - bw - 2))
            self._tail_pos = min(max(tip.x() - bx, 22), bw - 22)      # along the bottom edge
            self.move(bx - MARGIN, top - MARGIN)
        else:
            head = self._head
            right_x = head.x() + self._half_w + TAIL_H
            if right_x + bw <= area.right():
                self._side = "left"                                     # bubble right of him
                bx = right_x
            else:
                self._side = "right"
                bx = head.x() - self._half_w - TAIL_H - bw
            by = max(area.top() + 2, min(head.y() - bh // 2, area.bottom() - bh))
            self._tail_pos = min(max(head.y() - by, 16), bh - 16)      # along the side edge
            wx = bx - MARGIN - (TAIL_H if self._side == "left" else 0)
            self.move(wx, by - MARGIN)
        self.update()

    def _shape(self) -> QPainterPath:
        r = self._body_rect()
        path = QPainterPath()
        path.addRoundedRect(r, 14, 14)
        tail = QPainterPath()
        t, hw = self._tail_pos, TAIL_W / 2
        if self._side == "down":
            x, base = r.left() + t, r.bottom() - 2
            tail.moveTo(x - hw, base)
            tail.quadTo(x - 2, base + TAIL_H * 0.4, x + 2, base + TAIL_H)
            tail.quadTo(x + 3, base + TAIL_H * 0.3, x + hw, base)
        else:
            y = r.top() + t
            sign = -1 if self._side == "left" else 1
            base = r.left() + 2 if self._side == "left" else r.right() - 2
            tail.moveTo(base, y - hw)
            tail.quadTo(base + sign * TAIL_H * 0.4, y - 2, base + sign * TAIL_H, y + 2)
            tail.quadTo(base + sign * TAIL_H * 0.3, y + 3, base, y + hw)
        tail.closeSubpath()
        return path.united(tail)

    def paintEvent(self, _event) -> None:
        if self._layout is None:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        shape = self._shape()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(26, 26, 26, 70))
        p.drawPath(shape.translated(SHADOW, SHADOW))
        p.setPen(QPen(C.OUTLINE, OUTLINE_W))
        p.setBrush(QColor("#FFFDF8"))
        p.drawPath(shape)

        r = self._body_rect()
        origin = QPointF(r.left() + PAD_X, r.top() + PAD_Y)
        hidden = QTextLayout.FormatRange()
        hidden.start = self._shown
        hidden.length = max(0, len(self._text) - self._shown)
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(0, 0, 0, 0))
        hidden.format = fmt
        p.setPen(C.OUTLINE)
        self._layout.draw(p, origin, [hidden] if hidden.length else [])
        p.end()

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton:
            if self.typing:
                self._shown = len(self._text) - 1     # click while typing: finish the line
                self._typer.start(0)
            else:
                self.dismiss()
