"""Document model: a layer tree (vector / group / path / clip-path) plus animation blocks.

Layer properties are stored under their Android attribute names (``pathData``,
``fillColor``, ``translateX`` ...).  Only explicitly set values are stored, so
exported XML stays close to what was imported.
"""
from __future__ import annotations

import copy
import itertools
import math
from dataclasses import dataclass, field

_ids = itertools.count(1)


def new_id() -> int:
    return next(_ids)


@dataclass(frozen=True)
class PropSpec:
    name: str
    type: str            # float | color | path | enum | bool | str
    default: object = None
    animatable: bool = False
    choices: tuple = ()
    value_type: str = ""  # Android valueType used when animating


def _f(name, default, anim=True):
    return PropSpec(name, "float", default, anim, (), "floatType")


def _c(name):
    return PropSpec(name, "color", None, True, (), "colorType")


PROP_SPECS: dict[str, list[PropSpec]] = {
    "vector": [
        PropSpec("name", "str", ""),
        _f("width", 24.0, False),
        _f("height", 24.0, False),
        _f("viewportWidth", 24.0, False),
        _f("viewportHeight", 24.0, False),
        _f("alpha", 1.0),
        PropSpec("tint", "color", None),
        PropSpec("tintMode", "enum", "src_in", False, ("src_in", "src_over", "src_atop", "multiply", "screen", "add")),
        PropSpec("autoMirrored", "bool", "false", False, ("false", "true")),
    ],
    "group": [
        PropSpec("name", "str", ""),
        _f("rotation", 0.0),
        _f("pivotX", 0.0),
        _f("pivotY", 0.0),
        _f("scaleX", 1.0),
        _f("scaleY", 1.0),
        _f("translateX", 0.0),
        _f("translateY", 0.0),
    ],
    "path": [
        PropSpec("name", "str", ""),
        PropSpec("pathData", "path", "", True, (), "pathType"),
        _c("fillColor"),
        _f("fillAlpha", 1.0),
        _c("strokeColor"),
        _f("strokeWidth", 0.0),
        _f("strokeAlpha", 1.0),
        _f("trimPathStart", 0.0),
        _f("trimPathEnd", 1.0),
        _f("trimPathOffset", 0.0),
        PropSpec("strokeLineCap", "enum", "butt", False, ("butt", "round", "square")),
        PropSpec("strokeLineJoin", "enum", "miter", False, ("miter", "round", "bevel")),
        _f("strokeMiterLimit", 4.0, False),
        PropSpec("fillType", "enum", "nonZero", False, ("nonZero", "evenOdd")),
    ],
    "clip-path": [
        PropSpec("name", "str", ""),
        PropSpec("pathData", "path", "", True, (), "pathType"),
    ],
}

SPEC_BY_NAME: dict[str, dict[str, PropSpec]] = {k: {s.name: s for s in v} for k, v in PROP_SPECS.items()}

KIND_TITLES = {"vector": "Vector", "group": "Group", "path": "Path", "clip-path": "Clip path"}


def spec(kind: str, prop: str) -> PropSpec | None:
    return SPEC_BY_NAME.get(kind, {}).get(prop)


def coerce(kind: str, prop: str, raw: str):
    """Convert an XML attribute string to the stored python value."""
    sp = spec(kind, prop)
    if sp is None or sp.type != "float":
        return raw
    txt = raw.strip()
    for unit in ("dp", "dip", "px", "sp"):
        if txt.endswith(unit):
            txt = txt[: -len(unit)]
            break
    try:
        return float(txt)
    except ValueError:
        return raw  # e.g. @dimen/size - kept verbatim


def fmt_float(v: float) -> str:
    if isinstance(v, str):
        return v
    if v == int(v) and abs(v) < 1e15:
        return str(int(v))
    s = f"{v:.5f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


class Layer:
    def __init__(self, kind: str, props: dict | None = None, children: list["Layer"] | None = None):
        self.id = new_id()
        self.kind = kind
        self.props: dict = dict(props or {})
        self.children: list[Layer] = list(children or [])
        self.comment: str | None = None    # XML comment preceding this element
        self.extra_xml: list[str] = []      # unsupported child elements kept verbatim

    @property
    def name(self) -> str:
        return self.props.get("name", "") or ""

    @name.setter
    def name(self, v: str):
        if v:
            self.props["name"] = v
        else:
            self.props.pop("name", None)

    def get(self, prop: str):
        v = self.props.get(prop)
        if v is None:
            sp = spec(self.kind, prop)
            return sp.default if sp else None
        return v

    def get_float(self, prop: str) -> float:
        v = self.get(prop)
        try:
            return float(v)
        except (TypeError, ValueError):
            sp = spec(self.kind, prop)
            return float(sp.default) if sp and sp.default is not None else 0.0

    def walk(self):
        yield self
        for c in self.children:
            yield from c.walk()

    def display_name(self) -> str:
        return self.name or f"({KIND_TITLES.get(self.kind, self.kind).lower()})"

    def clone(self) -> "Layer":
        c = copy.deepcopy(self)
        for l in c.walk():
            l.id = new_id()
        return c

    def __repr__(self):
        return f"Layer({self.kind!r}, {self.name!r}, children={len(self.children)})"


