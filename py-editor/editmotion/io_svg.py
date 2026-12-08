"""SVG import (into the vector model) and export (static or SMIL animated)."""
from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

from . import colors, pathdata
from .animation import Overrides, evaluate
from .model import Document, Layer, fmt_float

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
IDENTITY = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)

INHERITED = ("fill", "fill-opacity", "fill-rule", "stroke", "stroke-width", "stroke-opacity",
             "stroke-linecap", "stroke-linejoin", "stroke-miterlimit", "stroke-dasharray", "color", "visibility",
             "clip-rule")
NON_INHERITED = ("opacity", "display", "clip-path", "mask", "transform")

CSS_NAMED = None


# =========================================================================== helpers

def _local(tag) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.split("}", 1)[1] if tag.startswith("{") else tag


def _num(v, default=0.0) -> float:
    if v is None:
        return default
    m = re.match(r"\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)", str(v))
    return float(m.group(1)) if m else default


def _nums(s: str) -> list[float]:
    return [float(x) for x in re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", s or "")]


def mat_mul(m1, m2):
    """m1 * m2 in SVG convention: apply m2 first, then m1."""
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (a1 * a2 + c1 * b2, b1 * a2 + d1 * b2, a1 * c2 + c1 * d2, b1 * c2 + d1 * d2,
            a1 * e2 + c1 * f2 + e1, b1 * e2 + d1 * f2 + f1)


def parse_transform(s: str | None):
    m = IDENTITY
    if not s:
        return m
    for name, args in re.findall(r"(matrix|translate|scale|rotate|skewX|skewY)\s*\(([^)]*)\)", s):
        v = _nums(args)
        if name == "matrix" and len(v) == 6:
            t = tuple(v)
        elif name == "translate":
            t = (1, 0, 0, 1, v[0] if v else 0, v[1] if len(v) > 1 else 0)
        elif name == "scale":
            sx = v[0] if v else 1
            t = (sx, 0, 0, v[1] if len(v) > 1 else sx, 0, 0)
        elif name == "rotate":
            a = math.radians(v[0] if v else 0)
            t = (math.cos(a), math.sin(a), -math.sin(a), math.cos(a), 0, 0)
            if len(v) >= 3:
                t = mat_mul(mat_mul((1, 0, 0, 1, v[1], v[2]), t), (1, 0, 0, 1, -v[1], -v[2]))
        elif name == "skewX":
            t = (1, 0, math.tan(math.radians(v[0] if v else 0)), 1, 0, 0)
        elif name == "skewY":
            t = (1, math.tan(math.radians(v[0] if v else 0)), 0, 1, 0, 0)
        else:
            continue
        m = mat_mul(m, t)
    return m


def decompose(m):
    """Return Android group props for a skew free matrix, else None."""
    a, b, c, d, e, f = m
    sx = math.hypot(a, b)
    if sx < 1e-12:
        return None
    rot = math.atan2(b, a)
    sy = (a * d - b * c) / sx
    if abs(c - (-sy * math.sin(rot))) > 1e-6 or abs(d - sy * math.cos(rot)) > 1e-6:
        return None
    return {"translateX": e, "translateY": f, "rotation": math.degrees(rot), "scaleX": sx, "scaleY": sy}


def _parse_style(s: str | None) -> dict:
    out = {}
    for part in (s or "").split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            out[k.strip()] = v.strip()
    return out


def _parse_css(text: str) -> list[tuple[str, dict]]:
    rules = []
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    for sel, body in re.findall(r"([^{}]+)\{([^}]*)\}", text):
        decl = _parse_style(body)
        for s in sel.split(","):
            s = s.strip()
            if s:
                rules.append((s, decl))
    return rules


def _named_color(name: str) -> str | None:
    try:
        from PyQt6.QtGui import QColor
    except ImportError:  # pragma: no cover
        return None
    if QColor.isValidColorName(name):
        c = QColor(name)
        return f"#{c.red():02x}{c.green():02x}{c.blue():02x}"
    return None


def parse_svg_color(v: str | None, current: str | None = None) -> tuple[str | None, float]:
    """SVG paint -> ('#rrggbb' or None, alpha). url(#...) is resolved by the caller."""
    if v is None:
        return None, 1.0
    v = v.strip()
    if v in ("none", "transparent", ""):
        return None, 1.0
    if v == "currentColor":
        return parse_svg_color(current or "#000000")
    m = re.match(r"rgba?\(([^)]*)\)", v)
    if m:
        parts = [p.strip() for p in re.split(r"[,\s/]+", m.group(1)) if p.strip()]
        rgb = []
        for p in parts[:3]:
            rgb.append(round(float(p[:-1]) * 2.55) if p.endswith("%") else round(float(p)))
        a = 1.0
        if len(parts) > 3:
            a = float(parts[3][:-1]) / 100 if parts[3].endswith("%") else float(parts[3])
        r, g, b = (max(0, min(255, x)) for x in rgb)
        return f"#{r:02x}{g:02x}{b:02x}", a
    if v.startswith("#"):
        c = colors.parse(v if len(v) in (4, 7) else v[:7])
        if c:
            return f"#{c[1]:02x}{c[2]:02x}{c[3]:02x}", 1.0
        return None, 1.0
    named = _named_color(v)
    return (named, 1.0) if named else (None, 1.0)


# =========================================================================== import

class _SvgImporter:
    def __init__(self, root: ET.Element):
        self.root = root
        self.warnings: list[str] = []
        self._warned: set[str] = set()
        self.by_id: dict[str, ET.Element] = {}
        for el in root.iter():
            i = el.get("id")
            if i:
                self.by_id[i] = el
        self.css: list[tuple[str, dict]] = []
        for el in root.iter():
            if _local(el.tag) == "style" and el.text:
                self.css += _parse_css(el.text)
        self.used_names: set[str] = set()

    def warn(self, msg: str):
        if msg not in self._warned:
            self._warned.add(msg)
            self.warnings.append(msg)

    def name_for(self, el) -> str | None:
        n = el.get("id")
        if not n:
            return None
        n = re.sub(r"[^A-Za-z0-9_]", "_", n)
        base, i = n, 2
        while n in self.used_names:
            n = f"{base}_{i}"
            i += 1
        self.used_names.add(n)
        return n

    def styles(self, el) -> dict:
        """Presentation attributes < CSS rules < style attribute."""
        st = {}
        for k in INHERITED + NON_INHERITED:
            if el.get(k) is not None:
                st[k] = el.get(k)
        tag, classes, eid = _local(el.tag), (el.get("class") or "").split(), el.get("id")
        for sel, decl in self.css:
            if (sel == tag or (sel.startswith(".") and sel[1:] in classes) or
                    (sel.startswith("#") and sel[1:] == eid) or
                    (sel.startswith(tag + ".") and sel.split(".", 1)[1] in classes)):
                st.update(decl)
        st.update(_parse_style(el.get("style")))
        return st

    # ---- paint
    def paint(self, value: str | None, ctx: dict) -> tuple[str | None, float]:
        if value and value.strip().startswith("url("):
            m = re.match(r"url\(\s*['\"]?#([^)'\"]+)['\"]?\s*\)", value.strip())
            grad = self.by_id.get(m.group(1)) if m else None
            if grad is not None:
                stops = self._stops(grad)
                if stops:
                    self.warn("gradients are not supported yet; replaced by their first stop color")
                    col, a = parse_svg_color(stops[0].get("stop-color") or
                                             _parse_style(stops[0].get("style")).get("stop-color", "#000"))
                    op = stops[0].get("stop-opacity") or _parse_style(stops[0].get("style")).get("stop-opacity")
                    return col, a * (_num(op, 1.0) if op else 1.0)
            fallback = value.split(")", 1)[1].strip() if ")" in value else ""
            return parse_svg_color(fallback or "none", ctx.get("color"))
        return parse_svg_color(value, ctx.get("color"))

    def _stops(self, grad):
        stops = [s for s in grad if _local(s.tag) == "stop"]
        href = grad.get("{%s}href" % XLINK_NS) or grad.get("href")
        if not stops and href and href.startswith("#") and href[1:] in self.by_id:
            return self._stops(self.by_id[href[1:]])
        return stops

    # ---- tree
    def run(self) -> Document:
        r = self.root
        vb = _nums(r.get("viewBox") or "")
        w_attr, h_attr = r.get("width"), r.get("height")
        if len(vb) == 4 and vb[2] > 0 and vb[3] > 0:
            ox, oy, vw, vh = vb
        else:
            ox = oy = 0.0
            vw = _num(w_attr, 24.0) if w_attr and "%" not in w_attr else 24.0
            vh = _num(h_attr, 24.0) if h_attr and "%" not in h_attr else 24.0
        w = _num(w_attr, vw) if w_attr and "%" not in w_attr else vw
        h = _num(h_attr, vh) if h_attr and "%" not in h_attr else vh
        root = Layer("vector", {"width": float(w), "height": float(h),
                                "viewportWidth": float(vw), "viewportHeight": float(vh)})
        m = (1, 0, 0, 1, -ox, -oy) if (ox or oy) else IDENTITY
        ctx = {"fill": "black", "stroke": "none", "opacity": 1.0}
        self.children(r, root, m, ctx)
        doc = Document(root)
        doc.source_format = "svg"
        doc.warnings = self.warnings
        return doc

    def inherit(self, el, ctx: dict) -> tuple[dict, dict]:
        st = self.styles(el)
        new = dict(ctx)
        for k in INHERITED:
            if k in st and st[k] != "inherit":
                new[k] = st[k]
        new["opacity"] = ctx.get("opacity", 1.0) * _num(st.get("opacity"), 1.0)
        return new, st

    def children(self, el, parent: Layer, m, ctx: dict):
        for ch in el:
            self.element(ch, parent, m, ctx)

    def element(self, el, parent: Layer, m, ctx: dict):
        tag = _local(el.tag)
        if tag in ("defs", "style", "title", "desc", "metadata", "clipPath", "mask", "symbol",
                   "linearGradient", "radialGradient", "pattern", "filter", "marker", ""):
            return
        if tag in ("animate", "animateTransform", "animateMotion", "animateColor", "set"):
            self.warn("SVG (SMIL) animations are not imported; only the static drawing is")
            return
        if tag in ("text", "image", "foreignObject", "switch"):
            self.warn(f"<{tag}> elements are not supported and were skipped")
            return
        ctx2, st = self.inherit(el, ctx)
        if st.get("display") == "none" or ctx2.get("visibility") in ("hidden", "collapse"):
            return
        if "mask" in st and st["mask"] != "none":
            self.warn("masks are not supported; masked content is drawn unmasked")
        if _num(st.get("opacity"), 1.0) < 1.0 and tag in ("g", "svg", "use") and len(el) > 1:
            self.warn("group opacity was pushed down to each child (overlaps may look different)")
        own = parse_transform(st.get("transform"))
        if tag == "svg":
            own = mat_mul(own, (1, 0, 0, 1, _num(el.get("x")), _num(el.get("y"))))
        if tag == "use":
            own = mat_mul(own, (1, 0, 0, 1, _num(el.get("x")), _num(el.get("y"))))

        # Clip paths: wrap the element in a group that starts with the clip-path layer.
        clip_ref = st.get("clip-path")
        if clip_ref and clip_ref != "none":
            mm = re.match(r"url\(\s*['\"]?#([^)'\"]+)['\"]?\s*\)", clip_ref)
            cp = self.by_id.get(mm.group(1)) if mm else None
            if cp is not None:
                full = mat_mul(m, own)
                wrapper = Layer("group")
                cd = self.clip_data(cp, full)
                if cd:
                    wrapper.children.append(Layer("clip-path", {"pathData": cd}))
                parent.children.append(wrapper)
                parent, m = wrapper, m  # element itself still applies `own` below

        if tag in ("g", "svg", "use", "a"):
            combined = mat_mul(m, own)
            props = decompose(combined) if combined != IDENTITY else {}
            group = Layer("group")
            name = self.name_for(el)
            if name:
                group.name = name
            if props is not None:
                for k, v in props.items():
                    default = 1.0 if k.startswith("scale") else 0.0
                    if abs(v - default) > 1e-9:
                        group.props[k] = round(v, 5)
                inner = IDENTITY
            else:
                inner = combined
            parent.children.append(group)
            if tag == "use":
                href = el.get("{%s}href" % XLINK_NS) or el.get("href") or ""
                ref = self.by_id.get(href[1:]) if href.startswith("#") else None
                if ref is None:
                    self.warn(f"<use> reference {href!r} not found")
                elif _local(ref.tag) == "symbol":
                    self.children(ref, group, inner, ctx2)
                else:
                    self.element(ref, group, inner, ctx2)
            else:
                self.children(el, group, inner, ctx2)
            if not group.children:
                parent.children.remove(group)
            return

        d = self.shape_data(el, tag)
        if d is None:
            self.warn(f"<{tag}> elements are not supported and were skipped")
            return
        if not d:
            return
        full = mat_mul(m, own)
        try:
            d = pathdata.transform_path_data(d, full)
        except pathdata.PathError as e:
            self.warn(f"bad path data skipped: {e}")
            return
        layer = Layer("path", {"pathData": d})
        name = self.name_for(el)
        if name:
            layer.name = name
        self.style_path(layer, ctx2, full)
        parent.children.append(layer)

    def clip_data(self, cp, m) -> str:
        parts = []
        cm = mat_mul(m, parse_transform(cp.get("transform")))
        if cp.get("clipPathUnits") == "objectBoundingBox":
            self.warn("clipPathUnits=objectBoundingBox is not supported")
        for ch in cp:
            tag = _local(ch.tag)
            if tag == "use":
                href = ch.get("{%s}href" % XLINK_NS) or ch.get("href") or ""
                ref = self.by_id.get(href[1:]) if href.startswith("#") else None
                if ref is None:
                    continue
                own = mat_mul(parse_transform(ch.get("transform")),
                              (1, 0, 0, 1, _num(ch.get("x")), _num(ch.get("y"))))
                ch, tag = ref, _local(ref.tag)
            else:
                own = IDENTITY
            d = self.shape_data(ch, tag)
            if d:
                t = mat_mul(mat_mul(cm, own), parse_transform(self.styles(ch).get("transform")))
                try:
                    parts.append(pathdata.transform_path_data(d, t))
                except pathdata.PathError:
                    pass
        return " ".join(parts)

    @staticmethod
    def shape_data(el, tag) -> str | None:
        f = pathdata.fmt_num
        g = lambda k, dflt=0.0: _num(el.get(k), dflt)  # noqa: E731
        if tag == "path":
            return (el.get("d") or "").strip()
        if tag == "rect":
            x, y, w, h = g("x"), g("y"), g("width"), g("height")
            if w <= 0 or h <= 0:
                return ""
            rx, ry = el.get("rx"), el.get("ry")
            rx = _num(rx) if rx is not None else (_num(ry) if ry is not None else 0.0)
            ry = _num(ry) if ry is not None else rx
            rx, ry = min(rx, w / 2), min(ry, h / 2)
            if rx <= 0 or ry <= 0:
                return f"M{f(x)},{f(y)}H{f(x + w)}V{f(y + h)}H{f(x)}Z"
            return (f"M{f(x + rx)},{f(y)}H{f(x + w - rx)}A{f(rx)},{f(ry)} 0,0 1,{f(x + w)},{f(y + ry)}"
                    f"V{f(y + h - ry)}A{f(rx)},{f(ry)} 0,0 1,{f(x + w - rx)},{f(y + h)}"
                    f"H{f(x + rx)}A{f(rx)},{f(ry)} 0,0 1,{f(x)},{f(y + h - ry)}"
                    f"V{f(y + ry)}A{f(rx)},{f(ry)} 0,0 1,{f(x + rx)},{f(y)}Z")
        if tag in ("circle", "ellipse"):
            cx, cy = g("cx"), g("cy")
            if tag == "circle":
                rx = ry = g("r")
            else:
                rx, ry = g("rx"), g("ry")
            if rx <= 0 or ry <= 0:
                return ""
            return (f"M{f(cx - rx)},{f(cy)}A{f(rx)},{f(ry)} 0,1 0,{f(cx + rx)},{f(cy)}"
                    f"A{f(rx)},{f(ry)} 0,1 0,{f(cx - rx)},{f(cy)}Z")
        if tag == "line":
            return f"M{f(g('x1'))},{f(g('y1'))}L{f(g('x2'))},{f(g('y2'))}"
        if tag in ("polyline", "polygon"):
            v = _nums(el.get("points") or "")
            if len(v) < 4:
                return ""
            pts = [f"{f(v[i])},{f(v[i + 1])}" for i in range(0, len(v) - 1, 2)]
            return "M" + pts[0] + "L" + " ".join(pts[1:]) + ("Z" if tag == "polygon" else "")
        return None

    def style_path(self, layer: Layer, ctx: dict, m):
        op = ctx.get("opacity", 1.0)
        fill, fa = self.paint(ctx.get("fill"), ctx)
        if fill:
            layer.props["fillColor"] = fill
            alpha = fa * _num(ctx.get("fill-opacity"), 1.0) * op
            if alpha < 1:
                layer.props["fillAlpha"] = round(alpha, 4)
        if ctx.get("fill-rule") == "evenodd":
            layer.props["fillType"] = "evenOdd"
        stroke, sa = self.paint(ctx.get("stroke"), ctx)
        sw = _num(ctx.get("stroke-width"), 1.0)
        if stroke and sw > 0:
            scale = math.sqrt(abs(m[0] * m[3] - m[1] * m[2])) or 1.0
            layer.props["strokeColor"] = stroke
            layer.props["strokeWidth"] = round(sw * scale, 4)
            alpha = sa * _num(ctx.get("stroke-opacity"), 1.0) * op
            if alpha < 1:
                layer.props["strokeAlpha"] = round(alpha, 4)
            cap = ctx.get("stroke-linecap")
            if cap in ("round", "square"):
                layer.props["strokeLineCap"] = cap
            join = ctx.get("stroke-linejoin")
            if join in ("round", "bevel"):
                layer.props["strokeLineJoin"] = join
            ml = ctx.get("stroke-miterlimit")
            if ml is not None and _num(ml, 4.0) != 4.0:
                layer.props["strokeMiterLimit"] = _num(ml, 4.0)
        if (ctx.get("stroke-dasharray") or "none") != "none":
            self.warn("stroke-dasharray is not supported")


def loads(text: str) -> Document:
    try:
        root = ET.fromstring(text)
    except ET.ParseError as e:
        from .io_android import ImportError_
        raise ImportError_(f"XML error: {e}") from e
    if _local(root.tag) != "svg":
        from .io_android import ImportError_
        raise ImportError_(f"not an SVG file: root element is <{_local(root.tag)}>")
    return _SvgImporter(root).run()


def load(path: str) -> Document:
    with open(path, encoding="utf-8") as f:
        doc = loads(f.read())
    doc.source_path = path
    return doc


# =========================================================================== export

def _svg_color(s) -> tuple[str, float] | None:
    c = colors.parse(s) if isinstance(s, str) else None
    if c is None:
        return None
    return f"#{c[1]:02x}{c[2]:02x}{c[3]:02x}", c[0] / 255.0


def _f(v: float) -> str:
    return fmt_float(round(v, 4))


def _attr_str(attrs: list[tuple[str, str]]) -> str:
    return "".join(f' {k}="{escape(str(v), {chr(34): "&quot;"})}"' for k, v in attrs)


def _group_transform(tx, ty, px, py, r, sx, sy) -> str:
    parts = []
    if tx + px or ty + py:
        parts.append(f"translate({_f(tx + px)} {_f(ty + py)})")
    if r:
        parts.append(f"rotate({_f(r)})")
    if sx != 1 or sy != 1:
        parts.append(f"scale({_f(sx)} {_f(sy)})")
    if px or py:
        parts.append(f"translate({_f(-px)} {_f(-py)})")
    return " ".join(parts)


def _dash(ts: float, te: float, to: float) -> tuple[str, str]:
    """stroke-dasharray / dashoffset (pathLength=1) that mimic Android trimming."""
    s, e = math.fmod(ts + to, 1.0), math.fmod(te + to, 1.0)
    s, e = max(0.0, s), max(0.0, e)
    if ts == 0.0 and te == 1.0:
        return "1 0", "0"
    if s > e:
        return f"{_f(e)} {_f(s - e)} {_f(1 - s)} 10", "0"
    if e - s <= 0:
        return "0 10", "5"
    return f"{_f(e - s)} 10", _f(-s)


class _SvgWriter:
    """Builds the SVG. With `sampler`, animated attributes get SMIL <animate> children."""

    def __init__(self, doc: Document, ov: Overrides, sampler=None):
        self.doc = doc
        self.ov = ov
        self.sampler = sampler
        self.lines: list[str] = []
        self.defs: list[str] = []
        self.clip_ids = 0

    def out(self, level, s):
        self.lines.append("  " * level + s)

    def animated(self, layer: Layer, *props) -> bool:
        return self.sampler is not None and self.sampler.animated(layer, props)

    def anim(self, level, layer, attr, fn, props, kind="animate", ttype=None, discrete=False, sink=None):
        if self.sampler is None or not self.sampler.animated(layer, props):
            return
        for el in self.sampler.elements(layer, props, attr, fn, kind, ttype, discrete):
            (sink.append if sink is not None else lambda s: self.out(level, s))(("  " * level if sink is not None else "") + el)

    def write(self) -> str:
        doc, ov = self.doc, self.ov
        vw, vh = doc.viewport
        w, h = doc.size_dp
        body_start = len(self.lines)
        root = doc.root
        alpha = ov.float(root, "alpha")
        self.out(1, f'<g{_attr_str([("opacity", _f(alpha))] if alpha != 1 else [])}>')
        self.anim(2, root, "opacity", lambda o: _f(o.float(root, "alpha")), ("alpha",))
        self.children(root, 2)
        self.out(1, "</g>")
        body = self.lines[body_start:]
        head = ['<?xml version="1.0" encoding="UTF-8"?>',
                f'<svg xmlns="http://www.w3.org/2000/svg" width="{_f(w)}" height="{_f(h)}" '
                f'viewBox="0 0 {_f(vw)} {_f(vh)}">']
        if self.defs:
            head.append("  <defs>")
            head += ["    " + d for d in self.defs]
            head.append("  </defs>")
        return "\n".join(head + body + ["</svg>", ""])

    def children(self, layer: Layer, level: int):
        closes = 0
        for ch in layer.children:
            if ch.kind == "clip-path":
                cid = f"clip{self.clip_ids}"
                self.clip_ids += 1
                d = self.ov.value(ch, "pathData") or ""
                anim: list[str] = []
                self.anim(0, ch, "d", lambda o, ch=ch: o.value(ch, "pathData") or "", ("pathData",), sink=anim)
                if anim:
                    self.defs.append(f'<clipPath id="{cid}"><path d="{escape(d)}">')
                    self.defs += ["  " + a.strip() for a in anim]
                    self.defs.append("</path></clipPath>")
                else:
                    self.defs.append(f'<clipPath id="{cid}"><path d="{escape(d)}"/></clipPath>')
                self.out(level, f'<g clip-path="url(#{cid})">')
                level += 1
                closes += 1
            elif ch.kind == "group":
                self.group(ch, level)
            elif ch.kind == "path":
                self.path(ch, level)
        for _ in range(closes):
            level -= 1
            self.out(level, "</g>")

    def group(self, g: Layer, level: int):
        ov = self.ov
        vals = {k: ov.float(g, k) for k in ("translateX", "translateY", "pivotX", "pivotY",
                                            "rotation", "scaleX", "scaleY")}
        idattr = [("id", g.name)] if g.name else []
        props_all = tuple(vals)
        if not self.animated(g, *props_all):
            t = _group_transform(vals["translateX"], vals["translateY"], vals["pivotX"], vals["pivotY"],
                                 vals["rotation"], vals["scaleX"], vals["scaleY"])
            self.out(level, f"<g{_attr_str(idattr + ([('transform', t)] if t else []))}>")
            self.children(g, level + 1)
            self.out(level, "</g>")
            return
        # Animated: one nested <g> per transform step so each can carry an animateTransform.
        steps = [
            ("translate", lambda o: f"{_f(o.float(g, 'translateX') + o.float(g, 'pivotX'))} "
                                    f"{_f(o.float(g, 'translateY') + o.float(g, 'pivotY'))}",
             ("translateX", "translateY", "pivotX", "pivotY")),
            ("rotate", lambda o: _f(o.float(g, "rotation")), ("rotation",)),
            ("scale", lambda o: f"{_f(o.float(g, 'scaleX'))} {_f(o.float(g, 'scaleY'))}", ("scaleX", "scaleY")),
            ("translate", lambda o: f"{_f(-o.float(g, 'pivotX'))} {_f(-o.float(g, 'pivotY'))}", ("pivotX", "pivotY")),
        ]
        for i, (ttype, fn, props) in enumerate(steps):
            attrs = (idattr if i == 0 else []) + [("transform", f"{ttype}({fn(ov)})")]
            self.out(level + i, f"<g{_attr_str(attrs)}>")
            self.anim(level + i + 1, g, "transform", fn, props, kind="animateTransform", ttype=ttype)
        self.children(g, level + 4)
        for i in range(3, -1, -1):
            self.out(level + i, "</g>")

    def path(self, p: Layer, level: int):
        ov = self.ov
        attrs = [("id", p.name)] if p.name else []
        d = ov.value(p, "pathData") or ""
        ts, te, to = ov.float(p, "trimPathStart"), ov.float(p, "trimPathEnd"), ov.float(p, "trimPathOffset")
        trim_anim = self.animated(p, "trimPathStart", "trimPathEnd", "trimPathOffset")
        use_dash = trim_anim or ((ts != 0 or te != 1) and self.animated(p, "pathData"))
        if (ts != 0 or te != 1) and not use_dash:
            try:
                d = pathdata.format_subpaths(pathdata.trim_subpaths(pathdata.subpaths_cached(d), ts, te, to), 4)
            except pathdata.PathError:
                pass
        if not d and not self.animated(p, "pathData", "trimPathStart", "trimPathEnd", "trimPathOffset"):
            return  # nothing visible (e.g. fully trimmed)
        attrs.append(("d", d))
        fill = _svg_color(ov.value(p, "fillColor"))
        if fill:
            attrs.append(("fill", fill[0]))
            fa = fill[1] * ov.float(p, "fillAlpha")
            if fa != 1:
                attrs.append(("fill-opacity", _f(fa)))
        else:
            attrs.append(("fill", "none"))
        if p.get("fillType") == "evenOdd":
            attrs.append(("fill-rule", "evenodd"))
        stroke = _svg_color(ov.value(p, "strokeColor"))
        sw = ov.float(p, "strokeWidth")
        if stroke and (sw > 0 or self.animated(p, "strokeWidth")):
            attrs += [("stroke", stroke[0]), ("stroke-width", _f(sw))]
            sa = stroke[1] * ov.float(p, "strokeAlpha")
            if sa != 1:
                attrs.append(("stroke-opacity", _f(sa)))
            if p.get("strokeLineCap") != "butt":
                attrs.append(("stroke-linecap", p.get("strokeLineCap")))
            if p.get("strokeLineJoin") != "miter":
                attrs.append(("stroke-linejoin", p.get("strokeLineJoin")))
            if p.get_float("strokeMiterLimit") != 4:
                attrs.append(("stroke-miterlimit", _f(p.get_float("strokeMiterLimit"))))
        if use_dash:
            da, do = _dash(ts, te, to)
            attrs += [("pathLength", "1"), ("stroke-dasharray", da), ("stroke-dashoffset", do)]
        anims: list[str] = []
        a = lambda *args, **kw: self.anim(level + 1, p, *args, sink=anims, **kw)  # noqa: E731
        a("d", lambda o: o.value(p, "pathData") or "", ("pathData",))
        a("fill", lambda o: (_svg_color(o.value(p, "fillColor")) or ("none",))[0], ("fillColor",))
        a("fill-opacity", lambda o: _f((_svg_color(o.value(p, "fillColor")) or ("", 0))[1] * o.float(p, "fillAlpha")),
          ("fillColor", "fillAlpha"))
        a("stroke", lambda o: (_svg_color(o.value(p, "strokeColor")) or ("none",))[0], ("strokeColor",))
        a("stroke-opacity",
          lambda o: _f((_svg_color(o.value(p, "strokeColor")) or ("", 0))[1] * o.float(p, "strokeAlpha")),
          ("strokeColor", "strokeAlpha"))
        a("stroke-width", lambda o: _f(o.float(p, "strokeWidth")), ("strokeWidth",))
        if use_dash:
            tp = ("trimPathStart", "trimPathEnd", "trimPathOffset")
            a("stroke-dasharray", lambda o: _dash(*(o.float(p, k) for k in tp))[0], tp, discrete=True)
            a("stroke-dashoffset", lambda o: _dash(*(o.float(p, k) for k in tp))[1], tp, discrete=True)
        if anims:
            self.out(level, f"<path{_attr_str(attrs)}>")
            self.lines += anims
            self.out(level, "</path>")
        else:
            self.out(level, f"<path{_attr_str(attrs)}/>")


class _Sampler:
    """Produces SMIL elements by sampling the evaluated animation.

    For each attribute the relevant blocks are found; finite parts are sampled once
    (fill=freeze) and, if infinite blocks exist, the steady state is sampled for one
    common period and repeated indefinitely.
    """

    STEP = 1000.0 / 60.0
    MAX_PERIOD = 30000

    def __init__(self, doc: Document):
        self.doc = doc
        self.cache: dict[float, Overrides] = {}
        self.warnings: list[str] = []

    def at(self, t: float) -> Overrides:
        t = round(t, 3)
        ov = self.cache.get(t)
        if ov is None:
            ov = self.cache[t] = evaluate(self.doc, t)
        return ov

    def blocks(self, layer: Layer, props):
        return [b for b in self.doc.blocks if b.target == layer.name and b.prop in props]

    def animated(self, layer: Layer, props) -> bool:
        return bool(layer.name) and bool(self.blocks(layer, props))

    def elements(self, layer, props, attr, fn, kind, ttype, discrete) -> list[str]:
        bl = self.blocks(layer, props)
        finite_end = max([b.end for b in bl if not b.infinite] + [0])
        inf = [b for b in bl if b.infinite]
        out = []
        common = f'attributeName="{attr}"' + (f' type="{ttype}"' if ttype else "")
        mode = ' calcMode="discrete"' if discrete else ""
        tag = kind
        steady = max([finite_end] + [b.start for b in inf]) if inf else finite_end
        if steady > 0:
            vals, keys = self.sample(fn, 0, steady)
            out.append(f'<{tag} {common} begin="0ms" dur="{_f(steady)}ms" fill="freeze"{mode} '
                       f'values="{escape(";".join(vals))}" keyTimes="{";".join(keys)}"/>')
        if inf:
            period = 1
            for b in inf:
                c = max(1, int(b.cycle))
                period = period * c // math.gcd(period, c)
            if period > self.MAX_PERIOD:
                period = max(int(b.cycle) for b in inf)
                self.warnings.append(f"{layer.name}: repeating animations have unrelated periods; "
                                     f"the SVG loop is approximate")
            vals, keys = self.sample(fn, steady, steady + period)
            out.append(f'<{tag} {common} begin="{_f(steady)}ms" dur="{period}ms" repeatCount="indefinite"{mode} '
                       f'values="{escape(";".join(vals))}" keyTimes="{";".join(keys)}"/>')
        return out

    def sample(self, fn, t0: float, t1: float):
        n = max(1, math.ceil((t1 - t0) / self.STEP))
        raw = [(i / n, fn(self.at(t0 + (t1 - t0) * i / n))) for i in range(n + 1)]
        # Drop samples inside runs of identical values.
        kept = [raw[0]]
        for i in range(1, len(raw) - 1):
            if not (raw[i][1] == raw[i - 1][1] == raw[i + 1][1]):
                kept.append(raw[i])
        kept.append(raw[-1])
        return [v for _, v in kept], [_f(k) for k, _ in kept]


def export_svg(doc: Document, time_ms: float | None = None) -> str:
    """Static SVG of the layer values (or of the frame at time_ms)."""
    ov = evaluate(doc, time_ms) if time_ms is not None else Overrides()
    return _SvgWriter(doc, ov).write()


def export_animated_svg(doc: Document) -> tuple[str, list[str]]:
    """SVG with SMIL animation sampled from the timeline. Returns (svg, warnings)."""
    sampler = _Sampler(doc)
    svg = _SvgWriter(doc, Overrides(), sampler).write()
    warnings = list(dict.fromkeys(sampler.warnings))
    if any(b.prop in ("trimPathStart", "trimPathEnd", "trimPathOffset") for b in doc.blocks):
        warnings.append("animated trim paths are exported as stroke dashes: fills are not trimmed")
    return svg, warnings
