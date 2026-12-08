"""QPainter renderer that follows Android VectorDrawable drawing rules.

* Group matrix: translate(-pivot) -> scale -> rotate -> translate(translate + pivot).
* Paths are mapped to device space and stroked there with
  ``strokeWidth * matrixScale`` (Android's getMatrixScale), so strokes don't skew.
* A clip-path clips the siblings that follow it, until the end of its group.
* Trimming applies to both fill and stroke (Android draws the trimmed path).
"""
from __future__ import annotations

from dataclasses import dataclass

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QImage, QPainter, QPainterPath, QPainterPathStroker, QPen, QTransform

from . import colors, pathdata
from .animation import Overrides, evaluate
from .model import Document, Layer

CAPS = {"butt": Qt.PenCapStyle.FlatCap, "round": Qt.PenCapStyle.RoundCap, "square": Qt.PenCapStyle.SquareCap}
JOINS = {"miter": Qt.PenJoinStyle.MiterJoin, "round": Qt.PenJoinStyle.RoundJoin, "bevel": Qt.PenJoinStyle.BevelJoin}


@dataclass
class DrawnShape:
    layer_id: int
    path: QPainterPath        # device space geometry (untrimmed outline for selection)
    hit: QPainterPath         # device space hit area (fill + stroke)
    matrix: QTransform | None = None   # layer coordinates -> device


def subpaths_to_qpath(subs, fill_type: str = "nonZero") -> QPainterPath:
    qp = QPainterPath()
    qp.setFillRule(Qt.FillRule.OddEvenFill if fill_type == "evenOdd" else Qt.FillRule.WindingFill)
    for sp in subs:
        qp.moveTo(*sp.start)
        for c1, c2, p in sp.segs:
            qp.cubicTo(c1[0], c1[1], c2[0], c2[1], p[0], p[1])
        if sp.closed:
            qp.closeSubpath()
    return qp


def path_from_data(d: str, fill_type: str = "nonZero") -> QPainterPath:
    try:
        return subpaths_to_qpath(pathdata.subpaths_cached(d or ""), fill_type)
    except pathdata.PathError:
        return QPainterPath()


def group_matrix(layer: Layer, ov: Overrides) -> QTransform:
    px, py = ov.float(layer, "pivotX"), ov.float(layer, "pivotY")
    m = QTransform.fromTranslate(-px, -py)
    m *= QTransform.fromScale(ov.float(layer, "scaleX"), ov.float(layer, "scaleY"))
    m *= QTransform().rotate(ov.float(layer, "rotation"))
    m *= QTransform.fromTranslate(ov.float(layer, "translateX") + px, ov.float(layer, "translateY") + py)
    return m


def matrix_scale(m: QTransform) -> float:
    """Android FullPath::getMatrixScale."""
    v1 = (m.m21(), m.m22())  # maps (0, 1)
    v2 = (m.m11(), m.m12())  # maps (1, 0)
    sx, sy = (v1[0] ** 2 + v1[1] ** 2) ** 0.5, (v2[0] ** 2 + v2[1] ** 2) ** 0.5
    cross = v1[0] * v2[1] - v1[1] * v2[0]
    mx = max(sx, sy)
    return abs(cross) / mx if mx > 0 else 0.0


def _qcolor(s, alpha: float) -> QColor | None:
    c = colors.parse(s) if isinstance(s, str) else None
    if c is None:
        if isinstance(s, str) and s.strip():
            c = (255, 255, 0, 255)  # unresolved resource reference: magenta
        else:
            return None
    a = c[0] / 255.0 * max(0.0, min(1.0, alpha))
    if a <= 0:
        return None
    return QColor(c[1], c[2], c[3], round(a * 255))


