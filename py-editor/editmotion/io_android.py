"""Import / export of Android VectorDrawable and AnimatedVectorDrawable XML."""
from __future__ import annotations

import glob
import math
import os
import re
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

from .model import PROP_SPECS, AnimBlock, Document, Keyframe, Layer, coerce, fmt_float, new_id, spec

ANDROID_NS = "http://schemas.android.com/apk/res/android"
AAPT_NS = "http://schemas.android.com/aapt"
A = "{%s}" % ANDROID_NS
AAPT = "{%s}" % AAPT_NS

ET.register_namespace("android", ANDROID_NS)
ET.register_namespace("aapt", AAPT_NS)

VALUE_TYPES = ("floatType", "intType", "colorType", "pathType")


class ImportError_(ValueError):
    pass


def _local(tag) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.split("}", 1)[1] if tag.startswith("{") else tag


def _is_comment(el) -> bool:
    return el.tag is ET.Comment


def _parse_xml(text: str) -> ET.Element:
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
    try:
        parser.feed(text)
        return parser.close()
    except ET.ParseError as e:
        raise ImportError_(f"XML error: {e}") from e


_HEADER_RE = re.compile(r"^\s*(?:<\?xml[^>]*\?>\s*)?((?:<!--.*?-->\s*)+)<", re.S)


def _header_comment(text: str) -> str | None:
    m = _HEADER_RE.match(text)
    return m.group(1).strip() if m else None


# --------------------------------------------------------------------------- import

def load(path: str) -> Document:
    with open(path, encoding="utf-8") as f:
        text = f.read()
    doc = loads(text, os.path.dirname(os.path.abspath(path)))
    doc.source_path = path
    return doc


def loads(text: str, base_dir: str | None = None) -> Document:
    root = _parse_xml(text)
    tag = _local(root.tag)
    warnings: list[str] = []
    if tag == "vector":
        doc = Document(_parse_vector(root, warnings))
        doc.source_format = "vector"
    elif tag == "animated-vector":
        doc = _parse_avd(root, base_dir, warnings)
        doc.source_format = "animated-vector"
    else:
        raise ImportError_(f"not a vector drawable: root element is <{tag}>")
    doc.header_comment = _header_comment(text)
    doc.warnings = warnings
    return doc


def _attrs(el, kind: str) -> dict:
    props = {}
    for k, v in el.attrib.items():
        if k.startswith(A):
            name = k[len(A):]
            props[name] = coerce(kind, name, v)
    return props


def _raw_xml(el) -> str:
    el.tail = None
    s = ET.tostring(el, encoding="unicode")
    return re.sub(r'\s+xmlns:(android|aapt)="[^"]*"', "", s)


def _parse_vector(el, warnings) -> Layer:
    root = Layer("vector", _attrs(el, "vector"))
    _parse_children(el, root, warnings)
    return root


def _parse_children(el, parent: Layer, warnings):
    pending = None
    for ch in el:
        if _is_comment(ch):
            pending = ch.text
            continue
        tag = _local(ch.tag)
        if tag in ("group", "path", "clip-path"):
            layer = Layer(tag, _attrs(ch, tag))
            layer.comment = pending
            parent.children.append(layer)
            if tag == "group":
                _parse_children(ch, layer, warnings)
            else:
                for sub in ch:
                    if _is_comment(sub):
                        continue
                    layer.extra_xml.append(_raw_xml(sub))
                    if _local(sub.tag) == "attr":
                        warnings.append(f"'{layer.display_name()}': {sub.get('name')} gradient is kept in the "
                                        f"file but not drawn in the preview")
        else:
            warnings.append(f"unsupported element <{tag}> inside <{_local(el.tag)}> was dropped")
        pending = None


def _resolve(ref: str, base_dir: str | None, kinds: tuple[str, ...]) -> str | None:
    if not ref or not ref.startswith("@") or not base_dir:
        return None
    name = ref.split("/")[-1]
    cands = [os.path.join(base_dir, name + ".xml")]
    res = os.path.dirname(base_dir)
    for k in kinds:
        cands += sorted(glob.glob(os.path.join(res, k + "*", name + ".xml")))
    for c in cands:
        if os.path.isfile(c):
            return c
    return None


def _aapt_child(el, attr_name: str):
    for ch in el:
        if _local(ch.tag) == "attr" and ch.get("name") == attr_name:
            for sub in ch:
                if not _is_comment(sub):
                    return sub
    return None


