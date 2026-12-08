"""Editing the individual contours (``M...`` subpaths) inside one path's pathData.

A path such as ``M4,22H40a6,6 0,1 0,-6 -6M4,32H48...`` draws several separate shapes.
These helpers list, delete, add, reorder, move and split them.  Every contour is
stored starting with an absolute ``M`` so it can be changed without shifting the
contours that follow it.

If the path's pathData is animated (morphing), the same edit is applied to every
animated value so the morph stays compatible.
"""
from __future__ import annotations

import copy

from . import pathdata
from . import transform as xform
from .model import Document, Layer


class ContourError(ValueError):
    pass


# --------------------------------------------------------------------------- split / join

def split(d: str) -> list[str]:
    """Split path data into contour strings, each starting with an absolute M."""
    if not d or not d.strip():
        return []
    nodes = pathdata.parse(d)
    out: list[list] = []
    cx = cy = sx = sy = 0.0
    for c, p in nodes:
        C, rel = c.upper(), c.islower()
        if C == "Z":
            if not out:
                out.append([])
            out[-1].append((c, list(p)))
            cx, cy = sx, sy
            continue
        k = pathdata.ARG_COUNT[C.lower()]
        if C == "M":
            x, y = (p[0] + cx, p[1] + cy) if rel else (p[0], p[1])
            nodes_c = [("M", [x, y])]
            if len(p) > 2:
                nodes_c.append(("l" if rel else "L", list(p[2:])))
            out.append(nodes_c)
            sx, sy = x, y
            cx, cy = x, y
            for g in range(2, len(p), 2):
                cx, cy = (cx + p[g], cy + p[g + 1]) if rel else (p[g], p[g + 1])
            continue
        if not out:
            out.append([("M", [cx, cy])])
        out[-1].append((c, list(p)))
        for g in range(0, len(p), k):
            q = p[g:g + k]
            if C == "H":
                cx = cx + q[0] if rel else q[0]
            elif C == "V":
                cy = cy + q[0] if rel else q[0]
            else:
                ex, ey = q[-2], q[-1]
                cx, cy = (cx + ex, cy + ey) if rel else (ex, ey)
    return [pathdata.format_nodes(n) for n in out]


def join(contours: list[str]) -> str:
    return "".join(contours)


def key(contour: str) -> tuple:
    """Geometry fingerprint used to find identical copies in other paths."""
    try:
        subs = pathdata.to_subpaths(pathdata.parse(contour))
    except pathdata.PathError:
        return ()
    pts = []
    for sp in subs:
        pts.append(sp.start)
        for s in sp.segs:
            pts.extend(s)
    return tuple((round(x, 2), round(y, 2)) for x, y in pts)


def of(layer: Layer) -> list[str]:
    try:
        return split(layer.get("pathData") or "")
    except pathdata.PathError:
        return []


def bounds(layer: Layer, index: int):
    cs = of(layer)
    if not 0 <= index < len(cs):
        return None
    pts = list(xform._path_points(cs[index]))
    if not pts:
        return None
    return (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))


# --------------------------------------------------------------------------- edits

def _path_blocks(doc: Document, layer: Layer):
    return [b for b in doc.blocks if layer.name and b.target == layer.name and b.prop == "pathData"]


def _edit(doc: Document, layer: Layer, fn, allow_count_change=True):
    """Apply fn(list_of_contours) -> list_of_contours to pathData and its animated values."""
    static = of(layer)
    n = len(static)
    values = []
    for b in _path_blocks(doc, layer):
        if b.keyframes:
            values += [(k, "value") for k in b.keyframes if k.value]
        else:
            values += [(b, a) for a in ("value_from", "value_to") if getattr(b, a)]
    for obj, attr in values:
        if len(split(getattr(obj, attr))) != n:
            raise ContourError("the animated pathData values don't have the same contours as the path; "
                               "edit the animation values instead")
    layer.props["pathData"] = join(fn(list(static)))
    for obj, attr in values:
        setattr(obj, attr, join(fn(split(getattr(obj, attr)))))


def delete(doc: Document, layer: Layer, index: int):
    def fn(cs):
        del cs[index]
        return cs
    _edit(doc, layer, fn)


def duplicate(doc: Document, layer: Layer, index: int, dx: float = 2.0, dy: float = 2.0) -> int:
    def fn(cs):
        cs.insert(index + 1, xform.map_path_data(cs[index], 1, 1, 0, 0, dx, dy))
        return cs
    _edit(doc, layer, fn)
    return index + 1


def add(doc: Document, layer: Layer, d: str) -> int:
    """Append the contours of path data `d`. Returns the index of the first new contour."""
    new = split(d)
    if not new:
        raise ContourError("no path data to add")
    start = len(of(layer))

    def fn(cs):
        return cs + new
    _edit(doc, layer, fn)
    return start


