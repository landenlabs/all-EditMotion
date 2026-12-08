"""Android time interpolators (the ones available as @android:interpolator/... resources)."""
from __future__ import annotations

import math
from functools import lru_cache
from typing import Callable

# Shown in the UI. None/empty means "not set" which Android treats as accelerate_decelerate.
CHOICES = [
    "@android:interpolator/linear",
    "@android:interpolator/accelerate_decelerate",
    "@android:interpolator/fast_out_slow_in",
    "@android:interpolator/fast_out_linear_in",
    "@android:interpolator/linear_out_slow_in",
    "@android:interpolator/accelerate_quad",
    "@android:interpolator/decelerate_quad",
    "@android:interpolator/accelerate_cubic",
    "@android:interpolator/decelerate_cubic",
    "@android:interpolator/accelerate_quint",
    "@android:interpolator/decelerate_quint",
    "@android:interpolator/anticipate",
    "@android:interpolator/overshoot",
    "@android:interpolator/anticipate_overshoot",
    "@android:interpolator/bounce",
    "@android:interpolator/cycle",
]
DEFAULT = "@android:interpolator/accelerate_decelerate"


def _cubic_bezier(x1: float, y1: float, x2: float, y2: float) -> Callable[[float], float]:
    def bez(t, a, b):
        mt = 1 - t
        return 3 * a * t * mt * mt + 3 * b * t * t * mt + t * t * t

    def f(x: float) -> float:
        if x <= 0:
            return 0.0
        if x >= 1:
            return 1.0
        lo, hi = 0.0, 1.0
        for _ in range(40):
            mid = (lo + hi) / 2
            if bez(mid, x1, x2) < x:
                lo = mid
            else:
                hi = mid
        return bez((lo + hi) / 2, y1, y2)

    return f


def _bounce(t: float) -> float:
    def b(x):
        return x * x * 8.0

    t *= 1.1226
    if t < 0.3535:
        return b(t)
    if t < 0.7408:
        return b(t - 0.54719) + 0.7
    if t < 0.9644:
        return b(t - 0.8526) + 0.9
    return b(t - 1.0435) + 0.95


def _anticipate_overshoot(t: float, tension: float = 3.0) -> float:
    def a(x, s):
        return x * x * ((s + 1) * x - s)

    def o(x, s):
        return x * x * ((s + 1) * x + s)

    if t < 0.5:
        return 0.5 * a(t * 2.0, tension)
    return 0.5 * (o(t * 2.0 - 2.0, tension) + 2.0)


_FUNCS: dict[str, Callable[[float], float]] = {
    "linear": lambda t: t,
    "accelerate_decelerate": lambda t: math.cos((t + 1) * math.pi) / 2.0 + 0.5,
    "accelerate": lambda t: t * t,
    "accelerate_quad": lambda t: t * t,
    "accelerate_cubic": lambda t: t ** 3,
    "accelerate_quint": lambda t: t ** 5,
    "decelerate": lambda t: 1.0 - (1.0 - t) ** 2,
    "decelerate_quad": lambda t: 1.0 - (1.0 - t) ** 2,
    "decelerate_cubic": lambda t: 1.0 - (1.0 - t) ** 3,
    "decelerate_quint": lambda t: 1.0 - (1.0 - t) ** 5,
    "fast_out_slow_in": _cubic_bezier(0.4, 0.0, 0.2, 1.0),
    "fast_out_linear_in": _cubic_bezier(0.4, 0.0, 1.0, 1.0),
    "linear_out_slow_in": _cubic_bezier(0.0, 0.0, 0.2, 1.0),
    "anticipate": lambda t: t * t * (3.0 * t - 2.0),
    "overshoot": lambda t: (t - 1) * (t - 1) * (3.0 * (t - 1) + 2.0) + 1.0,
    "anticipate_overshoot": _anticipate_overshoot,
    "bounce": _bounce,
    "cycle": lambda t: math.sin(2 * math.pi * t),
}


def key(name: str | None) -> str:
    """'@android:interpolator/fast_out_slow_in' -> 'fast_out_slow_in'."""
    if not name:
        return "accelerate_decelerate"
    k = name.strip().split("/")[-1].lower()
    if k.endswith("_interpolator"):
        k = k[: -len("_interpolator")]
    return k


def is_known(name: str | None) -> bool:
    return key(name) in _FUNCS


@lru_cache(maxsize=256)
def get(name: str | None) -> Callable[[float], float]:
    """Interpolator function for a resource name; unknown names fall back to linear."""
    return _FUNCS.get(key(name), _FUNCS["linear"])


def short_name(name: str | None) -> str:
    return key(name) if name else "(default)"
