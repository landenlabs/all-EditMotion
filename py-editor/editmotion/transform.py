"""Move / resize layers by rewriting their geometry.

The map applied is  p -> a + K * (p - a) + d  with K = diag(kx, ky), anchor a, offset d,
expressed in the *parent* coordinates of the selected layer.

For a group G (matrix  T(t + p) R S T(-p))  the identity

    A o M_G  ==  M_G' o A      with  pivot' = A(pivot),  translate' = K * translate

holds whenever K commutes with R S (uniform scale, or no rotation).  So a group is
moved/resized by mapping its pivot, scaling its translation and applying the same A to
all of its content, recursively.  Rotation / scale animations keep working, and animated
translate / pivot / pathData values are rewritten the same way.
"""
from __future__ import annotations

import math

from . import pathdata
from .animation import Overrides
from .model import Document, Layer

Mat = tuple[float, float, float, float, float, float]
IDENTITY: Mat = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def mat_mul(m1: Mat, m2: Mat) -> Mat:
    """m1 * m2: apply m2 first, then m1 (SVG convention)."""
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (a1 * a2 + c1 * b2, b1 * a2 + d1 * b2, a1 * c2 + c1 * d2, b1 * c2 + d1 * d2,
            a1 * e2 + c1 * f2 + e1, b1 * e2 + d1 * f2 + f1)


def mat_apply(m: Mat, x: float, y: float) -> tuple[float, float]:
    a, b, c, d, e, f = m
    return a * x + c * y + e, b * x + d * y + f


def mat_invert(m: Mat) -> Mat | None:
    a, b, c, d, e, f = m
    det = a * d - b * c
    if abs(det) < 1e-12:
        return None
    ia, ib, ic, id_ = d / det, -b / det, -c / det, a / det
    return (ia, ib, ic, id_, -(ia * e + ic * f), -(ib * e + id_ * f))


def group_matrix(g: Layer, ov: Overrides | None = None) -> Mat:
    ov = ov or Overrides()
    px, py = ov.float(g, "pivotX"), ov.float(g, "pivotY")
    sx, sy = ov.float(g, "scaleX"), ov.float(g, "scaleY")
    r = math.radians(ov.float(g, "rotation"))
    tx, ty = ov.float(g, "translateX"), ov.float(g, "translateY")
    m = (1.0, 0.0, 0.0, 1.0, -px, -py)
    m = mat_mul((sx, 0.0, 0.0, sy, 0.0, 0.0), m)
    m = mat_mul((math.cos(r), math.sin(r), -math.sin(r), math.cos(r), 0.0, 0.0), m)
    return mat_mul((1.0, 0.0, 0.0, 1.0, tx + px, ty + py), m)


def parent_matrix(doc: Document, layer: Layer, ov: Overrides | None = None) -> Mat:
    """Maps the parent coordinates of `layer` to viewport coordinates."""
    chain = []
    p = doc.parent_of(layer)
    while p is not None and p.kind == "group":
        chain.append(p)
        p = doc.parent_of(p)
    # chain is nearest ancestor first; build m = M_outer * ... * M_parent.
    m = IDENTITY
    for g in reversed(chain):
        m = mat_mul(m, group_matrix(g, ov))
    return m


# --------------------------------------------------------------------------- bounds

def _path_points(d: str):
    try:
        subs = pathdata.subpaths_cached(d or "")
    except pathdata.PathError:
        return
    for sp in subs:
        if not sp.segs:
            continue
        yield sp.start
        p0 = sp.start
        for s in sp.segs:
            for i in range(1, 9):
                yield pathdata.cubic_point(p0, *s, i / 8)
            p0 = s[2]


def _points(layer: Layer, m: Mat, ov: Overrides, include_clip: bool):
    if layer.kind in ("path", "clip-path"):
        if layer.kind == "clip-path" and not include_clip:
            return
        for x, y in _path_points(ov.value(layer, "pathData")):
            yield mat_apply(m, x, y)
        return
    if layer.kind == "group":
        m = mat_mul(m, group_matrix(layer, ov))
    for c in layer.children:
        yield from _points(c, m, ov, include_clip)


def bounds(layer: Layer, ov: Overrides | None = None) -> tuple[float, float, float, float] | None:
    """Geometry bounds (x0, y0, x1, y1) of the layer in its parent's coordinates."""
    ov = ov or Overrides()
    pts = list(_points(layer, IDENTITY, ov, include_clip=layer.kind == "clip-path"))
    if not pts:
        return None
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


# --------------------------------------------------------------------------- path rewrite

def _fmt(nodes) -> str:
    return pathdata.format_nodes(nodes, 3)


def map_path_data(d: str, kx: float, ky: float, ax: float, ay: float, dx: float, dy: float) -> str:
    """Apply p -> a + K(p - a) + d to path data, keeping its commands when possible."""
    if not d:
        return d
    nodes = pathdata.parse(d)
    out = _map_nodes(nodes, kx, ky, ax, ay, dx, dy)
    if out is None:  # rotated arcs under non-uniform scale: fall back to cubics
        m = (kx, 0.0, 0.0, ky, ax - kx * ax + dx, ay - ky * ay + dy)
        return pathdata.format_subpaths(pathdata.transform_subpaths(pathdata.to_subpaths(nodes), m))
    return _fmt(out)


