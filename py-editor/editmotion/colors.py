"""Android color strings (#RGB, #ARGB, #RRGGBB, #AARRGGBB) and ArgbEvaluator."""
from __future__ import annotations

import re

_HEX = re.compile(r"^#([0-9a-fA-F]{3,8})$")

ARGB = tuple[int, int, int, int]


def parse(s: str | None) -> ARGB | None:
    """Return (a, r, g, b) or None for empty / unresolvable values like @color/x."""
    if not s:
        return None
    m = _HEX.match(s.strip())
    if not m:
        return None
    h = m.group(1)
    if len(h) == 3:
        return (255, int(h[0] * 2, 16), int(h[1] * 2, 16), int(h[2] * 2, 16))
    if len(h) == 4:
        return (int(h[0] * 2, 16), int(h[1] * 2, 16), int(h[2] * 2, 16), int(h[3] * 2, 16))
    if len(h) == 6:
        return (255, int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    if len(h) == 8:
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), int(h[6:8], 16))
    return None


def is_valid(s: str | None) -> bool:
    return parse(s) is not None


def fmt(c: ARGB, keep_alpha: bool = False) -> str:
    a, r, g, b = c
    if a == 255 and not keep_alpha:
        return f"#{r:02x}{g:02x}{b:02x}"
    return f"#{a:02x}{r:02x}{g:02x}{b:02x}"


def lerp(sa: str | None, sb: str | None, f: float) -> str:
    """Android ArgbEvaluator (API 24+): interpolates RGB in linear (gamma 2.2) space."""
    ca = parse(sa) or (0, 0, 0, 0)
    cb = parse(sb) or (0, 0, 0, 0)
    out = [ca[0] / 255 + f * (cb[0] / 255 - ca[0] / 255)]
    for i in (1, 2, 3):
        x = (ca[i] / 255) ** 2.2
        y = (cb[i] / 255) ** 2.2
        v = x + f * (y - x)
        out.append(max(0.0, v) ** (1 / 2.2))
    a, r, g, b = (max(0, min(255, round(v * 255))) for v in out)
    return fmt((a, r, g, b), keep_alpha=True)
