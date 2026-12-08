"""Path data (SVG ``d`` / Android ``pathData``) parsing, formatting and geometry.

Pure Python (no Qt) so it can be unit tested and reused by the importers.

Two representations are used:

* **nodes** - ``[(letter, [params...]), ...]`` exactly as written, one node per
  command letter (implicit repeats stay inside the same node).  This mirrors
  Android's ``PathParser.PathDataNode`` and is what Android interpolates when
  morphing, so ``can_morph`` / ``lerp_nodes`` work on nodes.
* **subpaths** - absolute cubic Bezier contours used for rendering, trimming,
  transforming and the morph auto-fix.
"""
from __future__ import annotations

import math
import re
from functools import lru_cache

CMD_LETTERS = frozenset("MmLlHhVvCcSsQqTtAaZz")
ARG_COUNT = {"m": 2, "l": 2, "h": 1, "v": 1, "c": 6, "s": 4, "q": 4, "t": 2, "a": 7, "z": 0}
_NUM_RE = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")

Point = tuple[float, float]
Seg = tuple[Point, Point, Point]  # cubic: control1, control2, end (start = previous end)


class PathError(ValueError):
    pass


class Subpath:
    __slots__ = ("start", "segs", "closed")

    def __init__(self, start: Point, segs: list[Seg] | None = None, closed: bool = False):
        self.start = start
        self.segs = segs if segs is not None else []
        self.closed = closed

    def end(self) -> Point:
        return self.segs[-1][2] if self.segs else self.start

    def copy(self) -> "Subpath":
        return Subpath(self.start, list(self.segs), self.closed)

    def __repr__(self):
        return f"Subpath(start={self.start}, segs={len(self.segs)}, closed={self.closed})"


# --------------------------------------------------------------------------- parse / format

def parse(d: str) -> list[tuple[str, list[float]]]:
    """Parse path data into nodes. Raises PathError on malformed input."""
    nodes: list[tuple[str, list[float]]] = []
    cur = None
    i, n = 0, len(d or "")
    while i < n:
        ch = d[i]
        if ch in CMD_LETTERS:
            cur = (ch, [])
            nodes.append(cur)
            i += 1
        elif ch in " \t\r\n,":
            i += 1
        else:
            if cur is None:
                raise PathError(f"path data must start with a command: {d[:20]!r}")
            params = cur[1]
            # Arc flags may be written without separators: "a1,1 0 011,1".
            if cur[0] in "Aa" and len(params) % 7 in (3, 4) and ch in "01":
                params.append(float(ch))
                i += 1
                continue
            m = _NUM_RE.match(d, i)
            if not m:
                raise PathError(f"bad path data near {d[i:i + 12]!r}")
            params.append(float(m.group()))
            i = m.end()
    for c, p in nodes:
        k = ARG_COUNT[c.lower()]
        if (k == 0 and p) or (k and (not p or len(p) % k)):
            raise PathError(f"command {c!r} has {len(p)} parameters")
    return nodes


@lru_cache(maxsize=4096)
def parse_cached(d: str) -> tuple:
    return tuple((c, tuple(p)) for c, p in parse(d))


def is_valid(d: str) -> bool:
    try:
        parse(d)
        return True
    except PathError:
        return False


def fmt_num(v: float, precision: int = 3) -> str:
    s = f"{v:.{precision}f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "", "-") else s


def format_nodes(nodes, precision: int = 3) -> str:
    """Format nodes Android-Studio style: ``M1,2L3,4a5,5 0,0 1,6 7z``."""
    out = []
    for c, p in nodes:
        nums = [fmt_num(v, precision) for v in p]
        pairs = [",".join(nums[i:i + 2]) for i in range(0, len(nums), 2)]
        out.append(c + " ".join(pairs))
    return "".join(out)


# --------------------------------------------------------------------------- morphing (Android rules)

def can_morph(a, b) -> bool:
    """Android's PathParser.canMorph: same command letters and parameter counts."""
    if len(a) != len(b):
        return False
    return all(ca == cb and len(pa) == len(pb) for (ca, pa), (cb, pb) in zip(a, b))


def morph_problem(da: str, db: str) -> str | None:
    """Human readable reason the two path strings can't be morphed by Android, or None."""
    try:
        a, b = parse_cached(da), parse_cached(db)
    except PathError as e:
        return str(e)
    if len(a) != len(b):
        return f"different number of commands ({len(a)} vs {len(b)})"
    for i, ((ca, pa), (cb, pb)) in enumerate(zip(a, b)):
        if ca != cb:
            return f"command #{i + 1} differs ('{ca}' vs '{cb}')"
        if len(pa) != len(pb):
            return f"command #{i + 1} '{ca}' has {len(pa)} vs {len(pb)} values"
    return None


