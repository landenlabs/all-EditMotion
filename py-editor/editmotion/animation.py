"""Evaluates animation blocks at a point in time, following android.animation semantics.

* ``startOffset`` delays only the first iteration.
* ``repeatCount`` adds iterations (-1 = infinite); ``repeatMode=reverse`` plays every
  odd iteration backwards.
* The animator interpolator is applied to the overall fraction first, then each
  keyframe interval uses the interpolator of the keyframe that *ends* the interval.
* Before a property's first block starts the static (layer) value is shown; after a
  block ends its final value is held until a later block starts.
"""
from __future__ import annotations

import math

from . import colors, interpolators, pathdata
from .model import AnimBlock, Document, Keyframe, Layer


class Overrides(dict):
    """{layer_id: {prop: value}} with a helper that falls back to the layer's own value."""

    def value(self, layer: Layer, prop: str):
        d = self.get(layer.id)
        if d is not None and prop in d:
            return d[prop]
        return layer.get(prop)

    def float(self, layer: Layer, prop: str) -> float:
        v = self.value(layer, prop)
        try:
            return float(v)
        except (TypeError, ValueError):
            return layer.get_float(prop)


def to_value(value_type: str, raw):
    if raw is None:
        return None
    if value_type in ("floatType", "intType"):
        try:
            return float(raw)
        except (TypeError, ValueError):
            return None
    return str(raw)


def lerp_value(value_type: str, a, b, f: float):
    if value_type in ("floatType", "intType"):
        a = 0.0 if a is None else float(a)
        b = 0.0 if b is None else float(b)
        v = a + (b - a) * f
        return float(round(v)) if value_type == "intType" else v
    if value_type == "colorType":
        return colors.lerp(a, b, f)
    if value_type == "pathType":
        if f <= 0:
            return a
        if f >= 1:
            return b
        try:
            na, nb = pathdata.parse_cached(a or ""), pathdata.parse_cached(b or "")
        except pathdata.PathError:
            return a
        if not pathdata.can_morph(na, nb):
            return a  # Android would refuse to inflate this; the UI flags it
        return pathdata.format_nodes(pathdata.lerp_nodes(na, nb, f), 4)
    return a if f < 1 else b


def normalized_keyframes(kfs: list[Keyframe], base) -> list[Keyframe]:
    """Fill missing fractions and add 0/1 keyframes the way AnimatorInflater does."""
    out = [Keyframe(k.fraction, k.value, k.interpolator) for k in kfs]
    n = len(out)
    if n == 0:
        return out
    if out[0].fraction is None:
        out[0].fraction = 0.0
    if n > 1 and out[-1].fraction is None:
        out[-1].fraction = 1.0
    i = 0
    while i < n:
        if out[i].fraction is None:
            j = i
            while out[j].fraction is None:
                j += 1
            lo, hi = out[i - 1].fraction, out[j].fraction
            for k in range(i, j):
                out[k].fraction = lo + (hi - lo) * (k - i + 1) / (j - i + 1)
            i = j
        i += 1
    if out[0].fraction > 0:
        out.insert(0, Keyframe(0.0, base, None))
    if out[-1].fraction < 1:
        out.append(Keyframe(1.0, base, None))
    for k in out:
        if k.value is None:
            k.value = base
    return out


def block_fraction(b: AnimBlock, local: float) -> float:
    """Linear fraction (0..1) within the current iteration, honoring repeat settings."""
    if b.duration <= 0:
        return 1.0
    it = math.floor(local / b.duration)
    frac = local / b.duration - it
    if not b.infinite and it > b.repeat_count:
        it, frac = b.repeat_count, 1.0
    if b.repeat_mode == "reverse" and it % 2 == 1:
        frac = 1.0 - frac
    return frac


