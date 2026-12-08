"""Main window: menus, file handling and panel layout."""
from __future__ import annotations

import os

from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtGui import QAction, QActionGroup, QKeySequence
from PyQt6.QtWidgets import (QApplication, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QLabel,
                             QMainWindow, QMessageBox, QPlainTextEdit, QSpinBox, QSplitter, QVBoxLayout)

from .. import animation, io_android, io_svg, pathdata
from ..model import Document, Layer
from ..render import render_image
from .canvas import Canvas
from .layers import LayerPanel
from .properties import PropertiesPanel
from .state import EditorState
from .timeline import TimelinePanel

XML_FILTER = "Android drawable (*.xml)"
SVG_FILTER = "SVG (*.svg)"
OPEN_FILTER = "Vector files (*.xml *.svg);;" + XML_FILTER + ";;" + SVG_FILTER + ";;All files (*)"


def load_any(path: str) -> Document:
    with open(path, encoding="utf-8") as f:
        head = f.read(4096)
    if path.lower().endswith(".svg") or "<svg" in head and "<vector" not in head and "<animated-vector" not in head:
        return io_svg.load(path)
    return io_android.load(path)


class TextDialog(QDialog):
    def __init__(self, parent, title: str, text: str):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(720, 520)
        v = QVBoxLayout(self)
        ed = QPlainTextEdit(text)
        ed.setReadOnly(True)
        ed.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        v.addWidget(ed)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        bb.rejected.connect(self.reject)
        bb.accepted.connect(self.accept)
        v.addWidget(bb)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.state = EditorState()
        self.settings = QSettings("landenlabs", "EditMotion")
        self.resize(1400, 900)
        self.setAcceptDrops(True)

        self.canvas = Canvas(self.state)
        self.layers = LayerPanel(self.state)
        self.props = PropertiesPanel(self.state)
        self.timeline = TimelinePanel(self.state)

        top = QSplitter(Qt.Orientation.Horizontal)
        top.addWidget(self.layers)
        top.addWidget(self.canvas)
        top.addWidget(self.props)
        top.setStretchFactor(1, 1)
        top.setSizes([260, 760, 360])
        main = QSplitter(Qt.Orientation.Vertical)
        main.addWidget(top)
        main.addWidget(self.timeline)
        main.setStretchFactor(0, 3)
        main.setSizes([600, 280])
        self.setCentralWidget(main)

        self._menus()
        self.state.dirtyChanged.connect(lambda _: self._title())
        self.state.documentReplaced.connect(self._title)
        self.state.documentChanged.connect(self._update_actions)
        self.state.selectionChanged.connect(self._update_actions)
        self.state.set_document(self._starter())
        self.statusBar().showMessage("Open an Android vector / animated-vector XML or an SVG to start.")

    # ------------------------------------------------------------ menus
    def _menus(self):
        mb = self.menuBar()

        def act(menu, text, fn, shortcut=None, tip=None):
            a = QAction(text, self)
            if shortcut:
                a.setShortcut(QKeySequence(shortcut))
            if tip:
                a.setStatusTip(tip)
            a.triggered.connect(fn)
            menu.addAction(a)
            return a

        f = mb.addMenu("&File")
        act(f, "New", self.new_doc, QKeySequence.StandardKey.New)
        act(f, "Open…", self.open_dialog, QKeySequence.StandardKey.Open, "Open .xml (vector / animated-vector) or .svg")
        self.recent_menu = f.addMenu("Open Recent")
        self._fill_recent()
        f.addSeparator()
        act(f, "Save", self.save, QKeySequence.StandardKey.Save)
        act(f, "Save As…", self.save_as, QKeySequence.StandardKey.SaveAs)
        f.addSeparator()
        ex = f.addMenu("Export")
        act(ex, "Animated Vector Drawable (.xml)…", lambda: self.export("avd"))
        act(ex, "Vector Drawable (.xml, static)…", lambda: self.export("vector"))
        act(ex, "SVG (static)…", lambda: self.export("svg"))
        act(ex, "SVG of current frame…", lambda: self.export("svg-frame"))
        act(ex, "SVG animated (SMIL)…", lambda: self.export("svg-anim"))
        act(ex, "PNG of current frame…", lambda: self.export("png"))
        act(ex, "PNG frame sequence…", lambda: self.export("png-seq"))
        f.addSeparator()
        act(f, "Show Android XML…", self.show_xml, "Ctrl+U")
        f.addSeparator()
        act(f, "Quit", self.close, QKeySequence.StandardKey.Quit)

        e = mb.addMenu("&Edit")
        self.a_undo = act(e, "Undo", self.state.undo, QKeySequence.StandardKey.Undo)
        self.a_redo = act(e, "Redo", self.state.redo, QKeySequence.StandardKey.Redo)
        e.addSeparator()
        self.a_delete = act(e, "Delete", self.delete_selected, QKeySequence.StandardKey.Delete)
        bs = QAction(self)
        bs.setShortcut(QKeySequence("Backspace"))
        bs.triggered.connect(self.delete_selected)
        self.addAction(bs)
        act(e, "Duplicate layer", self.layers.duplicate, "Ctrl+D")
        act(e, "Wrap layer in group", self.layers.wrap, "Ctrl+G")

        a = mb.addMenu("&Animation")
        act(a, "Play / Pause", self.timeline.player.toggle, "Space")
        act(a, "Rewind", lambda: self.state.set_time(0), "Home")
        act(a, "Step back 10 ms", lambda: self.state.set_time(self.state.time - 10), "Left")
        act(a, "Step forward 10 ms", lambda: self.state.set_time(self.state.time + 10), "Right")
        a.addSeparator()
        act(a, "Delete all animations", self.clear_animations)

        t = mb.addMenu("&Tools")
        act(t, "Check for Android problems…", self.validate, "Ctrl+Shift+V")
        act(t, "Make selected morph block compatible", lambda: self.props._fix_morph())
        act(t, "Convert path to absolute cubics", self.path_to_cubic)
        act(t, "Reverse path direction", self.props._reverse_path)
        act(t, "Edit document size…", self.edit_size)

        v = mb.addMenu("&View")
        act(v, "Zoom in", lambda: self.canvas.set_zoom(self.canvas.zoom * 1.25), QKeySequence.StandardKey.ZoomIn)
        act(v, "Zoom out", lambda: self.canvas.set_zoom(self.canvas.zoom / 1.25), QKeySequence.StandardKey.ZoomOut)
        act(v, "Zoom to fit", lambda: self.canvas.set_zoom(1.0), "Ctrl+0")
        v.addSeparator()
        grp = QActionGroup(self)
        for key, label in (("dark", "Dark background"), ("light", "Light background"),
                           ("grey", "Grey background"), ("checker", "Checkerboard")):
            ac = QAction(label, self, checkable=True)
            ac.setChecked(key == self.canvas.background)
            ac.triggered.connect(lambda _=False, k=key: self._set_bg(k))
            grp.addAction(ac)
            v.addAction(ac)
        v.addSeparator()
        g = QAction("Pixel grid", self, checkable=True)
        g.triggered.connect(lambda on: (setattr(self.canvas, "show_grid", on), self.canvas.update()))
        v.addAction(g)
        o = QAction("Selection outline", self, checkable=True)
        o.setChecked(True)
        o.triggered.connect(lambda on: (setattr(self.canvas, "show_outline", on), self.canvas.update()))
        v.addAction(o)

        h = mb.addMenu("&Help")
        act(h, "About EditMotion", self.about)

    def _set_bg(self, k):
        self.canvas.background = k
        self.canvas.update()

    def _update_actions(self):
        self.a_undo.setEnabled(self.state.can_undo())
        self.a_redo.setEnabled(self.state.can_redo())

    def _title(self):
        p = self.state.doc.source_path
        name = os.path.basename(p) if p else "Untitled"
        self.setWindowTitle(f"{'• ' if self.state.dirty else ''}{name} — EditMotion")

    # ------------------------------------------------------------ documents
    def _starter(self) -> Document:
        doc = Document()
        g = Layer("group", {"name": "group", "pivotX": 12.0, "pivotY": 12.0})
        g.children.append(Layer("path", {"name": "shape", "fillColor": "#ffc107",
                                         "pathData": "M12,2L14.9,8.6L22,9.3L16.6,14L18.2,21L12,17.3L5.8,21L7.4,14L2,9.3L9.1,8.6Z"}))
        doc.root.children.append(g)
        return doc

    def maybe_save(self) -> bool:
        if not self.state.dirty:
            return True
        r = QMessageBox.question(self, "Unsaved changes", "Save changes to the current drawable?",
                                 QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard |
                                 QMessageBox.StandardButton.Cancel)
        if r == QMessageBox.StandardButton.Save:
            return self.save()
        return r == QMessageBox.StandardButton.Discard

    def new_doc(self):
        if self.maybe_save():
            self.state.set_document(Document())

    def open_dialog(self):
        if not self.maybe_save():
            return
        start = self.settings.value("lastDir", os.getcwd())
        path, _ = QFileDialog.getOpenFileName(self, "Open", start, OPEN_FILTER)
        if path:
            self.open_path(path)

    def open_path(self, path: str):
        try:
            doc = load_any(path)
        except Exception as e:  # noqa: BLE001 - show any import failure to the user
            QMessageBox.critical(self, "Open failed", f"{path}\n\n{e}")
            return
        self.state.set_document(doc)
        self.settings.setValue("lastDir", os.path.dirname(path))
        self._add_recent(path)
        self.timeline.timeline.reset_view()
        msg = f"Opened {os.path.basename(path)}: {len(doc.layers()) - 1} layers, {len(doc.blocks)} animation blocks"
        self.statusBar().showMessage(msg, 8000)
        if doc.warnings:
            QMessageBox.information(self, "Import notes", "\n".join("• " + w for w in doc.warnings[:40]))

    def _fill_recent(self):
        self.recent_menu.clear()
        files = self.settings.value("recent", []) or []
        if isinstance(files, str):
            files = [files]
        for p in files:
            self.recent_menu.addAction(p, lambda p=p: self.maybe_save() and self.open_path(p))
        self.recent_menu.setEnabled(bool(files))

    def _add_recent(self, path: str):
        files = self.settings.value("recent", []) or []
        if isinstance(files, str):
            files = [files]
        files = [path] + [p for p in files if p != path]
        self.settings.setValue("recent", files[:12])
        self._fill_recent()

    def save(self) -> bool:
        doc = self.state.doc
        if not doc.source_path or doc.source_format == "svg" or not doc.source_path.endswith(".xml"):
            return self.save_as()
        return self._write_android(doc.source_path)

    def save_as(self) -> bool:
        doc = self.state.doc
        base = doc.source_path or os.path.join(self.settings.value("lastDir", os.getcwd()), "animated_vector.xml")
        base = os.path.splitext(base)[0] + ".xml"
        path, _ = QFileDialog.getSaveFileName(self, "Save Android drawable", base, XML_FILTER)
        if not path:
            return False
        if not path.endswith(".xml"):
            path += ".xml"
        if self._write_android(path):
            doc.source_path = path
            doc.source_format = "animated-vector" if doc.blocks else "vector"
            self._add_recent(path)
            self._title()
            return True
        return False

    def _write_android(self, path: str) -> bool:
        doc = self.state.doc
        issues = animation.validate(doc)
        if issues:
            r = QMessageBox.warning(self, "Android problems",
                                    "The drawable has problems Android may reject:\n\n" +
                                    "\n".join("• " + i for i in issues[:15]) + "\n\nSave anyway?",
                                    QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Cancel)
            if r != QMessageBox.StandardButton.Save:
                return False
        try:
            text = io_android.export(doc)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        except OSError as e:
            QMessageBox.critical(self, "Save failed", str(e))
            return False
        self.state.mark_saved()
        kind = "animated-vector" if doc.blocks else "vector"
        self.statusBar().showMessage(f"Saved {kind} to {path}", 6000)
        return True

    def export(self, kind: str):
        doc = self.state.doc
        stem = os.path.splitext(doc.source_path or os.path.join(self.settings.value("lastDir", os.getcwd()),
                                                                "drawable"))[0]
        suffix = {"avd": ".xml", "vector": ".xml", "svg": ".svg", "svg-frame": ".svg", "svg-anim": ".svg",
                  "png": ".png", "png-seq": ""}[kind]
        if kind == "png-seq":
            folder = QFileDialog.getExistingDirectory(self, "Folder for PNG frames", os.path.dirname(stem))
            if folder:
                self._export_frames(folder, os.path.basename(stem))
            return
        default = stem + ({"svg-anim": "_animated", "svg-frame": f"_{int(self.state.time)}ms",
                           "vector": "_static"}.get(kind, "")) + suffix
        filt = {".xml": XML_FILTER, ".svg": SVG_FILTER, ".png": "PNG (*.png)"}[suffix]
        path, _ = QFileDialog.getSaveFileName(self, "Export", default, filt)
        if not path:
            return
        notes = []
        try:
            if kind == "png":
                size = self._ask_size()
                if size is None:
                    return
                w, h = doc.size_dp
                s = size / max(w, h)
                render_image(doc, round(w * s), round(h * s), ov=self.state.overrides()).save(path)
            else:
                if kind == "avd":
                    text = io_android.export_avd(doc)
                elif kind == "vector":
                    text = io_android.export_vector(doc)
                elif kind == "svg":
                    text = io_svg.export_svg(doc)
                elif kind == "svg-frame":
                    text = io_svg.export_svg(doc, self.state.time)
                else:
                    text, notes = io_svg.export_animated_svg(doc)
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
        except OSError as e:
            QMessageBox.critical(self, "Export failed", str(e))
            return
        self.statusBar().showMessage(f"Exported {path}", 6000)
        if notes:
            QMessageBox.information(self, "Export notes", "\n".join("• " + n for n in notes))

    def _ask_size(self, frames: bool = False):
        dlg = QDialog(self)
        dlg.setWindowTitle("Image size")
        form = QFormLayout(dlg)
        sz = QSpinBox()
        sz.setRange(8, 4096)
        sz.setValue(int(self.settings.value("pngSize", 256)))
        form.addRow("Longest side (px)", sz)
        fps = QSpinBox()
        fps.setRange(1, 120)
        fps.setValue(30)
        if frames:
            form.addRow("Frames per second", fps)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        form.addRow(bb)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None
        self.settings.setValue("pngSize", sz.value())
        return (sz.value(), fps.value()) if frames else sz.value()

    def _export_frames(self, folder: str, stem: str):
        r = self._ask_size(frames=True)
        if r is None:
            return
        size, fps = r
        doc = self.state.doc
        w, h = doc.size_dp
        s = size / max(w, h)
        n = max(1, int(doc.duration() / 1000 * fps))
        for i in range(n + 1):
            t = doc.duration() * i / n
            render_image(doc, round(w * s), round(h * s), t).save(os.path.join(folder, f"{stem}_{i:04d}.png"))
        self.statusBar().showMessage(f"Wrote {n + 1} frames to {folder}", 8000)

    def show_xml(self):
        TextDialog(self, "Android XML", io_android.export(self.state.doc)).exec()

    # ------------------------------------------------------------ edit / tools
    def delete_selected(self):
        if self.focusWidget() is not None and self.focusWidget().inherits("QLineEdit") or \
                self.focusWidget() is not None and self.focusWidget().inherits("QPlainTextEdit") or \
                self.focusWidget() is not None and self.focusWidget().inherits("QAbstractSpinBox"):
            return
        if self.state.block() is not None:
            self.props._delete_block()
        else:
            self.layers.delete()

    def clear_animations(self):
        if not self.state.doc.blocks:
            return
        if QMessageBox.question(self, "Delete all animations",
                                f"Remove all {len(self.state.doc.blocks)} animation blocks?") == \
                QMessageBox.StandardButton.Yes:
            self.state.doc.blocks = []
            self.state.block_id = None
            self.state.commit()
            self.state.selectionChanged.emit()

    def validate(self):
        issues = animation.validate(self.state.doc)
        if issues:
            TextDialog(self, "Android problems", "\n".join("• " + i for i in issues)).exec()
        else:
            QMessageBox.information(self, "Check", "No problems found.")

    def path_to_cubic(self):
        layer = self.state.layer()
        if layer is None or layer.kind not in ("path", "clip-path") or not layer.get("pathData"):
            return
        layer.props["pathData"] = pathdata.format_subpaths(pathdata.to_subpaths(pathdata.parse(layer.get("pathData"))))
        self.state.commit()

    def edit_size(self):
        self.state.select_layer(self.state.doc.root.id)

    def about(self):
        QMessageBox.about(self, "EditMotion",
                          "<b>EditMotion</b><br>Animated vector drawable editor for Android.<br><br>"
                          "Imports and exports Android VectorDrawable / AnimatedVectorDrawable XML and SVG.")

    # ------------------------------------------------------------ window events
    def closeEvent(self, e):
        if self.maybe_save():
            e.accept()
        else:
            e.ignore()

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        urls = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if urls and self.maybe_save():
            self.open_path(urls[0])


