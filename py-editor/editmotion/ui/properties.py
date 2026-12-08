"""Property inspector for the selected layer or animation block."""
from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor, QKeySequence, QShortcut
from PyQt6.QtWidgets import (QCheckBox, QInputDialog, QListWidget, QListWidgetItem, QMenu, QColorDialog, QComboBox, QDoubleSpinBox, QFormLayout, QFrame,
                             QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox, QPlainTextEdit,
                             QPushButton, QScrollArea, QSpinBox, QTableWidget, QTableWidgetItem, QToolButton,
                             QVBoxLayout, QWidget)

from .. import animation, colors, interpolators, pathdata
from .. import contours
from .. import transform as xform
from ..model import PROP_SPECS, AnimBlock, Keyframe, Layer, fmt_float, spec
from .state import EditorState

VT_TYPE = {"floatType": "float", "intType": "float", "colorType": "color", "pathType": "path"}


# =========================================================================== value editors

class FloatEdit(QDoubleSpinBox):
    committed = pyqtSignal(object)

    def __init__(self, value=0.0, step=0.1):
        super().__init__()
        self.setRange(-1e7, 1e7)
        self.setDecimals(4)
        self.setSingleStep(step)
        self.setKeyboardTracking(False)
        self.setValue(float(value or 0))
        self.valueChanged.connect(lambda v: self.committed.emit(float(v)))

    def textFromValue(self, v):
        return fmt_float(round(v, 4))

    def set_value(self, v):
        self.blockSignals(True)
        try:
            self.setValue(float(v))
        except (TypeError, ValueError):
            self.setValue(0.0)
        self.blockSignals(False)


class ColorEdit(QWidget):
    committed = pyqtSignal(object)

    def __init__(self, value=None):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.swatch = QToolButton()
        self.swatch.setFixedWidth(28)
        self.swatch.clicked.connect(self._pick)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("none")
        self.edit.editingFinished.connect(self._typed)
        lay.addWidget(self.swatch)
        lay.addWidget(self.edit, 1)
        self.set_value(value)

    def set_value(self, v):
        self._value = v
        if not self.edit.hasFocus():
            self.edit.setText(v or "")
        c = colors.parse(v) if v else None
        if c:
            self.swatch.setStyleSheet(f"background: rgba({c[1]},{c[2]},{c[3]},{c[0]}); border: 1px solid #888;")
            self.swatch.setText("")
        else:
            self.swatch.setStyleSheet("")
            self.swatch.setText("∅")

    def _typed(self):
        t = self.edit.text().strip() or None
        if t != self._value:
            if t and not colors.is_valid(t) and not t.startswith(("@", "?")):
                self.edit.setStyleSheet("color: #ff6060;")
                return
            self.edit.setStyleSheet("")
            self.set_value(t)
            self.committed.emit(t)

    def _pick(self):
        c = colors.parse(self._value) or (255, 0, 0, 0)
        q = QColorDialog.getColor(QColor(c[1], c[2], c[3], c[0]), self, "Color",
                                  QColorDialog.ColorDialogOption.ShowAlphaChannel)
        if q.isValid():
            v = colors.fmt((q.alpha(), q.red(), q.green(), q.blue()))
            self.set_value(v)
            self.committed.emit(v)


class PathEdit(QPlainTextEdit):
    committed = pyqtSignal(object)

    def __init__(self, value=""):
        super().__init__()
        self.setFixedHeight(72)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.setPlainText(value or "")
        self._value = value or ""
        sc = QShortcut(QKeySequence("Ctrl+Return"), self)
        sc.activated.connect(self._apply)
        self.setToolTip("Path data. Applied when the field loses focus or on Ctrl+Enter.")

    def focusOutEvent(self, e):
        self._apply()
        super().focusOutEvent(e)

    def _apply(self):
        t = " ".join(self.toPlainText().split())
        if t == self._value:
            return
        if t and not pathdata.is_valid(t):
            self.setStyleSheet("color: #ff6060;")
            return
        self.setStyleSheet("")
        self._value = t
        self.committed.emit(t)

    def set_value(self, v):
        v = v or ""
        if v != self._value and not self.hasFocus():
            self._value = v
            self.setPlainText(v)


class EnumEdit(QComboBox):
    committed = pyqtSignal(object)

    def __init__(self, choices, value):
        super().__init__()
        self.addItems(list(choices))
        self.set_value(value)
        self.currentTextChanged.connect(lambda t: self.committed.emit(t))

    def set_value(self, v):
        self.blockSignals(True)
        i = self.findText(str(v))
        if i < 0:
            self.addItem(str(v))
            i = self.count() - 1
        self.setCurrentIndex(i)
        self.blockSignals(False)