def _draw_group(p: QPainter, layer: Layer, m: QTransform, ov: Overrides, shapes: list | None, hidden: set):
    p.save()
    for ch in layer.children:
        if ch.id in hidden:
            continue
        if ch.kind == "group":
            _draw_group(p, ch, group_matrix(ch, ov) * m, ov, shapes, hidden)
        elif ch.kind == "clip-path":
            clip = m.map(path_from_data(ov.value(ch, "pathData")))
            p.setClipPath(clip, Qt.ClipOperation.IntersectClip)
            if shapes is not None:
                shapes.append(DrawnShape(ch.id, clip, QPainterPath(), m))
        elif ch.kind == "path":
            _draw_path(p, ch, m, ov, shapes)
    p.restore()


def _draw_path(p: QPainter, layer: Layer, m: QTransform, ov: Overrides, shapes: list | None):
    d = ov.value(layer, "pathData") or ""
    fill_type = layer.get("fillType")
    try:
        subs = pathdata.subpaths_cached(d)
    except pathdata.PathError:
        return
    ts, te, to = ov.float(layer, "trimPathStart"), ov.float(layer, "trimPathEnd"), ov.float(layer, "trimPathOffset")
    full = m.map(subpaths_to_qpath(subs, fill_type))
    draw = full
    if ts != 0.0 or te != 1.0:
        draw = m.map(subpaths_to_qpath(pathdata.trim_subpaths(subs, ts, te, to), fill_type))
    fill = _qcolor(ov.value(layer, "fillColor"), ov.float(layer, "fillAlpha"))
    if fill is not None:
        p.fillPath(draw, fill)
    stroke = _qcolor(ov.value(layer, "strokeColor"), ov.float(layer, "strokeAlpha"))
    sw = ov.float(layer, "strokeWidth") * matrix_scale(m)
    pen = None
    if stroke is not None and sw > 0:
        pen = QPen(stroke, sw)
        pen.setCapStyle(CAPS.get(layer.get("strokeLineCap"), Qt.PenCapStyle.FlatCap))
        pen.setJoinStyle(JOINS.get(layer.get("strokeLineJoin"), Qt.PenJoinStyle.MiterJoin))
        pen.setMiterLimit(layer.get_float("strokeMiterLimit"))
        p.strokePath(draw, pen)
    if shapes is not None:
        hit = QPainterPath(full)
        stroker = QPainterPathStroker()
        stroker.setWidth(max(sw, 4.0))
        hit = hit.united(stroker.createStroke(full)) if pen is not None or fill is None else hit
        shapes.append(DrawnShape(layer.id, full, hit, m))


def render(p: QPainter, doc: Document, ov: Overrides, view: QTransform, shapes: list | None = None,
           hidden: set | None = None):
    """Draw doc with viewport->device transform `view`. Collects DrawnShape in `shapes`."""
    vw, vh = doc.viewport
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setClipPath(view.map(_rect_path(0, 0, vw, vh)))
    _draw_group(p, doc.root, view, ov, shapes, hidden or set())
    p.restore()


def _rect_path(x, y, w, h) -> QPainterPath:
    qp = QPainterPath()
    qp.addRect(QRectF(x, y, w, h))
    return qp


def render_image(doc: Document, width: int, height: int, time_ms: float | None = 0.0,
                 ov: Overrides | None = None, shapes: list | None = None, hidden: set | None = None) -> QImage:
    """Render to a transparent ARGB image of the given pixel size (vector alpha applied)."""
    if ov is None:
        ov = evaluate(doc, time_ms) if time_ms is not None else Overrides()
    img = QImage(max(1, width), max(1, height), QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    vw, vh = doc.viewport
    view = QTransform.fromScale(width / vw, height / vh)
    p = QPainter(img)
    render(p, doc, ov, view, shapes, hidden)
    p.end()
    alpha = ov.float(doc.root, "alpha")
    if alpha < 1.0:
        out = QImage(img.size(), QImage.Format.Format_ARGB32_Premultiplied)
        out.fill(Qt.GlobalColor.transparent)
        p = QPainter(out)
        p.setOpacity(max(0.0, alpha))
        p.drawImage(QPointF(0, 0), img)
        p.end()
        img = out
    return img
