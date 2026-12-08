"""Shared editor state: document, selection, current time and snapshot based undo."""
from __future__ import annotations

import copy

from PyQt6.QtCore import QObject, pyqtSignal

from ..animation import Overrides, evaluate
from ..model import Document

MAX_UNDO = 200


class EditorState(QObject):
    documentChanged = pyqtSignal()   # any content change (structure or values)
    documentReplaced = pyqtSignal()  # new / opened document
    selectionChanged = pyqtSignal()
    contourChanged = pyqtSignal()    # selected contour inside the selected path
    timeChanged = pyqtSignal(float)
    dirtyChanged = pyqtSignal(bool)

    def __init__(self):
        super().__init__()
        self.doc = Document()
        self.layer_id: int | None = None
        self.block_id: int | None = None
        self.contour: int | None = None   # index into contours.of(selected path)
        self.move_matching = False        # moving a shape also moves identical copies in other paths
        self.time = 0.0
        self.hidden: set[int] = set()     # editor-only visibility toggles
        self._undo: list[Document] = []
        self._redo: list[Document] = []
        self._base = copy.deepcopy(self.doc)
        self._rev = 0
        self._cache: tuple | None = None
        self.dirty = False

    # ------------------------------------------------------------ document
    def set_document(self, doc: Document):
        self.doc = doc
        self._undo.clear()
        self._redo.clear()
        self._base = copy.deepcopy(doc)
        self.layer_id = doc.root.id
        self.block_id = None
        self.contour = None
        self.hidden.clear()
        self.time = 0.0
        self._bump()
        self._set_dirty(False)
        self.documentReplaced.emit()
        self.documentChanged.emit()
        self.selectionChanged.emit()
        self.timeChanged.emit(self.time)

    def touch(self):
        """Live change without an undo step (e.g. while dragging). Call commit() at the end."""
        self._bump()
        self.documentChanged.emit()

    def replace_live(self, doc: Document):
        """Swap in a modified copy during a drag (no undo step until commit())."""
        self.doc = doc
        self._bump()
        self.documentChanged.emit()

    def commit(self):
        """Record an undo step for the changes made to self.doc since the last commit."""
        self._undo.append(self._base)
        del self._undo[:-MAX_UNDO]
        self._redo.clear()
        self._base = copy.deepcopy(self.doc)
        self._bump()
        self._set_dirty(True)
        self._fix_selection()
        self.documentChanged.emit()

    def can_undo(self):
        return bool(self._undo)

    def can_redo(self):
        return bool(self._redo)

    def undo(self):
        if self._undo:
            self._redo.append(copy.deepcopy(self.doc))
            self._restore(self._undo.pop())

    def redo(self):
        if self._redo:
            self._undo.append(copy.deepcopy(self.doc))
            self._restore(self._redo.pop())

    def _restore(self, snap: Document):
        keep = (self.doc.source_path, self.doc.source_format)
        self.doc = snap
        self.doc.source_path, self.doc.source_format = keep
        self._base = copy.deepcopy(snap)
        self._bump()
        self._set_dirty(True)
        self._fix_selection()
        self.documentChanged.emit()
        self.selectionChanged.emit()

    def mark_saved(self):
        self._set_dirty(False)

    def _set_dirty(self, v: bool):
        if v != self.dirty:
            self.dirty = v
            self.dirtyChanged.emit(v)

    def _bump(self):
        self._rev += 1
        self._cache = None

    def _fix_selection(self):
        if self.doc.find(self.layer_id) is None:
            self.layer_id = None
        if self.doc.find_block(self.block_id) is None:
            self.block_id = None
        if self.contour is not None:
            from .. import contours
            layer = self.layer()
            if layer is None or layer.kind not in ("path", "clip-path") or self.contour >= len(contours.of(layer)):
                self.contour = None

    # ------------------------------------------------------------ selection
    def layer(self):
        return self.doc.find(self.layer_id)

    def block(self):
        return self.doc.find_block(self.block_id)

    def set_contour(self, index: int | None):
        if index != self.contour:
            self.contour = index
            self.contourChanged.emit()

    def select_layer(self, layer_id: int | None):
        if layer_id != self.layer_id or self.block_id is not None:
            self.contour = None
            self.layer_id = layer_id
            self.block_id = None
            self.selectionChanged.emit()

    def select_block(self, block_id: int | None):
        b = self.doc.find_block(block_id)
        layer = self.doc.find_by_name(b.target) if b else None
        if block_id != self.block_id:
            self.block_id = block_id
            self.contour = None
            if layer is not None:
                self.layer_id = layer.id
            self.selectionChanged.emit()

    # ------------------------------------------------------------ time
    def set_time(self, t: float):
        t = max(0.0, float(t))
        if t != self.time:
            self.time = t
            self.timeChanged.emit(t)

    def overrides(self) -> Overrides:
        key = (self._rev, self.time)
        if self._cache is None or self._cache[0] != key:
            self._cache = (key, evaluate(self.doc, self.time))
        return self._cache[1]