def _parse_avd(root, base_dir, warnings) -> Document:
    vec_el = _aapt_child(root, "android:drawable")
    if vec_el is None:
        ref = root.get(A + "drawable")
        path = _resolve(ref, base_dir, ("drawable",))
        if not path:
            raise ImportError_(f"can't find the drawable {ref!r} referenced by the animated-vector")
        with open(path, encoding="utf-8") as f:
            vec_el = _parse_xml(f.read())
    if _local(vec_el.tag) != "vector":
        raise ImportError_(f"animated-vector drawable must be a <vector>, got <{_local(vec_el.tag)}>")
    doc = Document(_parse_vector(vec_el, warnings))
    groups = iter(new_id, None)  # globally unique objectAnimator ids
    pending = None
    for ch in root:
        if _is_comment(ch):
            pending = ch.text
            continue
        if _local(ch.tag) != "target":
            continue
        target = ch.get(A + "name", "")
        anim = _aapt_child(ch, "android:animation")
        if anim is None:
            ref = ch.get(A + "animation")
            path = _resolve(ref, base_dir, ("animator", "anim"))
            if not path:
                warnings.append(f"target '{target}': animation {ref!r} not found, skipped")
                continue
            with open(path, encoding="utf-8") as f:
                anim = _parse_xml(f.read())
        before = len(doc.blocks)
        _parse_anim(anim, 0, target, doc.blocks, warnings, groups)
        if pending and len(doc.blocks) > before:
            doc.blocks[before].comment = pending
        pending = None
        if doc.find_by_name(target) is None:
            warnings.append(f"target '{target}' doesn't match any layer name")
    return doc


def _int(v, default=0) -> int:
    if v is None:
        return default
    try:
        return int(float(v))
    except ValueError:
        return default


def _repeat_count(v) -> int:
    if v is None:
        return 0
    if v.strip() == "infinite":
        return -1
    return _int(v, 0)


def _repeat_mode(v) -> str:
    if v in ("reverse", "2"):
        return "reverse"
    return "restart"


def _value_type(raw_type, prop: str, *values) -> str:
    if raw_type in VALUE_TYPES:
        return raw_type
    if prop == "pathData":
        return "pathType"
    for v in values:
        if isinstance(v, str) and v.strip().startswith("#"):
            return "colorType"
    if prop in ("fillColor", "strokeColor"):
        return "colorType"
    return "floatType"


def _conv(vt: str, v):
    if v is None:
        return None
    if vt in ("floatType", "intType"):
        try:
            return float(v)
        except ValueError:
            return v
    return v


def _parse_keyframes(pvh_el, prop, vt_raw, warnings):
    raw = []
    for k in pvh_el:
        if _local(k.tag) != "keyframe":
            continue
        fr = k.get(A + "fraction")
        raw.append((None if fr is None else float(fr), k.get(A + "value"), k.get(A + "interpolator"),
                    k.get(A + "valueType")))
    vt = _value_type(vt_raw or next((r[3] for r in raw if r[3]), None), prop, *[r[1] for r in raw])
    return vt, [Keyframe(fr, _conv(vt, v), interp) for fr, v, interp, _ in raw]


def _parse_anim(el, base: float, target: str, out: list, warnings, groups) -> float:
    """Append blocks for one animator element. Returns its end time (ms, may be inf)."""
    tag = _local(el.tag)
    if tag == "set":
        ordering = el.get(A + "ordering", "together")
        t = end = base
        for ch in el:
            if _is_comment(ch) or not isinstance(ch.tag, str):
                continue
            if ordering == "sequentially":
                t = _parse_anim(ch, t, target, out, warnings, groups)
                end = t
                if math.isinf(t):
                    break
            else:
                end = max(end, _parse_anim(ch, base, target, out, warnings, groups))
        return end
    if tag not in ("objectAnimator", "animator"):
        warnings.append(f"target '{target}': unsupported <{tag}> skipped")
        return base
    duration = _int(el.get(A + "duration"), 300)
    start = base + _int(el.get(A + "startOffset"), 0)
    rc = _repeat_count(el.get(A + "repeatCount"))
    rm = _repeat_mode(el.get(A + "repeatMode"))
    interp = el.get(A + "interpolator")
    gid = next(groups)
    common = dict(target=target, start=int(start), duration=duration, interpolator=interp,
                  repeat_count=rc, repeat_mode=rm, group=gid)
    prop = el.get(A + "propertyName")
    if prop:
        vf, vto = el.get(A + "valueFrom"), el.get(A + "valueTo")
        vt = _value_type(el.get(A + "valueType"), prop, vf, vto)
        out.append(AnimBlock(prop=prop, value_type=vt, value_from=_conv(vt, vf), value_to=_conv(vt, vto), **common))
    for ch in el:
        if _local(ch.tag) != "propertyValuesHolder":
            continue
        p = ch.get(A + "propertyName")
        if not p:
            continue
        if any(_local(k.tag) == "keyframe" for k in ch):
            vt, kfs = _parse_keyframes(ch, p, ch.get(A + "valueType"), warnings)
            out.append(AnimBlock(prop=p, value_type=vt, keyframes=kfs, **common))
        else:
            vf, vto = ch.get(A + "valueFrom"), ch.get(A + "valueTo")
            vt = _value_type(ch.get(A + "valueType"), p, vf, vto)
            out.append(AnimBlock(prop=p, value_type=vt, value_from=_conv(vt, vf), value_to=_conv(vt, vto),
                                 **common))
    if el.get(A + "propertyXName") or el.get(A + "pathData"):
        warnings.append(f"target '{target}': motion-path animators (propertyXName/pathData) are not supported")
    return math.inf if rc < 0 else start + duration * (rc + 1)