def lerp_nodes(a, b, f: float):
    return [(ca, [x + (y - x) * f for x, y in zip(pa, pb)]) for (ca, pa), (_, pb) in zip(a, b)]


# --------------------------------------------------------------------------- absolute cubic geometry

def _line_seg(p0: Point, p1: Point) -> Seg:
    (x0, y0), (x1, y1) = p0, p1
    return ((x0 + (x1 - x0) / 3, y0 + (y1 - y0) / 3), (x0 + 2 * (x1 - x0) / 3, y0 + 2 * (y1 - y0) / 3), (x1, y1))


def _quad_seg(p0: Point, q: Point, p1: Point) -> Seg:
    return ((p0[0] + 2 / 3 * (q[0] - p0[0]), p0[1] + 2 / 3 * (q[1] - p0[1])),
            (p1[0] + 2 / 3 * (q[0] - p1[0]), p1[1] + 2 / 3 * (q[1] - p1[1])), p1)


def arc_to_cubics(x1, y1, rx, ry, phi_deg, large, sweep, x2, y2) -> list[Seg]:
    """SVG elliptical arc (endpoint parameterization) as cubic segments."""
    if abs(x1 - x2) < 1e-12 and abs(y1 - y2) < 1e-12:
        return []
    rx, ry = abs(rx), abs(ry)
    if rx < 1e-12 or ry < 1e-12:
        return [_line_seg((x1, y1), (x2, y2))]
    phi = math.radians(phi_deg % 360)
    cs, sn = math.cos(phi), math.sin(phi)
    dx2, dy2 = (x1 - x2) / 2, (y1 - y2) / 2
    x1p = cs * dx2 + sn * dy2
    y1p = -sn * dx2 + cs * dy2
    lam = (x1p * x1p) / (rx * rx) + (y1p * y1p) / (ry * ry)
    if lam > 1:
        s = math.sqrt(lam)
        rx, ry = rx * s, ry * s
    num = rx * rx * ry * ry - rx * rx * y1p * y1p - ry * ry * x1p * x1p
    den = rx * rx * y1p * y1p + ry * ry * x1p * x1p
    coef = math.sqrt(max(0.0, num / den)) if den else 0.0
    if bool(large) == bool(sweep):
        coef = -coef
    cxp = coef * rx * y1p / ry
    cyp = -coef * ry * x1p / rx
    cx = cs * cxp - sn * cyp + (x1 + x2) / 2
    cy = sn * cxp + cs * cyp + (y1 + y2) / 2

    def ang(ux, uy, vx, vy):
        return math.atan2(ux * vy - uy * vx, ux * vx + uy * vy)

    ux, uy = (x1p - cxp) / rx, (y1p - cyp) / ry
    vx, vy = (-x1p - cxp) / rx, (-y1p - cyp) / ry
    t1 = ang(1, 0, ux, uy)
    dt = ang(ux, uy, vx, vy)
    if not sweep and dt > 0:
        dt -= 2 * math.pi
    elif sweep and dt < 0:
        dt += 2 * math.pi
    nseg = max(1, math.ceil(abs(dt) / (math.pi / 2) - 1e-9))
    d = dt / nseg
    k = 4 / 3 * math.tan(d / 4)

    def mp(px, py):
        return (cx + rx * px * cs - ry * py * sn, cy + rx * px * sn + ry * py * cs)

    segs = []
    for i in range(nseg):
        a1 = t1 + i * d
        a2 = a1 + d
        c1a, s1a, c2a, s2a = math.cos(a1), math.sin(a1), math.cos(a2), math.sin(a2)
        segs.append((mp(c1a - k * s1a, s1a + k * c1a), mp(c2a + k * s2a, s2a - k * c2a), mp(c2a, s2a)))
    last = segs[-1]
    segs[-1] = (last[0], last[1], (x2, y2))
    return segs