def keyframe_value(value_type: str, kfs: list[Keyframe], fraction: float):
    if len(kfs) == 1:
        return kfs[0].value
    if fraction <= kfs[0].fraction:
        i = 1
    elif fraction >= kfs[-1].fraction:
        i = len(kfs) - 1
    else:
        i = next(j for j in range(1, len(kfs)) if fraction < kfs[j].fraction or j == len(kfs) - 1)
    prev, nxt = kfs[i - 1], kfs[i]
    span = nxt.fraction - prev.fraction
    f = (fraction - prev.fraction) / span if span else 1.0
    if nxt.interpolator:
        f = interpolators.get(nxt.interpolator)(f)
    return lerp_value(value_type, prev.value, nxt.value, f)


def block_value(b: AnimBlock, t: float, base):
    """Value of the block's property at absolute time t (t >= b.start)."""
    frac = block_fraction(b, t - b.start)
    frac = interpolators.get(b.interpolator)(frac)
    vt = b.value_type
    if b.keyframes:
        kfs = normalized_keyframes(
            [Keyframe(k.fraction, to_value(vt, k.value), k.interpolator) for k in b.keyframes], base)
        return keyframe_value(vt, kfs, frac)
    a = to_value(vt, b.value_from)
    if a is None:
        a = base
    z = to_value(vt, b.value_to)
    if z is None:
        z = base
    return lerp_value(vt, a, z, frac)


def evaluate(doc: Document, t: float) -> Overrides:
    """Animated property values for every animated layer at time t (ms)."""
    out = Overrides()
    by_key: dict[tuple[str, str], list[AnimBlock]] = {}
    for b in doc.blocks:
        by_key.setdefault((b.target, b.prop), []).append(b)
    if not by_key:
        return out
    by_name: dict[str, Layer] = {}
    for l in doc.root.walk():
        if l.name and l.name not in by_name:
            by_name[l.name] = l
    for (target, prop), blocks in by_key.items():
        layer = by_name.get(target)
        if layer is None:
            continue
        active = None
        for b in blocks:
            if b.start <= t and (active is None or b.start >= active.start):
                active = b
        if active is None:
            continue
        base = to_value(active.value_type, layer.get(prop))
        out.setdefault(layer.id, {})[prop] = block_value(active, t, base)
    return out


def block_problems(doc: Document, b: AnimBlock) -> list[str]:
    from .model import spec

    probs = []
    layer = doc.find_by_name(b.target)
    if layer is None:
        probs.append(f"target '{b.target}' does not exist")
        return probs
    sp = spec(layer.kind, b.prop)
    if sp is None or not sp.animatable:
        probs.append(f"'{b.prop}' is not animatable on a {layer.kind}")
    if b.duration < 0:
        probs.append("negative duration")
    if b.value_type == "pathType":
        vals = [k.value for k in b.keyframes] if b.keyframes else [b.value_from or layer.get(b.prop), b.value_to]
        vals = [v for v in vals if v]
        for v in vals[1:]:
            p = pathdata.morph_problem(vals[0], v)
            if p:
                probs.append("paths can't morph: " + p)
                break
    if b.interpolator and not interpolators.is_known(b.interpolator):
        probs.append(f"interpolator '{b.interpolator}' is not known to the preview (shown as linear)")
    return probs


def validate(doc: Document) -> list[str]:
    """Problems Android would hit (or that make the animation silently do nothing)."""
    issues = []
    seen = {}
    for l in doc.root.walk():
        if l.name:
            seen[l.name] = seen.get(l.name, 0) + 1
    for n, c in seen.items():
        if c > 1:
            issues.append(f"name '{n}' is used by {c} layers; animations target only one of them")
    for b in doc.blocks:
        for p in block_problems(doc, b):
            issues.append(f"{b.target}.{b.prop} @ {b.start}ms: {p}")
    for l in doc.root.walk():
        if l.kind == "path" and l.get("pathData"):
            if not pathdata.is_valid(l.get("pathData")):
                issues.append(f"path '{l.display_name()}' has invalid pathData")
    return issues