# --------------------------------------------------------------------------- export

class _Writer:
    def __init__(self):
        self.lines: list[str] = []

    def comment(self, level: int, text: str | None):
        if text is not None:
            self.lines.append("    " * level + f"<!--{text}-->")

    def raw(self, level: int, text: str):
        for ln in text.strip().splitlines():
            self.lines.append("    " * level + ln)

    def open(self, level: int, tag: str, attrs: list[tuple[str, str]], empty: bool):
        ind = "    " * level
        end = " />" if empty else ">"
        if len(attrs) <= 1:
            a = "".join(f' {k}="{_esc(v)}"' for k, v in attrs)
            self.lines.append(f"{ind}<{tag}{a}{end}")
            return
        first = ""
        if attrs[0][0].startswith("xmlns:"):
            first = f' {attrs[0][0]}="{_esc(attrs[0][1])}"'
            attrs = attrs[1:]
        self.lines.append(f"{ind}<{tag}{first}")
        for i, (k, v) in enumerate(attrs):
            self.lines.append(f'{ind}    {k}="{_esc(v)}"' + (end if i == len(attrs) - 1 else ""))

    def close(self, level: int, tag: str):
        self.lines.append("    " * level + f"</{tag}>")

    def text(self) -> str:
        return "\n".join(self.lines) + "\n"


def _esc(v: str) -> str:
    return escape(str(v), {'"': "&quot;"})


def _fmt_prop(kind: str, prop: str, v) -> str:
    if isinstance(v, float):
        s = fmt_float(v)
        if kind == "vector" and prop in ("width", "height"):
            s += "dp"
        return s
    return str(v)


def layer_attrs(layer: Layer) -> list[tuple[str, str]]:
    # Imported attribute order is kept (dicts preserve insertion order); name goes first.
    keys = (["name"] if "name" in layer.props else []) + [k for k in layer.props if k != "name"]
    return [(f"android:{k}", _fmt_prop(layer.kind, k, layer.props[k]))
            for k in keys if layer.props[k] is not None and layer.props[k] != ""]


def _write_layer(w: _Writer, layer: Layer, level: int):
    w.comment(level, layer.comment)
    if layer.kind == "group":
        attrs = layer_attrs(layer)
        if not layer.children:
            w.open(level, "group", attrs, True)
            return
        w.open(level, "group", attrs, False)
        for c in layer.children:
            _write_layer(w, c, level + 1)
        w.close(level, "group")
    else:
        attrs = layer_attrs(layer)
        if layer.extra_xml:
            w.open(level, layer.kind, attrs, False)
            for x in layer.extra_xml:
                w.raw(level + 1, x)
            w.close(level, layer.kind)
        else:
            w.open(level, layer.kind, attrs, True)


def _write_vector(w: _Writer, root: Layer, level: int, with_ns: bool):
    attrs = layer_attrs(root)
    if with_ns:
        attrs.insert(0, ("xmlns:android", ANDROID_NS))
    w.open(level, "vector", attrs, not root.children)
    if root.children:
        for c in root.children:
            _write_layer(w, c, level + 1)
        w.close(level, "vector")


def export_vector(doc: Document) -> str:
    w = _Writer()
    if doc.header_comment:
        w.raw(0, doc.header_comment)
    _write_vector(w, doc.root, 0, True)
    return w.text()


def _fmt_val(vt: str, v) -> str:
    if isinstance(v, float):
        return fmt_float(v)
    return str(v)