def to_subpaths(nodes) -> list[Subpath]:
    """Convert nodes (absolute or relative, any command) into absolute cubic subpaths."""
    subs: list[Subpath] = []
    cx = cy = sx = sy = 0.0
    cur: Subpath | None = None
    last_c2: Point | None = None   # for S/s reflection
    last_q: Point | None = None    # for T/t reflection

    def seg(s: Seg):
        nonlocal cur, cx, cy
        if cur is None:
            cur = Subpath((cx, cy))
            subs.append(cur)
        cur.segs.append(s)
        cx, cy = s[2]

    for c, p in nodes:
        rel = c.islower()
        C = c.upper()
        if C == "Z":
            if cur is not None:
                cur.closed = True
            cx, cy = sx, sy
            cur = None
            last_c2 = last_q = None
            continue
        k = ARG_COUNT[C.lower()]
        for gi in range(0, len(p), k):
            g = p[gi:gi + k]
            ox, oy = (cx, cy) if rel else (0.0, 0.0)
            new_c2 = new_q = None
            if C == "M":
                if gi == 0:
                    cx, cy = g[0] + ox, g[1] + oy
                    sx, sy = cx, cy
                    cur = Subpath((cx, cy))
                    subs.append(cur)
                else:
                    seg(_line_seg((cx, cy), (g[0] + ox, g[1] + oy)))
            elif C == "L":
                seg(_line_seg((cx, cy), (g[0] + ox, g[1] + oy)))
            elif C == "H":
                seg(_line_seg((cx, cy), (g[0] + (cx if rel else 0.0), cy)))
            elif C == "V":
                seg(_line_seg((cx, cy), (cx, g[0] + (cy if rel else 0.0))))
            elif C == "C":
                c1 = (g[0] + ox, g[1] + oy)
                c2 = (g[2] + ox, g[3] + oy)
                seg((c1, c2, (g[4] + ox, g[5] + oy)))
                new_c2 = c2
            elif C == "S":
                c1 = (2 * cx - last_c2[0], 2 * cy - last_c2[1]) if last_c2 else (cx, cy)
                c2 = (g[0] + ox, g[1] + oy)
                seg((c1, c2, (g[2] + ox, g[3] + oy)))
                new_c2 = c2
            elif C == "Q":
                q = (g[0] + ox, g[1] + oy)
                seg(_quad_seg((cx, cy), q, (g[2] + ox, g[3] + oy)))
                new_q = q
            elif C == "T":
                q = (2 * cx - last_q[0], 2 * cy - last_q[1]) if last_q else (cx, cy)
                seg(_quad_seg((cx, cy), q, (g[0] + ox, g[1] + oy)))
                new_q = q
            elif C == "A":
                x2, y2 = g[5] + ox, g[6] + oy
                arcs = arc_to_cubics(cx, cy, g[0], g[1], g[2], g[3] != 0, g[4] != 0, x2, y2)
                for s in arcs:
                    seg(s)
                if not arcs:
                    cx, cy = x2, y2
            last_c2, last_q = new_c2, new_q
    return subs


@lru_cache(maxsize=2048)
def subpaths_cached(d: str) -> tuple:
    return tuple(to_subpaths(parse_cached(d)))


def subpaths_to_nodes(subs: list[Subpath]):
    nodes = []
    for sp in subs:
        nodes.append(("M", [sp.start[0], sp.start[1]]))
        if sp.segs:
            nodes.append(("C", [v for s in sp.segs for pt in s for v in pt]))
        if sp.closed:
            nodes.append(("Z", []))
    return nodes


def format_subpaths(subs: list[Subpath], precision: int = 3) -> str:
    return format_nodes(subpaths_to_nodes(subs), precision)


def transform_subpaths(subs: list[Subpath], m) -> list[Subpath]:
    """Apply an SVG style matrix (a, b, c, d, e, f) to absolute subpaths."""
    a, b, c, d, e, f = m

    def tp(pt):
        return (a * pt[0] + c * pt[1] + e, b * pt[0] + d * pt[1] + f)

    return [Subpath(tp(sp.start), [(tp(s[0]), tp(s[1]), tp(s[2])) for s in sp.segs], sp.closed) for sp in subs]


def transform_path_data(d: str, m, precision: int = 3) -> str:
    if tuple(m) == (1, 0, 0, 1, 0, 0):
        return d
    return format_subpaths(transform_subpaths(to_subpaths(parse(d)), m), precision)


def bounds(subs) -> tuple[float, float, float, float] | None:
    xs, ys = [], []
    for sp in subs:
        xs.append(sp.start[0]); ys.append(sp.start[1])
        for s in sp.segs:
            for pt in s:
                xs.append(pt[0]); ys.append(pt[1])
    if not xs:
        return None
    return min(xs), min(ys), max(xs), max(ys)


