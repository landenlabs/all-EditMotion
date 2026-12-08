"""Timeline: one row per animated property, draggable / resizable blocks, scrubbing ruler."""
from __future__ import annotations

import copy
import math

from PyQt6.QtCore import QElapsedTimer, QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPolygonF
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QHBoxLayout, QLabel, QMenu, QPushButton, QSpinBox,
                             QToolButton, QVBoxLayout, QWidget)

from .. import animation
from ..model import PROP_SPECS, AnimBlock, new_id
from .state import EditorState

RULER_H = 26
ROW_H = 22
LABEL_W = 200
TYPE_COLORS = {"floatType": QColor(66, 133, 244), "intType": QColor(66, 133, 244),
               "colorType": QColor(171, 71, 188), "pathType": QColor(0, 150, 136)}


class Timeline(QWidget):
    def __init__(self, state: EditorState, parent=None):
        super().__init__(parent)
        self.state = state
        self.hzoom = 1.0
        self.hoff = 0.0    # ms at left edge of the track area
        self.voff = 0
        self._rows: list[tuple] = []
        self._drag = None
        self.setMinimumHeight(140)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        state.documentChanged.connect(self._relayout)
        state.selectionChanged.connect(self.update)
        state.timeChanged.connect(lambda _: self.update())
        self._relayout()

    # ------------------------------------------------------------ model
    def _relayout(self):
        doc = self.state.doc
        rows = []
        targets = {}
        for b in doc.blocks:
            targets.setdefault(b.target, []).append(b.prop)
        seen = set()
        for l in doc.root.walk():
            if l.name in targets and l.name not in seen:
                seen.add(l.name)
                rows.append(("layer", l.name, None, l))
                order = [s.name for s in PROP_SPECS.get(l.kind, [])]
                props = sorted(dict.fromkeys(targets[l.name]), key=lambda p: order.index(p) if p in order else 99)
                for p in props:
                    rows.append(("prop", l.name, p, l))
        for t, props in targets.items():
            if t not in seen:
                rows.append(("layer", t, None, None))
                for p in dict.fromkeys(props):
                    rows.append(("prop", t, p, None))
        self._rows = rows
        self.update()

    def duration(self) -> float:
        return float(self.state.doc.duration())

    def px_per_ms(self) -> float:
        return max(1e-4, (self.width() - LABEL_W - 24) / max(1.0, self.duration()) * self.hzoom)

    def tx(self, t: float) -> float:
        return LABEL_W + 8 + (t - self.hoff) * self.px_per_ms()

    def t_at(self, x: float) -> float:
        return (x - LABEL_W - 8) / self.px_per_ms() + self.hoff

    def row_at(self, y: float) -> int:
        if y < RULER_H:
            return -1
        i = int((y - RULER_H + self.voff) // ROW_H)
        return i if 0 <= i < len(self._rows) else -1

    def _row_y(self, i: int) -> float:
        return RULER_H + i * ROW_H - self.voff

    def _block_rect(self, b: AnimBlock, y: float) -> QRectF:
        x0, x1 = self.tx(b.start), self.tx(b.start + b.duration)
        return QRectF(x0, y + 3, max(4.0, x1 - x0), ROW_H - 6)

    def block_at(self, pos: QPointF):
        i = self.row_at(pos.y())
        if i < 0 or self._rows[i][0] != "prop":
            return None, None
        _, target, prop, _ = self._rows[i]
        y = self._row_y(i)
        hits = [b for b in self.state.doc.blocks if b.target == target and b.prop == prop
                and self._block_rect(b, y).adjusted(-3, 0, 3, 0).contains(pos)]
        if not hits:
            return None, None
        b = max(hits, key=lambda x: x.start)
        r = self._block_rect(b, y)
        if abs(pos.x() - r.right()) <= 5:
            return b, "resize"
        if abs(pos.x() - r.left()) <= 5 and r.width() > 12:
            return b, "resize-left"
        return b, "move"

    # ------------------------------------------------------------ paint
    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor(36, 36, 40))
        dur = self.duration()
        doc = self.state.doc
        font = QFont(self.font())
        font.setPointSizeF(max(8.0, font.pointSizeF() - 1))
        p.setFont(font)

        # rows
        p.save()
        p.setClipRect(QRectF(0, RULER_H, self.width(), self.height() - RULER_H))
        for i, (kind, target, prop, layer) in enumerate(self._rows):
            y = self._row_y(i)
            if y + ROW_H < RULER_H or y > self.height():
                continue
            selected_layer = layer is not None and layer.id == self.state.layer_id
            bg = QColor(50, 50, 58) if kind == "layer" else QColor(42, 42, 48)
            if selected_layer and kind == "layer":
                bg = QColor(45, 70, 95)
            p.fillRect(QRectF(0, y, self.width(), ROW_H), bg)
            p.setPen(QColor(30, 30, 34))
            p.drawLine(QPointF(0, y + ROW_H - 0.5), QPointF(self.width(), y + ROW_H - 0.5))
            if kind == "layer":
                p.setPen(QColor(230, 230, 230) if layer else QColor(255, 120, 120))
                f2 = QFont(font)
                f2.setBold(True)
                p.setFont(f2)
                p.drawText(QRectF(6, y, LABEL_W - 8, ROW_H), Qt.AlignmentFlag.AlignVCenter,
                           target + ("" if layer else "  (missing)"))
                p.setFont(font)
                continue
            p.setPen(QColor(190, 190, 190))
            p.drawText(QRectF(20, y, LABEL_W - 24, ROW_H), Qt.AlignmentFlag.AlignVCenter, prop)
            p.save()
            p.setClipRect(QRectF(LABEL_W, y, self.width() - LABEL_W, ROW_H))
            for b in doc.blocks:
                if b.target == target and b.prop == prop:
                    self._paint_block(p, b, y, dur)
            p.restore()
        p.restore()

        # label column divider, preview end
        p.setPen(QColor(70, 70, 80))
        p.drawLine(QPointF(LABEL_W, 0), QPointF(LABEL_W, self.height()))
        xe = self.tx(dur)
        if xe > LABEL_W:
            p.fillRect(QRectF(xe, RULER_H, max(0.0, self.width() - xe), self.height()), QColor(0, 0, 0, 60))

        self._paint_ruler(p, dur)

        # playhead
        x = self.tx(self.state.time)
        if x >= LABEL_W:
            p.setPen(QPen(QColor(255, 82, 82), 1.5))
            p.drawLine(QPointF(x, 0), QPointF(x, self.height()))
            tri = QPolygonF([QPointF(x - 6, 0), QPointF(x + 6, 0), QPointF(x, 9)])
            p.setBrush(QColor(255, 82, 82))
            p.drawPolygon(tri)

        if not self._rows:
            p.setPen(QColor(150, 150, 150))
            p.drawText(QRectF(LABEL_W, RULER_H, self.width() - LABEL_W, self.height() - RULER_H),
                       Qt.AlignmentFlag.AlignCenter,
                       "No animations yet.\nSelect a layer and press ⏱ next to a property to animate it.")
        p.end()

    def _paint_block(self, p: QPainter, b: AnimBlock, y: float, dur: float):
        color = TYPE_COLORS.get(b.value_type, QColor(120, 120, 120))
        sel = b.id == self.state.block_id
        probs = animation.block_problems(self.state.doc, b)
        r = self._block_rect(b, y)
        # repeat ghosts
        if b.repeat_count != 0 and b.duration > 0:
            n = b.repeat_count if not b.infinite else int(math.ceil((dur - b.start) / b.duration))
            ghost = QColor(color)
            ghost.setAlpha(70)
            for k in range(1, min(n, 400) + 1):
                g = QRectF(self.tx(b.start + k * b.duration), r.top() + 2, r.width(), r.height() - 4)
                if g.left() > self.width():
                    break
                p.fillRect(g, ghost)
                if b.repeat_mode == "reverse" and k % 2 == 1:
                    p.setPen(QColor(255, 255, 255, 90))
                    p.drawText(g, Qt.AlignmentFlag.AlignCenter, "⟲")
        path = QPainterPath()
        path.addRoundedRect(r, 4, 4)
        fill = QColor(color)
        if sel:
            fill = fill.lighter(140)
        p.fillPath(path, fill)
        pen = QPen(QColor(255, 255, 255) if sel else color.darker(150), 2 if sel else 1)
        if probs:
            pen = QPen(QColor(255, 80, 80), 2)
        p.setPen(pen)
        p.drawPath(path)
        if b.keyframes:
            p.setBrush(QColor(255, 255, 255, 200))
            p.setPen(Qt.PenStyle.NoPen)
            kfs = animation.normalized_keyframes(b.keyframes, None)
            for k in kfs:
                cx = r.left() + r.width() * (k.fraction or 0.0)
                cy = r.center().y()
                p.drawPolygon(QPolygonF([QPointF(cx, cy - 4), QPointF(cx + 4, cy), QPointF(cx, cy + 4),
                                         QPointF(cx - 4, cy)]))
        elif r.width() > 50:
            p.setPen(QColor(255, 255, 255, 220))
            txt = self._short(b.value_from) + " → " + self._short(b.value_to)
            p.drawText(r.adjusted(6, 0, -4, 0), Qt.AlignmentFlag.AlignVCenter, txt)
        if b.infinite:
            p.setPen(QColor(255, 255, 255, 160))
            p.drawText(QRectF(r.right() + 2, r.top(), 16, r.height()), Qt.AlignmentFlag.AlignVCenter, "∞")

    @staticmethod
    def _short(v) -> str:
        if v is None:
            return "·"
        if isinstance(v, float):
            return f"{v:g}"
        s = str(v)
        return s if len(s) <= 10 else s[:8] + "…"

    def _paint_ruler(self, p: QPainter, dur: float):
        p.fillRect(QRectF(0, 0, self.width(), RULER_H), QColor(28, 28, 32))
        p.setPen(QColor(200, 200, 200))
        p.drawText(QRectF(6, 0, LABEL_W - 8, RULER_H), Qt.AlignmentFlag.AlignVCenter,
                   f"{self.state.time / 1000:.3f}s / {dur / 1000:.3f}s")
        ppm = self.px_per_ms()
        step = 1
        for s in (1, 2, 5, 10, 20, 50, 100, 200, 250, 500, 1000, 2000, 5000, 10000, 30000, 60000):
            if s * ppm >= 60:
                step = s
                break
        else:
            step = 60000
        t = math.floor(self.hoff / step) * step
        end = self.t_at(self.width())
        p.save()
        p.setClipRect(QRectF(LABEL_W, 0, self.width() - LABEL_W, RULER_H))
        while t <= end:
            x = self.tx(t)
            p.setPen(QColor(120, 120, 130))
            p.drawLine(QPointF(x, RULER_H - 8), QPointF(x, RULER_H))
            for k in range(1, 5):
                xm = self.tx(t + step * k / 5)
                p.drawLine(QPointF(xm, RULER_H - 4), QPointF(xm, RULER_H))
            p.setPen(QColor(190, 190, 190))
            label = f"{t / 1000:g}s" if step >= 100 else f"{t:g}ms"
            p.drawText(QPointF(x + 3, RULER_H - 10), label)
            t += step
        p.restore()

    # ------------------------------------------------------------ input
    def _snap(self, t: float, mods) -> int:
        if mods & Qt.KeyboardModifier.AltModifier:
            return int(round(t))
        return int(round(t / 10.0) * 10)

    def mousePressEvent(self, e):
        pos = e.position()
        if e.button() == Qt.MouseButton.RightButton:
            b, _ = self.block_at(pos)
            if b is not None:
                self.state.select_block(b.id)
                self._context(b, e.globalPosition().toPoint())
            return
        if e.button() != Qt.MouseButton.LeftButton:
            return
        if pos.y() < RULER_H and pos.x() > LABEL_W:
            self._drag = ("scrub",)
            self.state.set_time(max(0.0, self.t_at(pos.x())))
            return
        b, mode = self.block_at(pos)
        if b is not None:
            self.state.select_block(b.id)
            self._drag = (mode, b.id, pos.x(), b.start, b.duration, False)
            return
        i = self.row_at(pos.y())
        if i >= 0:
            layer = self._rows[i][3]
            if layer is not None:
                self.state.select_layer(layer.id)
            if pos.x() > LABEL_W:
                self.state.set_time(max(0.0, self.t_at(pos.x())))
                self._drag = ("scrub",)

    def mouseMoveEvent(self, e):
        pos = e.position()
        if self._drag is None:
            b, mode = self.block_at(pos)
            self.setCursor(Qt.CursorShape.SizeHorCursor if mode in ("resize", "resize-left") else
                           Qt.CursorShape.OpenHandCursor if mode == "move" else Qt.CursorShape.ArrowCursor)
            if b is not None:
                self.setToolTip(self._tip(b))
            else:
                self.setToolTip("")
            return
        if self._drag[0] == "scrub":
            self.state.set_time(max(0.0, self.t_at(pos.x())))
            return
        mode, bid, x0, start0, dur0, _ = self._drag
        b = self.state.doc.find_block(bid)
        if b is None:
            return
        dt = (pos.x() - x0) / self.px_per_ms()
        mods = e.modifiers()
        if mode == "move":
            b.start = max(0, self._snap(start0 + dt, mods))
        elif mode == "resize":
            b.duration = max(0, self._snap(dur0 + dt, mods))
        else:
            ns = max(0, min(start0 + dur0, self._snap(start0 + dt, mods)))
            b.duration = int(start0 + dur0 - ns)
            b.start = ns
        self._drag = (mode, bid, x0, start0, dur0, True)
        self.state.touch()

    def mouseReleaseEvent(self, e):
        d = self._drag
        self._drag = None
        if d and d[0] != "scrub" and d[5]:
            self.state.commit()

    def mouseDoubleClickEvent(self, e):
        pos = e.position()
        b, _ = self.block_at(pos)
        if b is not None:
            return
        i = self.row_at(pos.y())
        if i < 0 or self._rows[i][0] != "prop" or pos.x() <= LABEL_W:
            return
        _, target, prop, layer = self._rows[i]
        if layer is None:
            return
        t = self._snap(max(0.0, self.t_at(pos.x())), e.modifiers())
        prev = [x for x in self.state.doc.blocks if x.target == target and x.prop == prop]
        tmpl = prev[-1] if prev else None
        cur = self.state.overrides().value(layer, prop)
        vt = tmpl.value_type if tmpl else "floatType"
        nb = AnimBlock(target=target, prop=prop, value_type=vt, start=t, duration=tmpl.duration if tmpl else 300,
                       value_from=cur, value_to=cur,
                       interpolator=tmpl.interpolator if tmpl else "@android:interpolator/fast_out_slow_in")
        self.state.doc.blocks.append(nb)
        self.state.commit()
        self.state.select_block(nb.id)

    def wheelEvent(self, e):
        dy = e.angleDelta().y()
        dx = e.angleDelta().x()
        mods = e.modifiers()
        if mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier):
            anchor = self.t_at(e.position().x())
            self.hzoom = max(0.2, min(200.0, self.hzoom * (1.15 if dy > 0 else 1 / 1.15)))
            self.hoff = max(0.0, anchor - (e.position().x() - LABEL_W - 8) / self.px_per_ms())
        elif mods & Qt.KeyboardModifier.ShiftModifier or abs(dx) > abs(dy):
            delta = dx if abs(dx) > abs(dy) else dy
            self.hoff = max(0.0, self.hoff - delta / self.px_per_ms() * 0.5)
        else:
            max_off = max(0, len(self._rows) * ROW_H - (self.height() - RULER_H))
            self.voff = int(max(0, min(max_off, self.voff - dy / 2)))
        self.update()

    def reset_view(self):
        self.hzoom, self.hoff = 1.0, 0.0
        self.update()

    def _tip(self, b: AnimBlock) -> str:
        rep = "∞" if b.infinite else str(b.repeat_count)
        lines = [f"{b.target}.{b.prop}", f"start {b.start} ms, duration {b.duration} ms",
                 f"repeat {rep} ({b.repeat_mode})", f"interpolator {b.interpolator or '(default)'}"]
        if b.keyframes:
            lines.append(f"{len(b.keyframes)} keyframes")
        lines += ["⚠ " + x for x in animation.block_problems(self.state.doc, b)]
        lines.append("Drag to move, drag the right edge to change duration (Alt = 1 ms steps)")
        return "\n".join(lines)

    def _context(self, b: AnimBlock, gpos):
        m = QMenu(self)
        m.addAction("Duplicate after", lambda: self._duplicate(b))
        m.addAction("Move to playhead", lambda: self._move_to_playhead(b))
        m.addSeparator()
        m.addAction("Delete", lambda: self._delete(b))
        m.exec(gpos)

    def _duplicate(self, b: AnimBlock):
        nb = copy.deepcopy(b)
        nb.id = new_id()
        nb.group = None
        nb.comment = None
        if not b.infinite:
            nb.start = int(b.end)
            nb.value_from, nb.value_to = b.value_to, b.value_from
        self.state.doc.blocks.append(nb)
        self.state.commit()
        self.state.select_block(nb.id)

    def _move_to_playhead(self, b: AnimBlock):
        b.start = int(round(self.state.time))
        self.state.commit()

    def _delete(self, b: AnimBlock):
        self.state.doc.blocks = [x for x in self.state.doc.blocks if x is not b]
        self.state.commit()