class StrEdit(QLineEdit):
    committed = pyqtSignal(object)

    def __init__(self, value=""):
        super().__init__(value or "")
        self.editingFinished.connect(lambda: self.committed.emit(self.text().strip()))

    def set_value(self, v):
        if not self.hasFocus():
            self.setText(v or "")


def make_editor(ptype: str, value, choices=()):
    if ptype == "float":
        return FloatEdit(value)
    if ptype == "color":
        return ColorEdit(value)
    if ptype == "path":
        return PathEdit(value)
    if ptype in ("enum", "bool"):
        return EnumEdit(choices, value)
    return StrEdit(value if isinstance(value, str) else ("" if value is None else str(value)))


# =========================================================================== panel

class PropertiesPanel(QScrollArea):
    requestMorphFix = pyqtSignal()

    def __init__(self, state: EditorState, parent=None):
        super().__init__(parent)
        self.state = state
        self.setWidgetResizable(True)
        self.setMinimumWidth(300)
        self._editors: dict[str, object] = {}
        self._labels: dict[str, QLabel] = {}
        self._mode = None
        self._block_widgets: dict = {}
        state.selectionChanged.connect(self.rebuild)
        state.documentReplaced.connect(self.rebuild)
        state.documentChanged.connect(self.refresh)
        state.timeChanged.connect(lambda _: self._refresh_live())
        state.contourChanged.connect(self._on_contour_changed)
        self.rebuild()

    # ------------------------------------------------------------ build
    def rebuild(self):
        self._editors.clear()
        self._labels.clear()
        self._block_widgets = {}
        self._xf = {}
        self._contour_list = None
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(8, 8, 8, 8)
        block = self.state.block()
        layer = self.state.layer()
        if block is not None:
            self._mode = ("block", block.id)
            self._build_block(v, block)
        elif layer is not None:
            self._mode = ("layer", layer.id)
            self._build_layer(v, layer)
        else:
            self._mode = None
            v.addWidget(QLabel("Select a layer or an animation block."))
        v.addStretch(1)
        self.setWidget(w)

    def _title(self, v, text, sub=""):
        t = QLabel(f"<b>{text}</b>" + (f"<br><span style='color:#999'>{sub}</span>" if sub else ""))
        t.setTextFormat(Qt.TextFormat.RichText)
        v.addWidget(t)
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        v.addWidget(line)

    def _build_layer(self, v, layer: Layer):
        self._title(v, layer.display_name(), {"vector": "Vector (root)", "group": "Group", "path": "Path",
                                              "clip-path": "Clip path"}[layer.kind])
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        v.addLayout(form)
        animated = {b.prop for b in self.state.doc.blocks if layer.name and b.target == layer.name}
        for sp in PROP_SPECS[layer.kind]:
            ed = make_editor(sp.type, layer.get(sp.name) if sp.name != "name" else layer.name, sp.choices)
            ed.committed.connect(lambda val, p=sp.name: self._set_layer_prop(p, val))
            self._editors[sp.name] = ed
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 0, 0, 0)
            h.addWidget(ed, 1)
            if sp.animatable:
                b = QToolButton()
                b.setText("⏱")
                b.setToolTip(f"Animate {sp.name} starting at the current time")
                b.clicked.connect(lambda _=False, p=sp.name: self._add_block(p))
                h.addWidget(b)
            label = QLabel(sp.name)
            if sp.name in animated:
                label.setStyleSheet("color: #ffc45a;")
                label.setToolTip("Animated - the field shows the static value; the preview shows the animated one")
            self._labels[sp.name] = label
            form.addRow(label, row)
        extra = [k for k in layer.props if spec(layer.kind, k) is None]
        if extra:
            v.addWidget(QLabel("<i>Other attributes (kept as is):</i>"))
            f2 = QFormLayout()
            v.addLayout(f2)
            for k in extra:
                ed = StrEdit(str(layer.props[k]))
                ed.committed.connect(lambda val, p=k: self._set_layer_prop(p, val))
                f2.addRow(k, ed)
        self.live = QLabel()
        self.live.setStyleSheet("color: #999;")
        self.live.setWordWrap(True)
        v.addWidget(self.live)
        if layer.kind in ("path", "clip-path"):
            self._build_contours(v, layer)
        self._build_transform(v, layer)
        if layer.kind == "path":
            row = QHBoxLayout()
            rb = QPushButton("Reverse direction")
            rb.setToolTip("Reverse the drawing direction (affects trim path and morph matching)")
            rb.clicked.connect(self._reverse_path)
            row.addWidget(rb)
            row.addStretch(1)
            v.addLayout(row)
        self._refresh_live()

    # ------------------------------------------------------------ move / resize
    lock_aspect = True
    anchor = "center"
    scale_strokes = True
    nudge_step = 1.0

    def _build_transform(self, v, layer: Layer):
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        v.addWidget(line)
        where = "viewport" if self.state.doc.parent_of(layer) in (None, self.state.doc.root) else "parent group"
        t = QLabel()
        t.setTextFormat(Qt.TextFormat.RichText)
        self._xf_where = where
        self._xf_title = t
        v.addWidget(t)
        T = self._xf = {}
        grid = QFormLayout()
        grid.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        v.addLayout(grid)
        r1, r2 = QHBoxLayout(), QHBoxLayout()
        for key, row in (("x", r1), ("y", r1), ("w", r2), ("h", r2)):
            ed = FloatEdit(0.0, 0.5)
            ed.setMinimum(0.0 if key in "wh" else -1e7)
            ed.committed.connect(lambda val, k=key: self._xf_edit(k, val))
            lab = QLabel(key.upper())
            lab.setFixedWidth(14)
            row.addWidget(lab)
            row.addWidget(ed, 1)
            T[key] = ed
        lock = QToolButton()
        lock.setCheckable(True)
        lock.setChecked(PropertiesPanel.lock_aspect)
        lock.setText("🔒" if PropertiesPanel.lock_aspect else "🔓")
        lock.setToolTip("Lock aspect ratio when changing W or H")
        lock.toggled.connect(lambda on: (setattr(PropertiesPanel, "lock_aspect", on),
                                         lock.setText("🔒" if on else "🔓")))
        r2.addWidget(lock)
        grid.addRow("Origin", r1)
        grid.addRow("Size", r2)

        opts = QHBoxLayout()
        anchor = QComboBox()
        anchor.addItem("Scale from center", "center")
        anchor.addItem("Scale from top-left", "top-left")
        anchor.setCurrentIndex(max(0, anchor.findData(PropertiesPanel.anchor)))
        anchor.currentIndexChanged.connect(lambda i: setattr(PropertiesPanel, "anchor", anchor.itemData(i)))
        strokes = QCheckBox("Scale strokes")
        strokes.setChecked(PropertiesPanel.scale_strokes)
        strokes.toggled.connect(lambda on: setattr(PropertiesPanel, "scale_strokes", on))
        opts.addWidget(anchor)
        opts.addWidget(strokes)
        opts.addStretch(1)
        v.addLayout(opts)

        nudge = QHBoxLayout()
        nudge.addWidget(QLabel("Move by"))
        step = QDoubleSpinBox()
        step.setRange(0.01, 1000)
        step.setDecimals(2)
        step.setValue(PropertiesPanel.nudge_step)
        step.valueChanged.connect(lambda val: setattr(PropertiesPanel, "nudge_step", val))
        nudge.addWidget(step)
        for text, ddx, ddy in (("←", -1, 0), ("→", 1, 0), ("↑", 0, -1), ("↓", 0, 1)):
            b = QToolButton()
            b.setText(text)
            b.setToolTip(f"Move {text} by the step (arrow keys on the canvas: 1, Shift 10, Alt 0.1)")
            b.clicked.connect(lambda _=False, a=ddx, c=ddy: self.move_selected(a * PropertiesPanel.nudge_step,
                                                                                c * PropertiesPanel.nudge_step))
            nudge.addWidget(b)
        center = QToolButton()
        center.setText("Center")
        center.setToolTip("Center the layer in the viewport")
        center.clicked.connect(self._center)
        nudge.addWidget(center)
        nudge.addStretch(1)
        v.addLayout(nudge)
        link = QCheckBox("Also move identical copies in other paths")
        link.setToolTip("E.g. move a wind streak and its faint guide contour together. "
                        "Copies are outlined in pink on the canvas.")
        link.setChecked(self.state.move_matching)
        link.toggled.connect(self._set_move_matching)
        v.addWidget(link)
        self._refresh_xf()

    def _set_move_matching(self, on: bool):
        self.state.move_matching = on
        self.state.contourChanged.emit()  # repaint outlines

    # ------------------------------------------------------------ contours
    def _build_contours(self, v, layer: Layer):
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        v.addWidget(line)
        t = QLabel("<b>Contours</b> <span style='color:#999'>(separate shapes in this path)</span>")
        t.setTextFormat(Qt.TextFormat.RichText)
        v.addWidget(t)
        lst = QListWidget()
        lst.setMaximumHeight(110)
        lst.setToolTip("Select a contour to move, resize, duplicate, reorder or delete just that shape.\n"
                       "On the canvas: click the selected path again to pick the contour under the cursor; "
                       "Esc clears.")
        self._contour_list = lst
        self._fill_contours()
        lst.currentRowChanged.connect(lambda r: self.state.set_contour(r if r >= 0 else None))
        v.addWidget(lst)
        row = QHBoxLayout()

        def btn(text, tip, fn):
            b = QToolButton()
            b.setText(text)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            row.addWidget(b)
            return b

        add = QToolButton()
        add.setText("+ Add")
        add.setToolTip("Add a contour")
        add.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(add)
        menu.addAction("Short line at the center", self._contour_add_line)
        menu.addAction("From path data…", self._contour_add_text)
        others = [l for l in self.state.doc.root.walk() if l.kind in ("path", "clip-path") and l is not layer
                  and l.get("pathData")]
        if others:
            sub = menu.addMenu("Copy of path")
            for o in others:
                sub.addAction(o.display_name(), lambda o=o: self._contour_add(o.get("pathData")))
        add.setMenu(menu)
        row.addWidget(add)
        btn("⧉", "Duplicate the selected contour (offset by the move step)", self._contour_dup)
        btn("✕", "Delete the selected contour", self._contour_delete)
        btn("↑", "Move the contour earlier in the path (trim paths only trim the first contour)",
            lambda: self._contour_reorder(-1))
        btn("↓", "Move the contour later in the path", lambda: self._contour_reorder(1))
        btn("Split", "Turn every contour into its own path layer", self._contour_split)
        row.addStretch(1)
        v.addLayout(row)

    def _fill_contours(self):
        lst = getattr(self, "_contour_list", None)
        layer = self.state.layer()
        if lst is None or layer is None:
            return
        try:
            lst.blockSignals(True)
            lst.clear()
            for i, c in enumerate(contours.of(layer)):
                bb = contours.bounds(layer, i)
                pos = f"x {bb[0]:.4g}, y {bb[1]:.4g}, {bb[2] - bb[0]:.4g}×{bb[3] - bb[1]:.4g}" if bb else ""
                it = QListWidgetItem(f"{i + 1}.  {pos}   {c[:40]}{'…' if len(c) > 40 else ''}")
                it.setToolTip(c)
                lst.addItem(it)
            lst.setCurrentRow(self.state.contour if self.state.contour is not None else -1)
            lst.blockSignals(False)
        except RuntimeError:
            pass

    def _on_contour_changed(self):
        self._fill_contours()
        self._refresh_xf()

    def _contour_op(self, fn):
        layer = self.state.layer()
        if layer is None:
            return
        try:
            result = fn(self.state.doc, layer)
        except (contours.ContourError, pathdata.PathError) as e:
            QMessageBox.warning(self, "Contours", str(e))
            return
        self.state.commit()
        return result

    def _contour_add(self, d: str):
        i = self._contour_op(lambda doc, l: contours.add(doc, l, d))
        if i is not None:
            self.state.set_contour(i)

    def _contour_add_line(self):
        layer = self.state.layer()
        vw, vh = self.state.doc.viewport
        bb = xform.bounds(layer) if layer else None
        cx, cy = ((bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2) if bb else (vw / 2, vh / 2)
        w = vw / 4
        self._contour_add(f"M{pathdata.fmt_num(cx - w / 2)},{pathdata.fmt_num(cy)}H{pathdata.fmt_num(cx + w / 2)}")

    def _contour_add_text(self):
        d, ok = QInputDialog.getMultiLineText(self, "Add contour", "Path data (e.g. M4,40H30):")
        if ok and d.strip():
            self._contour_add(" ".join(d.split()))

    def _contour_dup(self):
        i = self.state.contour
        if i is None:
            return
        st = PropertiesPanel.nudge_step
        j = self._contour_op(lambda doc, l: contours.duplicate(doc, l, i, st, st))
        if j is not None:
            self.state.set_contour(j)

    def _contour_delete(self):
        i = self.state.contour
        layer = self.state.layer()
        if i is None or layer is None:
            return
        if len(contours.of(layer)) <= 1:
            QMessageBox.information(self, "Contours", "This is the path's only contour; delete the layer instead.")
            return
        self.state.contour = None
        self._contour_op(lambda doc, l: contours.delete(doc, l, i))
        self.state.contourChanged.emit()

    def _contour_reorder(self, delta: int):
        i = self.state.contour
        if i is None:
            return
        j = self._contour_op(lambda doc, l: contours.reorder(doc, l, i, delta))
        if j is not None:
            self.state.contour = j
            self.state.contourChanged.emit()

    def _contour_split(self):
        layer = self.state.layer()
        if layer is None:
            return
        new = self._contour_op(lambda doc, l: contours.split_into_layers(doc, l))
        if new:
            self.state.contour = None
            self.state.selectionChanged.emit()

    def _refresh_xf(self):
        T = getattr(self, "_xf", None)
        layer = self.state.layer()
        if not T or layer is None:
            return
        bb = contours.selection_bounds(layer, self.state.contour)
        try:
            ci = self.state.contour
            what = f"contour {ci + 1}" if ci is not None else "layer"
            self._xf_title.setText(f"<b>Position &amp; size</b> of {what} "
                                   f"<span style='color:#999'>({self._xf_where} units)</span>")
            for k in T.values():
                k.setEnabled(bb is not None)
            if bb is None:
                return
            vals = {"x": bb[0], "y": bb[1], "w": bb[2] - bb[0], "h": bb[3] - bb[1]}
            for k, ed in T.items():
                if not ed.hasFocus():
                    ed.set_value(round(vals[k], 3))
        except RuntimeError:
            pass

    def move_selected(self, dx: float, dy: float):
        layer = self.state.layer()
        if layer is None or (dx == 0 and dy == 0):
            return
        self._apply(layer, dx=dx, dy=dy)

    def _apply(self, layer, **kw) -> bool:
        try:
            notes = contours.apply_to_selection(self.state.doc, layer, self.state.contour,
                                                move_matching=self.state.move_matching,
                                                scale_strokes=PropertiesPanel.scale_strokes, **kw)
        except (contours.ContourError, pathdata.PathError) as e:
            QMessageBox.warning(self, "Move / resize", str(e))
            return False
        self.state.commit()
        self._fill_contours()
        if notes:
            QMessageBox.information(self, "Move / resize", "\n".join("• " + n for n in notes))
        return True

    def _center(self):
        doc = self.state.doc
        layer = self.state.layer()
        bb = contours.selection_bounds(layer, self.state.contour) if layer else None
        if bb is None:
            return
        inv = xform.mat_invert(xform.parent_matrix(doc, layer))
        if inv is None:
            return
        vw, vh = doc.viewport
        cx, cy = xform.mat_apply(inv, vw / 2, vh / 2)
        self.move_selected(round(cx - (bb[0] + bb[2]) / 2, 4), round(cy - (bb[1] + bb[3]) / 2, 4))

    def _xf_edit(self, key: str, val: float):
        layer = self.state.layer()
        bb = contours.selection_bounds(layer, self.state.contour) if layer else None
        if bb is None:
            return
        x0, y0, x1, y1 = bb
        w, h = x1 - x0, y1 - y0
        if key == "x":
            self.move_selected(val - x0, 0)
            return
        if key == "y":
            self.move_selected(0, val - y0)
            return
        kx = ky = 1.0
        if key == "w":
            if w <= 1e-9:
                self._refresh_xf()
                return
            kx = val / w
            ky = kx if PropertiesPanel.lock_aspect else 1.0
        else:
            if h <= 1e-9:
                self._refresh_xf()
                return
            ky = val / h
            kx = ky if PropertiesPanel.lock_aspect else 1.0
        if kx <= 0 or ky <= 0 or (kx == 1 and ky == 1):
            self._refresh_xf()
            return
        if PropertiesPanel.anchor == "center":
            ax, ay = (x0 + x1) / 2, (y0 + y1) / 2
        else:
            ax, ay = x0, y0
        self._apply(layer, kx=kx, ky=ky, ax=ax, ay=ay)

    def _build_block(self, v, b: AnimBlock):
        doc = self.state.doc
        self._title(v, f"{b.target} · {b.prop}", f"{b.value_type}")
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        v.addLayout(form)
        W = self._block_widgets

        start = QSpinBox()
        start.setRange(0, 10_000_000)
        start.setSuffix(" ms")
        start.setSingleStep(10)
        start.setKeyboardTracking(False)
        start.setValue(int(b.start))
        start.valueChanged.connect(lambda val: self._set_block("start", int(val)))
        form.addRow("Start offset", start)
        W["start"] = start

        dur = QSpinBox()
        dur.setRange(0, 10_000_000)
        dur.setSuffix(" ms")
        dur.setSingleStep(10)
        dur.setKeyboardTracking(False)
        dur.setValue(int(b.duration))
        dur.valueChanged.connect(lambda val: self._set_block("duration", int(val)))
        form.addRow("Duration", dur)
        W["duration"] = dur

        interp = QComboBox()
        interp.setEditable(True)
        interp.addItem("(default: accelerate_decelerate)", None)
        for name in interpolators.CHOICES:
            interp.addItem(name, name)
        if b.interpolator and interp.findData(b.interpolator) < 0:
            interp.addItem(b.interpolator, b.interpolator)
        interp.setCurrentIndex(max(0, interp.findData(b.interpolator)))
        interp.activated.connect(lambda i: self._set_block("interpolator", interp.itemData(i)))
        interp.lineEdit().editingFinished.connect(
            lambda: self._set_block("interpolator", interp.currentData() if interp.currentIndex() >= 0 and
                                    interp.currentText() == interp.itemText(interp.currentIndex())
                                    else (interp.currentText().strip() or None)))
        form.addRow("Interpolator", interp)

        rep = QSpinBox()
        rep.setRange(-1, 100000)
        rep.setSpecialValueText("infinite")
        rep.setKeyboardTracking(False)
        rep.setValue(b.repeat_count)
        rep.valueChanged.connect(lambda val: self._set_block("repeat_count", int(val)))
        form.addRow("Repeat count", rep)

        mode = QComboBox()
        mode.addItems(["restart", "reverse"])
        mode.setCurrentText(b.repeat_mode)
        mode.currentTextChanged.connect(lambda t: self._set_block("repeat_mode", t))
        form.addRow("Repeat mode", mode)

        vt = QComboBox()
        vt.addItems(["floatType", "intType", "colorType", "pathType"])
        vt.setCurrentText(b.value_type)
        vt.currentTextChanged.connect(lambda t: self._set_block("value_type", t))
        form.addRow("Value type", vt)

        kf_box = QCheckBox("Use keyframes")
        kf_box.setChecked(bool(b.keyframes))
        kf_box.toggled.connect(self._toggle_keyframes)
        v.addWidget(kf_box)

        ptype = VT_TYPE.get(b.value_type, "str")
        if b.keyframes:
            self._build_keyframes(v, b, ptype)
        else:
            f2 = QFormLayout()
            f2.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
            v.addLayout(f2)
            for attr, label in (("value_from", "From"), ("value_to", "To")):
                ed = make_editor(ptype, getattr(b, attr))
                ed.committed.connect(lambda val, a=attr: self._set_block(a, val))
                W[attr] = ed
                row = QWidget()
                h = QHBoxLayout(row)
                h.setContentsMargins(0, 0, 0, 0)
                h.addWidget(ed, 1)
                use = QToolButton()
                use.setText("⟵")
                use.setToolTip("Use the layer's value at the current time")
                use.clicked.connect(lambda _=False, a=attr: self._use_current(a))
                h.addWidget(use)
                f2.addRow(label, row)
            sw = QPushButton("Swap from / to")
            sw.clicked.connect(self._swap)
            v.addWidget(sw)

        probs = animation.block_problems(doc, b)
        self.problems = QLabel("\n".join("⚠ " + p for p in probs) if probs else "✓ OK for Android")
        self.problems.setWordWrap(True)
        self.problems.setStyleSheet("color: #ff8080;" if probs else "color: #7fd17f;")
        v.addWidget(self.problems)
        if b.value_type == "pathType":
            fix = QPushButton("Make paths morphable")
            fix.setToolTip("Rewrite from/to (or all keyframes) as matching absolute cubic paths")
            fix.clicked.connect(self._fix_morph)
            v.addWidget(fix)

        row = QHBoxLayout()
        dup = QPushButton("Duplicate")
        dup.clicked.connect(self._dup_block)
        rm = QPushButton("Delete block")
        rm.clicked.connect(self._delete_block)
        sel = QPushButton("Select layer")
        sel.clicked.connect(lambda: self.state.select_layer(
            (doc.find_by_name(b.target) or doc.root).id))
        row.addWidget(dup)
        row.addWidget(rm)
        row.addWidget(sel)
        v.addLayout(row)

    def _build_keyframes(self, v, b: AnimBlock, ptype: str):
        t = QTableWidget(len(b.keyframes), 3)
        t.setHorizontalHeaderLabels(["Fraction", "Value", "Interpolator"])
        t.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        t.verticalHeader().setVisible(False)
        t.setMinimumHeight(160)
        for i, k in enumerate(b.keyframes):
            t.setItem(i, 0, QTableWidgetItem("" if k.fraction is None else fmt_float(k.fraction)))
            t.setItem(i, 1, QTableWidgetItem("" if k.value is None else
                                             (fmt_float(k.value) if isinstance(k.value, float) else str(k.value))))
            t.setItem(i, 2, QTableWidgetItem(k.interpolator or ""))
        t.itemChanged.connect(lambda it: self._kf_changed(t))
        v.addWidget(t)
        self._block_widgets["kf_table"] = t
        row = QHBoxLayout()
        add = QPushButton("+ Keyframe")
        add.setToolTip("Insert a keyframe at the current time with the current value")
        add.clicked.connect(self._kf_add)
        rm = QPushButton("− Remove")
        rm.clicked.connect(lambda: self._kf_remove(t))
        row.addWidget(add)
        row.addWidget(rm)
        row.addStretch(1)
        v.addLayout(row)
        hint = QLabel("Each keyframe's interpolator shapes the interval that ends at it.")
        hint.setStyleSheet("color:#999;")
        hint.setWordWrap(True)
        v.addWidget(hint)

    # ------------------------------------------------------------ refresh
    def refresh(self):
        mode = self._mode
        if mode is None:
            return
        if mode[0] == "layer":
            layer = self.state.doc.find(mode[1])
            if layer is None or set(self._editors) != {s.name for s in PROP_SPECS[layer.kind]}:
                self.rebuild()
                return
            for name, ed in self._editors.items():
                ed.set_value(layer.name if name == "name" else layer.get(name))
            self._refresh_live()
            self._refresh_xf()
            self._fill_contours()
        else:
            b = self.state.doc.find_block(mode[1])
            if b is None:
                self.rebuild()
                return
            W = self._block_widgets
            for k in ("start", "duration"):
                if k in W and not W[k].hasFocus():
                    W[k].blockSignals(True)
                    W[k].setValue(int(getattr(b, k)))
                    W[k].blockSignals(False)
            probs = animation.block_problems(self.state.doc, b)
            if hasattr(self, "problems"):
                try:
                    self.problems.setText("\n".join("⚠ " + p for p in probs) if probs else "✓ OK for Android")
                    self.problems.setStyleSheet("color: #ff8080;" if probs else "color: #7fd17f;")
                except RuntimeError:
                    pass

    def _refresh_live(self):
        if not self._mode or self._mode[0] != "layer":
            return
        layer = self.state.doc.find(self._mode[1])
        live = getattr(self, "live", None)
        if layer is None or live is None:
            return
        ov = self.state.overrides().get(layer.id, {})
        try:
            if ov:
                parts = []
                for k, val in ov.items():
                    s = fmt_float(round(val, 3)) if isinstance(val, float) else str(val)
                    parts.append(f"{k} = {s[:60]}{'…' if len(s) > 60 else ''}")
                live.setText(f"At {self.state.time / 1000:.3f}s: " + ", ".join(parts))
            else:
                live.setText("")
        except RuntimeError:
            pass

    # ------------------------------------------------------------ layer edits
    def _set_layer_prop(self, prop: str, val):
        layer = self.state.layer()
        if layer is None:
            return
        if prop == "name":
            if val != layer.name:
                self.state.doc.rename(layer, val)
                self.state.commit()
            return
        sp = spec(layer.kind, prop)
        if val is None or val == "" or (sp and sp.default == val and prop not in layer.props):
            if prop in layer.props:
                layer.props.pop(prop)
                self.state.commit()
            return
        if layer.props.get(prop) != val:
            layer.props[prop] = val
            self.state.commit()

    def _reverse_path(self):
        layer = self.state.layer()
        if layer is None or not layer.get("pathData"):
            return
        layer.props["pathData"] = pathdata.reverse_path_data(layer.get("pathData"))
        self.state.commit()

    def _add_block(self, prop: str):
        doc = self.state.doc
        layer = self.state.layer()
        if layer is None:
            return
        name = doc.ensure_name(layer)
        sp = spec(layer.kind, prop)
        cur = self.state.overrides().value(layer, prop)
        if sp.value_type == "colorType" and not cur:
            cur = "#000000"
        b = AnimBlock(target=name, prop=prop, value_type=sp.value_type,
                      start=int(round(self.state.time / 10) * 10), duration=300,
                      value_from=cur, value_to=cur, interpolator="@android:interpolator/fast_out_slow_in")
        doc.blocks.append(b)
        self.state.commit()
        self.state.select_block(b.id)

    # ------------------------------------------------------------ block edits
    def _set_block(self, attr: str, val):
        b = self.state.block()
        if b is None or getattr(b, attr) == val:
            return
        setattr(b, attr, val)
        if attr == "value_type":
            ptype = VT_TYPE[val]
            for a in ("value_from", "value_to"):
                cur = getattr(b, a)
                if ptype == "float" and not isinstance(cur, float):
                    try:
                        setattr(b, a, float(cur))
                    except (TypeError, ValueError):
                        setattr(b, a, 0.0)
                elif ptype != "float" and isinstance(cur, float):
                    setattr(b, a, None)
        self.state.commit()
        if attr in ("value_type", "keyframes"):
            self.rebuild()

    def _use_current(self, attr: str):
        b = self.state.block()
        layer = self.state.doc.find_by_name(b.target) if b else None
        if layer is None:
            return
        from ..animation import evaluate
        # Value just before this block starts would hide the block itself; use the static layer value
        # unless an *earlier* block is active at the current time.
        others = [x for x in self.state.doc.blocks if x is not b]
        doc = self.state.doc
        saved = doc.blocks
        doc.blocks = others
        try:
            val = evaluate(doc, self.state.time).value(layer, b.prop)
        finally:
            doc.blocks = saved
        self._set_block(attr, val)
        ed = self._block_widgets.get(attr)
        if ed is not None:
            ed.set_value(val)

    def _swap(self):
        b = self.state.block()
        if b is None:
            return
        b.value_from, b.value_to = b.value_to, b.value_from
        self.state.commit()
        self.rebuild()

    def _toggle_keyframes(self, on: bool):
        b = self.state.block()
        if b is None or on == bool(b.keyframes):
            return
        if on:
            b.keyframes = [Keyframe(0.0, b.value_from), Keyframe(1.0, b.value_to)]
        else:
            kfs = b.keyframes
            b.value_from, b.value_to = kfs[0].value, kfs[-1].value
            b.keyframes = None
        self.state.commit()
        self.rebuild()

    def _kf_changed(self, table: QTableWidget):
        b = self.state.block()
        if b is None or not b.keyframes:
            return
        kfs = []
        for r in range(table.rowCount()):
            def cell(c):
                it = table.item(r, c)
                return it.text().strip() if it else ""
            fr = cell(0)
            try:
                frv = float(fr) if fr else None
            except ValueError:
                frv = None
            val = cell(1)
            if b.value_type in ("floatType", "intType"):
                try:
                    valv = float(val) if val else None
                except ValueError:
                    valv = None
            else:
                valv = val or None
            kfs.append(Keyframe(frv, valv, cell(2) or None))
        b.keyframes = kfs
        self.state.commit()

    def _kf_add(self):
        b = self.state.block()
        if b is None or not b.keyframes:
            return
        local = self.state.time - b.start
        frac = animation.block_fraction(b, local) if local >= 0 else 0.0
        frac = round(frac, 3)
        layer = self.state.doc.find_by_name(b.target)
        val = self.state.overrides().value(layer, b.prop) if layer else None
        b.keyframes.append(Keyframe(frac, val))
        b.keyframes.sort(key=lambda k: -1 if k.fraction is None else k.fraction)
        self.state.commit()
        self.rebuild()

    def _kf_remove(self, table):
        b = self.state.block()
        rows = sorted({i.row() for i in table.selectedIndexes()}, reverse=True)
        if b is None or not rows or len(b.keyframes) - len(rows) < 1:
            return
        for r in rows:
            del b.keyframes[r]
        self.state.commit()
        self.rebuild()

    def _fix_morph(self):
        b = self.state.block()
        layer = self.state.doc.find_by_name(b.target) if b else None
        if b is None or layer is None:
            return
        try:
            if b.keyframes:
                vals = [k.value or layer.get(b.prop) for k in b.keyframes]
                for _ in range(5):
                    ref = vals[0]
                    for i in range(1, len(vals)):
                        ref, vals[i] = pathdata.make_morphable(ref, vals[i])
                    vals[0] = ref
                    if all(pathdata.morph_problem(vals[0], v) is None for v in vals[1:]):
                        break
                else:
                    raise pathdata.PathError("the keyframe paths could not be matched")
                for k, v in zip(b.keyframes, vals):
                    k.value = v
            else:
                a = b.value_from or layer.get(b.prop)
                z = b.value_to or layer.get(b.prop)
                b.value_from, b.value_to = pathdata.make_morphable(a, z)
        except pathdata.PathError as e:
            QMessageBox.warning(self, "Make paths morphable", str(e))
            return
        self.state.commit()
        self.rebuild()

    def _dup_block(self):
        b = self.state.block()
        if b is None:
            return
        import copy
        from ..model import new_id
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

    def _delete_block(self):
        b = self.state.block()
        if b is None:
            return
        self.state.doc.blocks = [x for x in self.state.doc.blocks if x is not b]
        layer = self.state.doc.find_by_name(b.target)
        self.state.commit()
        self.state.select_layer(layer.id if layer else self.state.doc.root.id)