# --------------------------------------------------------------------------- lengths / splitting / trim

def cubic_point(p0, c1, c2, p3, t):
    mt = 1 - t
    a, b, c, d = mt * mt * mt, 3 * mt * mt * t, 3 * mt * t * t, t * t * t
    return (a * p0[0] + b * c1[0] + c * c2[0] + d * p3[0], a * p0[1] + b * c1[1] + c * c2[1] + d * p3[1])


def split_cubic(p0, seg: Seg, t: float) -> tuple[Seg, Seg]:
    """Split cubic (p0, seg) at t. Returns (left, right) segments (right starts at left end)."""
    c1, c2, p3 = seg

    def lp(a, b):
        return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)

    p01, p12, p23 = lp(p0, c1), lp(c1, c2), lp(c2, p3)
    p012, p123 = lp(p01, p12), lp(p12, p23)
    mid = lp(p012, p123)
    return (p01, p012, mid), (p123, p23, p3)


_TABLE_N = 24


def _length_table(p0, seg) -> list[float]:
    cum = [0.0]
    prev = p0
    for i in range(1, _TABLE_N + 1):
        pt = cubic_point(p0, *seg, i / _TABLE_N)
        cum.append(cum[-1] + math.hypot(pt[0] - prev[0], pt[1] - prev[1]))
        prev = pt
    return cum


def _t_at(cum: list[float], s: float) -> float:
    if s <= 0:
        return 0.0
    if s >= cum[-1]:
        return 1.0
    lo, hi = 0, len(cum) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if cum[mid] <= s:
            lo = mid
        else:
            hi = mid
    span = cum[hi] - cum[lo]
    return (lo + ((s - cum[lo]) / span if span else 0.0)) / (len(cum) - 1)


def _sub_cubic(p0, seg, t0, t1) -> tuple[Point, Seg]:
    """Piece of the cubic between t0 and t1; returns (start point, segment)."""
    if t0 > 0:
        left, right = split_cubic(p0, seg, t0)
        p0, seg = left[2], right
        t1 = (t1 - t0) / (1 - t0) if t0 < 1 else 1.0
    if t1 < 1:
        seg, _ = split_cubic(p0, seg, t1)
    return p0, seg


def _contour_segments(sp: Subpath) -> list[tuple[Point, Seg]]:
    out = []
    prev = sp.start
    for s in sp.segs:
        out.append((prev, s))
        prev = s[2]
    if sp.closed and (abs(prev[0] - sp.start[0]) > 1e-9 or abs(prev[1] - sp.start[1]) > 1e-9):
        out.append((prev, _line_seg(prev, sp.start)))
    return out


def subpath_length(sp: Subpath) -> float:
    return sum(_length_table(p0, s)[-1] for p0, s in _contour_segments(sp))


def _get_segment(parts, tables, s0: float, s1: float) -> Subpath | None:
    total = sum(t[-1] for t in tables)
    s0, s1 = max(0.0, s0), min(total, s1)
    if not s0 < s1:
        return None
    out: Subpath | None = None
    acc = 0.0
    for (p0, seg), cum in zip(parts, tables):
        ln = cum[-1]
        a, b = acc, acc + ln
        acc = b
        if b <= s0 or a >= s1 or ln <= 0:
            continue
        t0 = _t_at(cum, s0 - a) if s0 > a else 0.0
        t1 = _t_at(cum, s1 - a) if s1 < b else 1.0
        start, piece = _sub_cubic(p0, seg, t0, t1)
        if out is None:
            out = Subpath(start)
        out.segs.append(piece)
    return out


def trim_subpaths(subs, trim_start: float, trim_end: float, trim_offset: float) -> list[Subpath]:
    """Replicates Android VectorDrawable trimming.

    Like Android (SkPathMeasure without nextContour) only the *first* contour with a
    non-zero length is measured and kept; start/end wrap with fmod, so a range that
    crosses the path start is drawn as two pieces.
    """
    if trim_start == 0.0 and trim_end == 1.0:
        return list(subs)
    first = None
    for sp in subs:
        parts = _contour_segments(sp)
        tables = [_length_table(p0, s) for p0, s in parts]
        if sum(t[-1] for t in tables) > 0:
            first = (parts, tables)
            break
    if first is None:
        return []
    parts, tables = first
    total = sum(t[-1] for t in tables)
    start = total * math.fmod(trim_start + trim_offset, 1.0)
    end = total * math.fmod(trim_end + trim_offset, 1.0)
    out = []
    if start > end:
        a = _get_segment(parts, tables, start, total)
        if a:
            out.append(a)
        if end > 0:
            b = _get_segment(parts, tables, 0.0, end)
            if b:
                out.append(b)
    else:
        a = _get_segment(parts, tables, start, end)
        if a:
            out.append(a)
    return out