class Player(QWidget):
    """Transport bar: play / pause / rewind, loop, speed and preview duration."""

    playingChanged = pyqtSignal(bool)

    def __init__(self, state: EditorState, timeline: Timeline, parent=None):
        super().__init__(parent)
        self.state = state
        self.timeline = timeline
        self.timer = QTimer(self)
        self.timer.setInterval(15)
        self.timer.timeout.connect(self._tick)
        self.clock = QElapsedTimer()

        h = QHBoxLayout(self)
        h.setContentsMargins(4, 2, 4, 2)
        self.rew = QToolButton()
        self.rew.setText("⏮")
        self.rew.setToolTip("Rewind (Home)")
        self.rew.clicked.connect(lambda: self.state.set_time(0))
        self.play = QPushButton("▶ Play")
        self.play.setToolTip("Play / pause (Space)")
        self.play.clicked.connect(self.toggle)
        self.end = QToolButton()
        self.end.setText("⏭")
        self.end.clicked.connect(lambda: self.state.set_time(self.state.doc.duration()))
        self.loop = QCheckBox("Loop")
        self.loop.setChecked(True)
        self.speed = QComboBox()
        for s in ("0.1x", "0.25x", "0.5x", "1x", "2x"):
            self.speed.addItem(s, float(s[:-1]))
        self.speed.setCurrentIndex(3)
        self.dur = QSpinBox()
        self.dur.setRange(0, 600000)
        self.dur.setSingleStep(100)
        self.dur.setSuffix(" ms")
        self.dur.setSpecialValueText("auto")
        self.dur.setToolTip("Preview length (auto = until the last block ends, or one cycle of repeating blocks)")
        self.dur.setKeyboardTracking(False)
        self.dur.valueChanged.connect(self._set_duration)
        fit = QToolButton()
        fit.setText("Fit")
        fit.setToolTip("Reset timeline zoom")
        fit.clicked.connect(timeline.reset_view)
        for w in (self.rew, self.play, self.end, self.loop, QLabel("Speed"), self.speed, QLabel("Preview length"),
                  self.dur, fit):
            h.addWidget(w)
        h.addStretch(1)
        self.hint = QLabel("Ctrl+wheel: zoom · Shift+wheel: pan · double-click a row: add block")
        self.hint.setStyleSheet("color:#888;")
        h.addWidget(self.hint)
        state.documentReplaced.connect(self._sync)
        state.documentChanged.connect(self._sync)
        self._sync()

    def _sync(self):
        self.dur.blockSignals(True)
        self.dur.setValue(self.state.doc.preview_duration or 0)
        self.dur.blockSignals(False)

    def _set_duration(self, v: int):
        self.state.doc.preview_duration = v or None
        self.state.commit()

    def is_playing(self) -> bool:
        return self.timer.isActive()

    def toggle(self):
        if self.timer.isActive():
            self.timer.stop()
            self.play.setText("▶ Play")
        else:
            if self.state.time >= self.state.doc.duration():
                self.state.set_time(0)
            self.clock.start()
            self.timer.start()
            self.play.setText("⏸ Pause")
        self.playingChanged.emit(self.timer.isActive())

    def _tick(self):
        dt = self.clock.restart() * float(self.speed.currentData())
        t = self.state.time + dt
        d = self.state.doc.duration()
        if t >= d:
            if self.loop.isChecked() and d > 0:
                t = t % d
            else:
                t = d
                self.toggle()
        self.state.set_time(t)


class TimelinePanel(QWidget):
    def __init__(self, state: EditorState, parent=None):
        super().__init__(parent)
        self.timeline = Timeline(state)
        self.player = Player(state, self.timeline)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        v.addWidget(self.player)
        v.addWidget(self.timeline, 1)
