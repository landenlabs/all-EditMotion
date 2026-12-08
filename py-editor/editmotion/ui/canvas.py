"""Canvas preview: renders the drawable at the current time, click to select."""
from __future__ import annotations

import copy

from PyQt6.QtCore import QEvent, QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen, QTransform
from PyQt6.QtWidgets import QWidget

from .. import contours
from .. import transform as xform
from ..render import DrawnShape, path_from_data, render_image
from .state import EditorState

BACKGROUNDS = {"checker": None, "dark": QColor(40, 40, 46), "light": QColor(250, 250, 250),
               "grey": QColor(128, 128, 128)}


class Canvas(QWidget):
    def __init__(self, state: EditorState, parent=None):
        super().__init__(parent)
        self.state = state
        self.zoom = 1.0          # multiplier on top of fit-to-window
        self.background = "dark"
        self.show_outline = True
        self.show_grid = False
        self._shapes: list[DrawnShape] = []
        self._art = QRectF()
        self.setMinimumSize(200, 200)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        state.documentChanged.connect(self.update)
        state.selectionChanged.connect(self.update)
        state.timeChanged.connect(self.update)
        state.contourChanged.connect(self.update)

    # ------------------------------------------------------------ geometry
    def artboard(self) -> QRectF:
        vw, vh = self.state.doc.viewport
        margin = 24
        avail_w, avail_h = max(10, self.width() - 2 * margin), max(10, self.height() - 2 * margin)
        s = min(avail_w / vw, avail_h / vh) * self.zoom
        w, h = vw * s, vh * s
        return QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)

    def set_zoom(self, z: float):
        self.zoom = max(0.1, min(40.0, z))
        self.update()

    # ------------------------------------------------------------ paint
    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(30, 30, 34))
        art = self.artboard()
        self._art = art
        bg = BACKGROUNDS.get(self.background)
        if bg is None:
            self._checker(p, art)
        else:
            p.fillRect(art, bg)
        dpr = self.devicePixelRatioF()
        w, h = max(1, round(art.width() * dpr)), max(1, round(art.height() * dpr))
        shapes: list[DrawnShape] = []
        if w * h <= 40_000_000:
            img = render_image(self.state.doc, w, h, ov=self.state.overrides(), shapes=shapes,
                               hidden=self.state.hidden)
            img.setDevicePixelRatio(dpr)
            p.drawImage(art.topLeft(), img)
        self._shapes = shapes
        if self.show_grid:
            self._grid(p, art)
        p.setPen(QPen(QColor(90, 90, 100), 1))
        p.drawRect(art)
        self._selection(p, art, dpr)
        p.end()

    def _checker(self, p: QPainter, r: QRectF):
        p.save()
        p.setClipRect(r)
        p.fillRect(r, QColor(255, 255, 255))
        s = 10
        c = QColor(220, 220, 220)
        y = r.top()
        row = 0
        while y < r.bottom():
            x = r.left() + (s if row % 2 else 0)
            while x < r.right():
                p.fillRect(QRectF(x, y, s, s), c)
                x += 2 * s
            y += s
            row += 1
        p.restore()

    def _grid(self, p: QPainter, art: QRectF):
        vw, vh = self.state.doc.viewport
        sx = art.width() / vw
        if sx < 6:
            return
        p.save()
        p.setPen(QPen(QColor(128, 128, 128, 60), 1))
        for i in range(1, int(vw)):
            x = art.left() + i * sx
            p.drawLine(QPointF(x, art.top()), QPointF(x, art.bottom()))
        for j in range(1, int(vh)):
            y = art.top() + j * art.height() / vh
            p.drawLine(QPointF(art.left(), y), QPointF(art.right(), y))
        p.restore()

    def _to_widget(self, art: QRectF, dpr: float) -> QTransform:
        return QTransform.fromScale(1 / dpr, 1 / dpr) * QTransform.fromTranslate(art.left(), art.top())

    def _selection(self, p: QPainter, art: QRectF, dpr: float):
        if not self.show_outline:
            return
        sel = self.state.layer()
        if sel is None or sel.kind == "vector":
            return
        ids = {l.id for l in sel.walk()}
        tr = self._to_widget(art, dpr)
        path = QPainterPath()
        for s in self._shapes:
            if s.layer_id in ids:
                path.addPath(tr.map(s.path))
        if path.isEmpty():
            return
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(0, 200, 255), 1.5, Qt.PenStyle.DashLine))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        p.setPen(QPen(QColor(0, 200, 255, 120), 1))
        p.drawRect(path.boundingRect())
        shape = next((s for s in self._shapes if s.layer_id == sel.id), None)
        if shape is not None and shape.matrix is not None and sel.kind in ("path", "clip-path"):
            cs = contours.of(sel)
            ci = self.state.contour
            if ci is not None and ci < len(cs):
                cp = tr.map(shape.matrix.map(path_from_data(cs[ci])))
                p.setPen(QPen(QColor(255, 150, 0), 2.5))
                p.drawPath(cp)
                p.setPen(QPen(QColor(255, 150, 0, 140), 1))
                p.drawRect(cp.boundingRect())
            if self.state.move_matching:
                keys = {contours.key(cs[ci])} if ci is not None and ci < len(cs) else {contours.key(c) for c in cs}
                p.setPen(QPen(QColor(255, 80, 200), 1.5, Qt.PenStyle.DotLine))
                for other, i in contours.find_matches(self.state.doc, sel, keys):
                    osh = next((s for s in self._shapes if s.layer_id == other.id), None)
                    if osh is not None and osh.matrix is not None:
                        p.drawPath(tr.map(osh.matrix.map(path_from_data(contours.of(other)[i]))))
        p.restore()

    def _contour_at(self, layer, pt) -> int | None:
        """Index of the contour of `layer` under device point pt (topmost first)."""
        from PyQt6.QtGui import QPainterPathStroker
        shape = next((s for s in self._shapes if s.layer_id == layer.id), None)
        if shape is None or shape.matrix is None:
            return None
        stroker = QPainterPathStroker()
        stroker.setWidth(10 * self.devicePixelRatioF())
        cs = contours.of(layer)
        for i in range(len(cs) - 1, -1, -1):
            qp = shape.matrix.map(path_from_data(cs[i]))
            if stroker.createStroke(qp).contains(pt) or (layer.get("fillColor") and qp.contains(pt)):
                return i
        return None

    # ------------------------------------------------------------ input
    def mousePressEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        self._drag = None
        dpr = self.devicePixelRatioF()
        inv, _ = self._to_widget(self._art, dpr).inverted()
        pt = inv.map(e.position())
        hit = next((s.layer_id for s in reversed(self._shapes) if not s.hit.isEmpty() and s.hit.contains(pt)), None)
        doc = self.state.doc
        if hit is None:
            self.state.select_layer(doc.root.id)
            return
        sel = self.state.layer()
        if sel is not None and sel.id == hit and sel.kind in ("path", "clip-path") and len(contours.of(sel)) > 1:
            # Second click on a multi-contour path picks the contour under the cursor.
            self.state.set_contour(self._contour_at(sel, pt))
            target = sel
        elif sel is not None and sel.kind != "vector" and hit in {l.id for l in sel.walk()}:
            # Clicking a shape inside the selected group drags the whole group.
            target = sel
        else:
            target = doc.find(hit)
            self.state.select_layer(hit)
        lin = xform.parent_matrix(doc, target, self.state.overrides())
        inv_m = xform.mat_invert((lin[0], lin[1], lin[2], lin[3], 0.0, 0.0))
        vw, vh = doc.viewport
        if inv_m is not None and self._art.width() > 0:
            self._drag = {"start": e.position(), "base": copy.deepcopy(doc), "id": target.id, "inv": inv_m,
                          "contour": self.state.contour if target.id == self.state.layer_id else None,
                          "scale": (self._art.width() / vw, self._art.height() / vh), "moved": False}

    def mouseMoveEvent(self, e):
        d = getattr(self, "_drag", None)
        if d is None:
            return
        delta = e.position() - d["start"]
        if not d["moved"] and abs(delta.x()) + abs(delta.y()) < 4:
            return
        vx, vy = delta.x() / d["scale"][0], delta.y() / d["scale"][1]
        if e.modifiers() & Qt.KeyboardModifier.ShiftModifier:  # constrain to one axis
            if abs(vx) > abs(vy):
                vy = 0.0
            else:
                vx = 0.0
        dx, dy = xform.mat_apply(d["inv"], vx, vy)
        doc = copy.deepcopy(d["base"])
        layer = doc.find(d["id"])
        if layer is None:
            return
        try:
            contours.apply_to_selection(doc, layer, d["contour"], dx=round(dx, 2), dy=round(dy, 2),
                                        move_matching=self.state.move_matching)
        except contours.ContourError:
            return
        d["moved"] = True
        self.setCursor(Qt.CursorShape.SizeAllCursor)
        self.state.replace_live(doc)

    def mouseReleaseEvent(self, e):
        d = getattr(self, "_drag", None)
        self._drag = None
        self.unsetCursor()
        if d and d["moved"]:
            self.state.commit()

    ARROWS = {Qt.Key.Key_Left: (-1, 0), Qt.Key.Key_Right: (1, 0), Qt.Key.Key_Up: (0, -1), Qt.Key.Key_Down: (0, 1)}

    def event(self, e):
        # Let arrow keys nudge the selection instead of triggering the global time-step shortcuts.
        if e.type() == QEvent.Type.ShortcutOverride and e.key() in self.ARROWS:
            layer = self.state.layer()
            if layer is not None and layer.kind != "vector":
                e.accept()
                return True
        return super().event(e)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape and self.state.contour is not None:
            self.state.set_contour(None)
            return
        step = self.ARROWS.get(e.key())
        layer = self.state.layer()
        if step is None or layer is None or layer.kind == "vector":
            return super().keyPressEvent(e)
        mods = e.modifiers()
        amount = 10.0 if mods & Qt.KeyboardModifier.ShiftModifier else \
            0.1 if mods & Qt.KeyboardModifier.AltModifier else 1.0
        try:
            contours.apply_to_selection(self.state.doc, layer, self.state.contour, dx=step[0] * amount,
                                        dy=step[1] * amount, move_matching=self.state.move_matching)
        except contours.ContourError:
            return
        self.state.commit()

    def wheelEvent(self, e):
        d = e.angleDelta().y()
        if d:
            self.set_zoom(self.zoom * (1.15 if d > 0 else 1 / 1.15))

    def mouseDoubleClickEvent(self, e):
        self.set_zoom(1.0)