@dataclass
class Keyframe:
    fraction: float
    value: object
    interpolator: str | None = None


@dataclass
class AnimBlock:
    target: str
    prop: str
    value_type: str = "floatType"     # floatType | intType | colorType | pathType
    start: int = 0                    # ms from the start of the whole animation
    duration: int = 300
    value_from: object = None
    value_to: object = None
    keyframes: list[Keyframe] | None = None
    interpolator: str | None = None   # None -> Android default (accelerate_decelerate)
    repeat_count: int = 0             # -1 = infinite
    repeat_mode: str = "restart"      # restart | reverse
    group: int | None = None          # blocks sharing a group are written as one objectAnimator
    comment: str | None = None
    id: int = field(default_factory=new_id)

    @property
    def infinite(self) -> bool:
        return self.repeat_count < 0

    @property
    def end(self) -> float:
        """End of the active period in ms (inf for infinite repeats)."""
        if self.infinite:
            return math.inf
        return self.start + self.duration * (self.repeat_count + 1)

    @property
    def cycle(self) -> int:
        """Length of one visual period when repeating (reverse needs two iterations)."""
        return self.duration * (2 if self.repeat_mode == "reverse" else 1)

    def timing_key(self):
        return (self.group, self.start, self.duration, self.interpolator, self.repeat_count, self.repeat_mode)


class Document:
    def __init__(self, root: Layer | None = None):
        self.root = root or Layer("vector", {"width": 24.0, "height": 24.0,
                                             "viewportWidth": 24.0, "viewportHeight": 24.0})
        self.blocks: list[AnimBlock] = []
        self.preview_duration: int | None = None   # None = automatic
        self.header_comment: str | None = None
        self.source_path: str | None = None
        self.source_format: str | None = None     # vector | animated-vector | svg
        self.warnings: list[str] = []

    # ----- tree helpers
    def layers(self):
        return list(self.root.walk())

    def find(self, layer_id: int | None) -> Layer | None:
        if layer_id is None:
            return None
        for l in self.root.walk():
            if l.id == layer_id:
                return l
        return None

    def find_by_name(self, name: str) -> Layer | None:
        if not name:
            return None
        for l in self.root.walk():
            if l.name == name:
                return l
        return None

    def parent_of(self, layer: Layer) -> Layer | None:
        for l in self.root.walk():
            if any(c is layer for c in l.children):
                return l
        return None

    def names(self) -> set[str]:
        return {l.name for l in self.root.walk() if l.name}

    def unique_name(self, base: str) -> str:
        names = self.names()
        base = base or "layer"
        if base not in names:
            return base
        for i in itertools.count(2):
            n = f"{base}_{i}"
            if n not in names:
                return n

    def ensure_name(self, layer: Layer) -> str:
        if not layer.name:
            layer.name = self.unique_name({"vector": "vector", "group": "group",
                                           "path": "path", "clip-path": "clip"}[layer.kind])
        return layer.name

    def rename(self, layer: Layer, new: str):
        old = layer.name
        layer.name = new
        if old and old != new and self.find_by_name(old) is None:
            for b in self.blocks:
                if b.target == old:
                    b.target = new

    def remove_layer(self, layer: Layer):
        parent = self.parent_of(layer)
        if parent is None:
            return
        gone = {l.name for l in layer.walk() if l.name}
        parent.children = [c for c in parent.children if c is not layer]
        still = self.names()
        self.blocks = [b for b in self.blocks if not (b.target in gone and b.target not in still)]

    # ----- animation helpers
    def find_block(self, block_id: int | None) -> AnimBlock | None:
        for b in self.blocks:
            if b.id == block_id:
                return b
        return None

    def blocks_for(self, target: str, prop: str | None = None):
        return [b for b in self.blocks if b.target == target and (prop is None or b.prop == prop)]

    def has_animation(self) -> bool:
        return bool(self.blocks)

    def auto_duration(self) -> int:
        end = 0.0
        for b in self.blocks:
            if b.infinite:
                end = max(end, b.start + b.cycle)
            else:
                end = max(end, b.end)
        return int(math.ceil(end)) if end > 0 else 1000

    def duration(self) -> int:
        return self.preview_duration or self.auto_duration()

    @property
    def viewport(self) -> tuple[float, float]:
        return self.root.get_float("viewportWidth") or 24.0, self.root.get_float("viewportHeight") or 24.0

    @property
    def size_dp(self) -> tuple[float, float]:
        return self.root.get_float("width") or 24.0, self.root.get_float("height") or 24.0

    def snapshot(self) -> "Document":
        return copy.deepcopy(self)