def reorder(doc: Document, layer: Layer, index: int, delta: int) -> int:
    j = index + delta

    def fn(cs):
        if 0 <= j < len(cs):
            cs[index], cs[j] = cs[j], cs[index]
        return cs
    _edit(doc, layer, fn)
    return j if 0 <= j < len(of(layer)) else index


def transform(doc: Document, layer: Layer, index: int, kx=1.0, ky=1.0, ax=0.0, ay=0.0, dx=0.0, dy=0.0):
    def fn(cs):
        cs[index] = xform.map_path_data(cs[index], kx, ky, ax, ay, dx, dy)
        return cs
    _edit(doc, layer, fn)


def split_into_layers(doc: Document, layer: Layer) -> list[Layer]:
    """Replace a multi-contour path with one path layer per contour (same style)."""
    cs = of(layer)
    if len(cs) < 2:
        raise ContourError("the path has only one contour")
    if _path_blocks(doc, layer):
        raise ContourError("the path's pathData is animated; it can't be split")
    parent = doc.parent_of(layer)
    i = parent.children.index(layer)
    base = layer.name or "path"
    new = []
    for n, c in enumerate(cs):
        l = layer.clone()
        l.comment = layer.comment if n == 0 else None
        l.props["pathData"] = c
        if n == 0:
            l.id = layer.id          # keeps selection; keeps the name, so animations stay attached
        else:
            l.name = doc.unique_name(f"{base}_{n + 1}")
        new.append(l)
    parent.children[i:i + 1] = new
    if layer.name and any(b.target == layer.name for b in doc.blocks):
        # Animations other than pathData (e.g. alpha, trim) applied to the whole path; copy them.
        for l in new[1:]:
            for b in [b for b in doc.blocks if b.target == layer.name]:
                nb = copy.deepcopy(b)
                from .model import new_id
                nb.id = new_id()
                nb.target = l.name
                nb.comment = None
                doc.blocks.append(nb)
    return new


# --------------------------------------------------------------------------- linked copies

def _same_space(doc: Document, a: Layer, b: Layer) -> bool:
    ma, mb = xform.parent_matrix(doc, a), xform.parent_matrix(doc, b)
    return all(abs(x - y) < 1e-6 for x, y in zip(ma, mb))


def find_matches(doc: Document, src: Layer, keys: set) -> list[tuple[Layer, int]]:
    """Contours in *other* paths (same coordinate space) identical to any of `keys`."""
    out = []
    if not keys:
        return out
    for l in doc.root.walk():
        if l is src or l.kind not in ("path", "clip-path") or not _same_space(doc, src, l):
            continue
        for i, c in enumerate(of(l)):
            if key(c) in keys:
                out.append((l, i))
    return out


def transform_matches(doc: Document, matches, kx=1.0, ky=1.0, ax=0.0, ay=0.0, dx=0.0, dy=0.0) -> list[str]:
    """Apply the same move/resize to the matched contours. Returns names of changed layers."""
    changed, notes = [], []
    for l, i in matches:
        try:
            transform(doc, l, i, kx, ky, ax, ay, dx, dy)
            changed.append(l.display_name())
        except ContourError as e:
            notes.append(f"{l.display_name()}: {e}")
    return list(dict.fromkeys(changed)) + notes


# --------------------------------------------------------------------------- one entry point for the UI

def selection_bounds(layer: Layer, contour: int | None):
    return bounds(layer, contour) if contour is not None else xform.bounds(layer)


def apply_to_selection(doc: Document, layer: Layer, contour: int | None, kx=1.0, ky=1.0, ax=0.0, ay=0.0,
                       dx=0.0, dy=0.0, move_matching=False, scale_strokes=True) -> list[str]:
    """Move / resize a layer, or one contour of a path. Returns notes for the user.

    With move_matching, identical copies of the moved shape(s) in other paths (for example
    a faint guide drawn under an animated streak) get the same change.
    """
    notes: list[str] = []
    matches = []
    if move_matching and layer.kind in ("path", "clip-path"):
        cs = of(layer)
        keys = {key(cs[contour])} if contour is not None and contour < len(cs) else {key(c) for c in cs}
        matches = find_matches(doc, layer, keys)
    if contour is not None:
        transform(doc, layer, contour, kx, ky, ax, ay, dx, dy)
    else:
        notes += xform.transform_layer(doc, layer, kx, ky, ax, ay, dx, dy, scale_strokes=scale_strokes)
    if matches:
        transform_matches(doc, matches, kx, ky, ax, ay, dx, dy)
    return notes