def _animators_for(blocks: list[AnimBlock]) -> list[list[AnimBlock]]:
    """Group blocks that share a group id and identical timing into one objectAnimator."""
    out: list[list[AnimBlock]] = []
    index: dict = {}
    for b in blocks:
        if b.group is None:
            out.append([b])
            continue
        k = b.timing_key()
        if k in index:
            index[k].append(b)
        else:
            index[k] = [b]
            out.append(index[k])
    return out


def _timing_attrs(b: AnimBlock, start: int) -> list[tuple[str, str]]:
    a = [("android:duration", str(int(b.duration)))]
    if start > 0:
        a.append(("android:startOffset", str(int(start))))
    return a


def _tail_attrs(b: AnimBlock) -> list[tuple[str, str]]:
    a = []
    if b.interpolator:
        a.append(("android:interpolator", b.interpolator))
    if b.repeat_count != 0:
        a.append(("android:repeatCount", "infinite" if b.repeat_count < 0 else str(b.repeat_count)))
    if b.repeat_mode == "reverse":
        a.append(("android:repeatMode", "reverse"))
    return a


def _write_animator(w: _Writer, blocks: list[AnimBlock], level: int):
    b0 = blocks[0]
    start = max(0, int(b0.start))
    if len(blocks) == 1 and not b0.keyframes:
        attrs = [("android:propertyName", b0.prop)] + _timing_attrs(b0, start)
        if b0.value_from is not None:
            attrs.append(("android:valueFrom", _fmt_val(b0.value_type, b0.value_from)))
        if b0.value_to is not None:
            attrs.append(("android:valueTo", _fmt_val(b0.value_type, b0.value_to)))
        attrs.append(("android:valueType", b0.value_type))
        attrs += _tail_attrs(b0)
        w.open(level, "objectAnimator", attrs, True)
        return
    w.open(level, "objectAnimator", _timing_attrs(b0, start) + _tail_attrs(b0), False)
    for b in blocks:
        pattrs = [("android:propertyName", b.prop), ("android:valueType", b.value_type)]
        if b.keyframes:
            w.open(level + 1, "propertyValuesHolder", pattrs, False)
            for k in b.keyframes:
                ka = []
                if k.fraction is not None:
                    ka.append(("android:fraction", fmt_float(k.fraction)))
                if k.interpolator:
                    ka.append(("android:interpolator", k.interpolator))
                if k.value is not None:
                    ka.append(("android:value", _fmt_val(b.value_type, k.value)))
                w.open(level + 2, "keyframe", ka, True)
            w.close(level + 1, "propertyValuesHolder")
        else:
            if b.value_from is not None:
                pattrs.append(("android:valueFrom", _fmt_val(b.value_type, b.value_from)))
            if b.value_to is not None:
                pattrs.append(("android:valueTo", _fmt_val(b.value_type, b.value_to)))
            w.open(level + 1, "propertyValuesHolder", pattrs, True)
    w.close(level, "objectAnimator")


def export_avd(doc: Document) -> str:
    w = _Writer()
    if doc.header_comment:
        w.raw(0, doc.header_comment)
    w.open(0, "animated-vector", [("xmlns:android", ANDROID_NS), ("xmlns:aapt", AAPT_NS)], False)
    w.open(1, "aapt:attr", [("name", "android:drawable")], False)
    _write_vector(w, doc.root, 2, False)
    w.close(1, "aapt:attr")

    order = [l.name for l in doc.root.walk() if l.name]
    targets: list[str] = []
    for n in order:
        if n not in targets and any(b.target == n for b in doc.blocks):
            targets.append(n)
    for b in doc.blocks:
        if b.target not in targets:
            targets.append(b.target)

    for t in targets:
        blocks = [b for b in doc.blocks if b.target == t]
        anims = _animators_for(blocks)
        w.lines.append("")
        w.comment(1, next((b.comment for b in blocks if b.comment), None))
        w.open(1, "target", [("android:name", t)], False)
        w.open(2, "aapt:attr", [("name", "android:animation")], False)
        if len(anims) == 1:
            _write_animator(w, anims[0], 3)
        else:
            w.open(3, "set", [], False)
            for a in anims:
                _write_animator(w, a, 4)
            w.close(3, "set")
        w.close(2, "aapt:attr")
        w.close(1, "target")
    w.lines.append("")
    w.close(0, "animated-vector")
    return w.text()


def export(doc: Document) -> str:
    """AVD when the document has animation, otherwise a plain VectorDrawable."""
    return export_avd(doc) if doc.blocks else export_vector(doc)


def new_group_id() -> int:
    return new_id()