def _map_nodes(nodes, kx, ky, ax, ay, dx, dy):
    def px(x):
        return ax + kx * (x - ax) + dx

    def py(y):
        return ay + ky * (y - ay) + dy

    out = []
    for ni, (c, p) in enumerate(nodes):
        C = c.upper()
        rel = c.islower()
        q = list(p)
        if C == "Z":
            out.append((c, q))
            continue
        k = pathdata.ARG_COUNT[C.lower()]
        for g in range(0, len(q), k):
            first_abs = rel and C == "M" and ni == 0 and g == 0  # leading 'm' is absolute
            if C == "H":
                q[g] = q[g] * kx if rel else px(q[g])
            elif C == "V":
                q[g] = q[g] * ky if rel else py(q[g])
            elif C == "A":
                rx, ry, rot, large, sweep = q[g:g + 5]
                rmod = rot % 180
                if abs(abs(kx) - abs(ky)) < 1e-12:
                    rx, ry = rx * abs(kx), ry * abs(kx)
                elif abs(rmod) < 1e-9 or abs(rmod - 180) < 1e-9:
                    rx, ry = rx * abs(kx), ry * abs(ky)
                elif abs(rmod - 90) < 1e-9:
                    rx, ry = rx * abs(ky), ry * abs(kx)
                else:
                    return None
                if kx * ky < 0:
                    sweep = 0.0 if sweep else 1.0
                    rot = -rot
                q[g:g + 5] = [rx, ry, rot, large, sweep]
                if rel:
                    q[g + 5] *= kx
                    q[g + 6] *= ky
                else:
                    q[g + 5], q[g + 6] = px(q[g + 5]), py(q[g + 6])
            else:
                for i in range(g, g + k, 2):
                    if rel and not first_abs:
                        q[i] *= kx
                        q[i + 1] *= ky
                    else:
                        q[i], q[i + 1] = px(q[i]), py(q[i + 1])
        out.append((c, q))
    return out


# --------------------------------------------------------------------------- apply

def transform_layer(doc: Document, layer: Layer, kx: float = 1.0, ky: float = 1.0,
                    ax: float = 0.0, ay: float = 0.0, dx: float = 0.0, dy: float = 0.0,
                    scale_strokes: bool = True) -> list[str]:
    """Move / scale `layer` (in its parent's coordinates). Returns notes for the user."""
    notes: list[str] = []
    stroke_k = math.sqrt(abs(kx * ky))
    uniform = abs(kx - ky) < 1e-12

    def mx(v):
        return ax + kx * (v - ax) + dx

    def my(v):
        return ay + ky * (v - ay) + dy

    def blocks(l: Layer, prop: str):
        return [b for b in doc.blocks if l.name and b.target == l.name and b.prop == prop]

    def map_block_values(l: Layer, prop: str, fn):
        for b in blocks(l, prop):
            if b.keyframes:
                for kf in b.keyframes:
                    if kf.value is not None:
                        kf.value = fn(kf.value)
            else:
                if b.value_from is not None:
                    b.value_from = fn(b.value_from)
                if b.value_to is not None:
                    b.value_to = fn(b.value_to)

    def num(fn):
        def g(v):
            try:
                return round(fn(float(v)), 4)
            except (TypeError, ValueError):
                return v
        return g

    def path_fn(v):
        try:
            return map_path_data(str(v), kx, ky, ax, ay, dx, dy)
        except pathdata.PathError:
            return v

    def do(l: Layer):
        if l.kind in ("path", "clip-path"):
            d = l.props.get("pathData")
            if d:
                l.props["pathData"] = path_fn(d)
            map_block_values(l, "pathData", path_fn)
            if l.kind == "path" and scale_strokes and stroke_k != 1.0:
                if "strokeWidth" in l.props:
                    l.props["strokeWidth"] = round(l.get_float("strokeWidth") * stroke_k, 4)
                map_block_values(l, "strokeWidth", num(lambda v: v * stroke_k))
            return
        if l.kind == "group":
            px, py = l.get_float("pivotX"), l.get_float("pivotY")
            if mx(px) != px or "pivotX" in l.props:
                l.props["pivotX"] = round(mx(px), 4)
            if my(py) != py or "pivotY" in l.props:
                l.props["pivotY"] = round(my(py), 4)
            for k, f in (("translateX", kx), ("translateY", ky)):
                if k in l.props and f != 1.0:
                    l.props[k] = round(l.get_float(k) * f, 4)
            map_block_values(l, "pivotX", num(mx))
            map_block_values(l, "pivotY", num(my))
            if kx != 1.0:
                map_block_values(l, "translateX", num(lambda v: v * kx))
            if ky != 1.0:
                map_block_values(l, "translateY", num(lambda v: v * ky))
            if not uniform and (l.get_float("rotation") % 360 or blocks(l, "rotation")):
                notes.append(f"'{l.display_name()}' is rotated; an unequal width/height scale "
                             f"can't be exact inside it")
        for c in l.children:
            do(c)

    do(layer)
    return list(dict.fromkeys(notes))
