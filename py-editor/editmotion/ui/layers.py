"""Layer tree panel with add / delete / reorder actions."""
from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QBrush, QColor
from PyQt6.QtWidgets import (QHBoxLayout, QMenu, QToolButton, QTreeWidget, QTreeWidgetItem,
                             QTreeWidgetItemIterator, QVBoxLayout, QWidget)

from ..model import Layer
from .state import EditorState

ICONS = {"vector": "▣", "group": "▤", "path": "◆", "clip-path": "✂"}


class LayerPanel(QWidget):
    def __init__(self, state: EditorState, parent=None):
        super().__init__(parent)
        self.state = state
        self._building = False

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Layer", "👁"])
        self.tree.setColumnWidth(0, 190)
        self.tree.setColumnWidth(1, 24)
        self.tree.header().setStretchLastSection(False)
        self.tree.setEditTriggers(QTreeWidget.EditTrigger.DoubleClicked | QTreeWidget.EditTrigger.EditKeyPressed)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)
        self.tree.itemSelectionChanged.connect(self._on_select)
        self.tree.itemChanged.connect(self._on_item_changed)
        self.tree.itemClicked.connect(self._on_click)

        bar = QHBoxLayout()
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(2)

        def btn(text, tip, fn):
            b = QToolButton()
            b.setText(text)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            bar.addWidget(b)
            return b

        btn("+G", "Add group", lambda: self.add("group"))
        btn("+P", "Add path", lambda: self.add("path"))
        btn("+C", "Add clip path", lambda: self.add("clip-path"))
        btn("⧉", "Duplicate", self.duplicate)
        btn("✕", "Delete", self.delete)
        btn("↑", "Move up", lambda: self.move(-1))
        btn("↓", "Move down", lambda: self.move(1))
        btn("→", "Move into the group above", self.indent)
        btn("←", "Move out of the group", self.outdent)
        bar.addStretch(1)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.addLayout(bar)
        lay.addWidget(self.tree)

        state.documentChanged.connect(self.rebuild)
        state.selectionChanged.connect(self._sync_selection)

    # ------------------------------------------------------------ build
    def rebuild(self):
        expanded = {it.data(0, Qt.ItemDataRole.UserRole) for it in self._items() if it.isExpanded()}
        first = not expanded
        self._building = True
        self.tree.clear()
        animated = {b.target for b in self.state.doc.blocks}

        def add(layer: Layer, parent):
            it = QTreeWidgetItem(parent)
            it.setText(0, f"{ICONS.get(layer.kind, '')} {layer.display_name()}")
            it.setData(0, Qt.ItemDataRole.UserRole, layer.id)
            it.setToolTip(0, f"{layer.kind}" + (" (animated)" if layer.name in animated else ""))
            if layer.kind != "vector":
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsEditable)
                it.setText(1, "·" if layer.id in self.state.hidden else "👁")
            if layer.name in animated:
                it.setForeground(0, QBrush(QColor(255, 196, 90)))
            for c in layer.children:
                add(c, it)
            if first or layer.id in expanded:
                it.setExpanded(True)

        add(self.state.doc.root, self.tree)
        self._building = False
        self._sync_selection()

    def _items(self):
        out = []
        it = QTreeWidgetItemIterator(self.tree)
        while it.value():
            out.append(it.value())
            it += 1
        return out

    def _sync_selection(self):
        self._building = True
        lid = self.state.layer_id
        for it in self._items():
            sel = it.data(0, Qt.ItemDataRole.UserRole) == lid
            it.setSelected(sel)
            if sel:
                self.tree.scrollToItem(it)
        self._building = False

    # ------------------------------------------------------------ events
    def _on_select(self):
        if self._building:
            return
        items = self.tree.selectedItems()
        if items:
            self.state.select_layer(items[0].data(0, Qt.ItemDataRole.UserRole))

    def _on_click(self, item, col):
        if col != 1:
            return
        lid = item.data(0, Qt.ItemDataRole.UserRole)
        if lid == self.state.doc.root.id:
            return
        self.state.hidden.symmetric_difference_update({lid})
        self.state.touch()

    def _on_item_changed(self, item, col):
        if self._building or col != 0:
            return
        layer = self.state.doc.find(item.data(0, Qt.ItemDataRole.UserRole))
        if layer is None:
            return
        text = item.text(0)
        icon = ICONS.get(layer.kind, "")
        if text.startswith(icon):
            text = text[len(icon):]
        new = text.strip()
        if new.startswith("(") and new.endswith(")"):
            new = ""
        if new != layer.name:
            self.state.doc.rename(layer, new)
            self.state.commit()
        else:
            self.rebuild()

    def _menu(self, pos):
        m = QMenu(self)
        m.addAction("Add group", lambda: self.add("group"))
        m.addAction("Add path", lambda: self.add("path"))
        m.addAction("Add clip path", lambda: self.add("clip-path"))
        m.addSeparator()
        m.addAction("Wrap in group", self.wrap)
        m.addAction("Duplicate", self.duplicate)
        m.addAction("Delete", self.delete)
        m.exec(self.tree.viewport().mapToGlobal(pos))

    # ------------------------------------------------------------ actions
    def _target_parent(self) -> tuple[Layer, int]:
        doc = self.state.doc
        sel = self.state.layer() or doc.root
        if sel.kind in ("vector", "group"):
            return sel, len(sel.children)
        parent = doc.parent_of(sel) or doc.root
        return parent, parent.children.index(sel) + 1

    def add(self, kind: str):
        doc = self.state.doc
        parent, idx = self._target_parent()
        vw, vh = doc.viewport
        if kind == "group":
            layer = Layer("group", {"name": doc.unique_name("group")})
        else:
            x0, y0, x1, y1 = vw * 0.25, vh * 0.25, vw * 0.75, vh * 0.75
            d = f"M{x0:g},{y0:g}L{x1:g},{y0:g}L{x1:g},{y1:g}L{x0:g},{y1:g}Z"
            if kind == "path":
                layer = Layer("path", {"name": doc.unique_name("path"), "pathData": d, "fillColor": "#ff4081"})
            else:
                layer = Layer("clip-path", {"name": doc.unique_name("clip"), "pathData": d})
        parent.children.insert(idx, layer)
        self.state.layer_id = layer.id
        self.state.commit()
        self.state.selectionChanged.emit()

    def duplicate(self):
        doc = self.state.doc
        sel = self.state.layer()
        if sel is None or sel.kind == "vector":
            return
        parent = doc.parent_of(sel)
        copy_ = sel.clone()
        for l in copy_.walk():
            if l.name:
                l.name = doc.unique_name(l.name)
        parent.children.insert(parent.children.index(sel) + 1, copy_)
        self.state.layer_id = copy_.id
        self.state.commit()
        self.state.selectionChanged.emit()

    def delete(self):
        doc = self.state.doc
        sel = self.state.layer()
        if sel is None or sel.kind == "vector":
            return
        parent = doc.parent_of(sel)
        idx = parent.children.index(sel)
        doc.remove_layer(sel)
        nxt = parent.children[min(idx, len(parent.children) - 1)] if parent.children else parent
        self.state.layer_id = nxt.id
        self.state.commit()
        self.state.selectionChanged.emit()

    def move(self, delta: int):
        doc = self.state.doc
        sel = self.state.layer()
        if sel is None or sel.kind == "vector":
            return
        parent = doc.parent_of(sel)
        i = parent.children.index(sel)
        j = i + delta
        if 0 <= j < len(parent.children):
            parent.children[i], parent.children[j] = parent.children[j], parent.children[i]
            self.state.commit()

    def indent(self):
        doc = self.state.doc
        sel = self.state.layer()
        if sel is None or sel.kind == "vector":
            return
        parent = doc.parent_of(sel)
        i = parent.children.index(sel)
        if i > 0 and parent.children[i - 1].kind == "group":
            parent.children.pop(i)
            parent.children[i - 1].children.append(sel)
            self.state.commit()

    def outdent(self):
        doc = self.state.doc
        sel = self.state.layer()
        if sel is None or sel.kind == "vector":
            return
        parent = doc.parent_of(sel)
        if parent is doc.root:
            return
        grand = doc.parent_of(parent)
        parent.children.remove(sel)
        grand.children.insert(grand.children.index(parent) + 1, sel)
        self.state.commit()

    def wrap(self):
        doc = self.state.doc
        sel = self.state.layer()
        if sel is None or sel.kind == "vector":
            return
        parent = doc.parent_of(sel)
        g = Layer("group", {"name": doc.unique_name("group")})
        parent.children[parent.children.index(sel)] = g
        g.children.append(sel)
        self.state.layer_id = g.id
        self.state.commit()
        self.state.selectionChanged.emit()