# --------------------------------------------------------------------------- morph auto-fix

def _seg_len_estimate(p0, seg) -> float:
    c1, c2, p3 = seg
    chord = math.dist(p0, p3)
    poly = math.dist(p0, c1) + math.dist(c1, c2) + math.dist(c2, p3)
    return (chord + poly) / 2


def _explicit_closed(sp: Subpath) -> Subpath:
    """Copy of a closed subpath whose last segment returns exactly to the start."""
    sp = sp.copy()
    if not sp.segs:
        sp.segs.append((sp.start, sp.start, sp.start))
    end = sp.end()
    if math.dist(end, sp.start) > 1e-9:
        sp.segs.append(_line_seg(end, sp.start))
    return sp


def _split_to_count(sp: Subpath, count: int) -> Subpath:
    sp = sp.copy()
    if not sp.segs:
        sp.segs.append((sp.start, sp.start, sp.start))
    while len(sp.segs) < count:
        starts = [sp.start] + [s[2] for s in sp.segs[:-1]]
        lens = [_seg_len_estimate(p0, s) for p0, s in zip(starts, sp.segs)]
        i = max(range(len(lens)), key=lens.__getitem__)
        left, right = split_cubic(starts[i], sp.segs[i], 0.5)
        sp.segs[i:i + 1] = [left, right]
    return sp


def _reverse(sp: Subpath) -> Subpath:
    pts = [sp.start] + [s[2] for s in sp.segs]
    segs = []
    for i in range(len(sp.segs) - 1, -1, -1):
        c1, c2, _ = sp.segs[i]
        segs.append((c2, c1, pts[i]))
    return Subpath(pts[-1], segs, sp.closed)


def _rotate(sp: Subpath, k: int) -> Subpath:
    if k == 0:
        return sp
    segs = sp.segs[k:] + sp.segs[:k]
    return Subpath(sp.segs[k - 1][2], segs, sp.closed)


def _vertex_cost(a: Subpath, b: Subpath) -> float:
    cost = (a.start[0] - b.start[0]) ** 2 + (a.start[1] - b.start[1]) ** 2
    for sa, sb in zip(a.segs, b.segs):
        cost += (sa[2][0] - sb[2][0]) ** 2 + (sa[2][1] - sb[2][1]) ** 2
    return cost


def _center(sp: Subpath) -> Point:
    bb = bounds([sp])
    return ((bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2) if bb else sp.start


def make_morphable(da: str, db: str, precision: int = 3) -> tuple[str, str]:
    """Rewrite two path strings so Android can morph between them.

    Both are converted to absolute cubics, subpath counts are padded with collapsed
    contours, segment counts are equalized by splitting the longest segments, and the
    start point / direction of closed contours is chosen to minimize travel.
    """
    sa = [s for s in to_subpaths(parse(da))]
    sb = [s for s in to_subpaths(parse(db))]
    while len(sa) < len(sb):
        c = _center(sb[len(sa)])
        sa.append(Subpath(c, [(c, c, c)], sb[len(sa)].closed))
    while len(sb) < len(sa):
        c = _center(sa[len(sb)])
        sb.append(Subpath(c, [(c, c, c)], sa[len(sb)].closed))

    out_a, out_b = [], []
    for a, b in zip(sa, sb):
        closed = a.closed and b.closed
        if a.closed:
            a = _explicit_closed(a)
        if b.closed:
            b = _explicit_closed(b)
        n = max(len(a.segs), len(b.segs), 1)
        a = _split_to_count(a, n)
        b = _split_to_count(b, n)
        if closed:
            best = None
            for cand in (b, _reverse(b)):
                for k in range(n):
                    r = _rotate(cand, k)
                    cost = _vertex_cost(a, r)
                    if best is None or cost < best[0]:
                        best = (cost, r)
            b = best[1]
        a.closed = b.closed = closed
        out_a.append(a)
        out_b.append(b)
    return format_subpaths(out_a, precision), format_subpaths(out_b, precision)


def reverse_path_data(d: str, precision: int = 3) -> str:
    return format_subpaths([_reverse(sp) for sp in to_subpaths(parse(d))], precision)