def run(argv: list[str]) -> int:
    app = QApplication(argv)
    app.setApplicationName("EditMotion")
    app.setStyle("Fusion")
    from PyQt6.QtGui import QPalette, QColor
    pal = QPalette()
    for role, c in ((QPalette.ColorRole.Window, (45, 45, 50)), (QPalette.ColorRole.WindowText, (225, 225, 225)),
                    (QPalette.ColorRole.Base, (32, 32, 36)), (QPalette.ColorRole.AlternateBase, (45, 45, 50)),
                    (QPalette.ColorRole.Text, (225, 225, 225)), (QPalette.ColorRole.Button, (55, 55, 62)),
                    (QPalette.ColorRole.ButtonText, (225, 225, 225)), (QPalette.ColorRole.Highlight, (38, 110, 180)),
                    (QPalette.ColorRole.HighlightedText, (255, 255, 255)), (QPalette.ColorRole.ToolTipBase, (60, 60, 66)),
                    (QPalette.ColorRole.ToolTipText, (230, 230, 230)), (QPalette.ColorRole.PlaceholderText, (130, 130, 130))):
        pal.setColor(role, QColor(*c))
    app.setPalette(pal)
    w = MainWindow()
    w.show()
    files = [a for a in argv[1:] if not a.startswith("-")]
    if files:
        w.open_path(files[0])
    return app.exec()
