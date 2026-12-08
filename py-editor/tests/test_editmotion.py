"""Tests for EditMotion. Run:  python3 -m unittest discover -s tests  (from editor/)."""
from __future__ import annotations

import glob
import math
import os
import sys
import unittest
import xml.etree.ElementTree as ET

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from PyQt6.QtCore import QByteArray, QRectF, Qt  # noqa: E402
from PyQt6.QtGui import QImage, QPainter  # noqa: E402
from PyQt6.QtSvg import QSvgRenderer  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from editmotion import animation, colors, interpolators, io_android, io_svg, pathdata  # noqa: E402
from editmotion import contours  # noqa: E402
from editmotion import transform as xform  # noqa: E402
from editmotion.model import AnimBlock, Document, Keyframe, Layer  # noqa: E402
from editmotion.render import render_image  # noqa: E402

APP = QApplication.instance() or QApplication([])
ICONS = sorted(glob.glob(os.path.join(HERE, "..", "..", "wx-icons", "*.xml")))
TIMES = (0, 120, 333, 700, 1000, 1499, 2600, 4321)


def svg_image(svg: str, w: int, h: int) -> QImage:
    r = QSvgRenderer(QByteArray(svg.encode()))
    img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    r.render(p, QRectF(0, 0, w, h))
    p.end()
    return img


def diff_ratio(a: QImage, b: QImage, tol: int = 60) -> float:
    """Fraction of pixels whose ARGB differs by more than tol in any channel."""
    a = a.convertToFormat(QImage.Format.Format_ARGB32)
    b = b.convertToFormat(QImage.Format.Format_ARGB32)
    ba, bb = bytes(a.constBits().asarray(a.sizeInBytes())), bytes(b.constBits().asarray(b.sizeInBytes()))
    bad = 0
    n = len(ba) // 4
    for i in range(0, len(ba), 4):
        if max(abs(ba[i + k] - bb[i + k]) for k in range(4)) > tol:
            bad += 1
    return bad / n


def coverage(img: QImage) -> int:
    return sum(1 for y in range(0, img.height(), 2) for x in range(0, img.width(), 2)
               if img.pixelColor(x, y).alpha() > 0)


class PathDataTests(unittest.TestCase):
    def test_parse_compact_and_implicit(self):
        n = pathdata.parse("M1.5.5L2-3 4,5a1,1 0 011,1z")
        self.assertEqual(n[0], ("M", [1.5, 0.5]))
        self.assertEqual(n[1], ("L", [2.0, -3.0, 4.0, 5.0]))
        self.assertEqual(n[2], ("a", [1, 1, 0, 0, 1, 1, 1]))
        self.assertEqual(n[3], ("z", []))

    def test_bad_data(self):
        for bad in ("L1", "M1,2 3", "Mx", "C1,2,3"):
            with self.assertRaises(pathdata.PathError):
                pathdata.parse(bad)

    def test_format_roundtrip(self):
        d = "M16.55,31.33a14.97,15.28 0,1 0,29.94 0a14.97,15.28 0,1 0,-29.94 0z"
        self.assertEqual(pathdata.format_nodes(pathdata.parse(d)), d)

    def test_subpaths_endpoints(self):
        subs = pathdata.to_subpaths(pathdata.parse("M0,0h10v10H0zm2,2l1,1s1,1 2,2q1,0 2,0t2,0"))
        self.assertEqual(len(subs), 2)
        self.assertTrue(subs[0].closed)
        self.assertEqual(subs[0].end(), (0.0, 10.0))
        self.assertEqual(subs[1].start, (2.0, 2.0))   # relative m after z starts at subpath start
        self.assertAlmostEqual(subs[1].end()[0], 9.0)

    def test_arc_endpoint_and_radius(self):
        subs = pathdata.to_subpaths(pathdata.parse("M0,10A10,10 0 0,1 20,10"))
        starts = [subs[0].start] + [s[2] for s in subs[0].segs[:-1]]
        pts = [pathdata.cubic_point(p0, *s, 0.5) for p0, s in zip(starts, subs[0].segs)]
        for x, y in pts:
            self.assertAlmostEqual(math.hypot(x - 10, y - 10), 10, delta=0.02)
        self.assertEqual(subs[0].end(), (20.0, 10.0))

    def test_morph_rules(self):
        self.assertIsNone(pathdata.morph_problem("M0,0L1,1", "M5,5L2,2"))
        self.assertIsNotNone(pathdata.morph_problem("M0,0L1,1", "M5,5C2,2 3,3 4,4"))

    def test_make_morphable(self):
        star = "M12,2L14.9,8.6L22,9.3L16.6,14L18.2,21L12,17.3L5.8,21L7.4,14L2,9.3L9.1,8.6Z"
        circle = "M2,12a10,10 0,1 0,20 0a10,10 0,1 0,-20 0z"
        two = "M0,0H5V5H0Z M10,10H15V15H10Z"
        for a, b in ((star, circle), (circle, two), ("M0,0L10,0", two)):
            fa, fb = pathdata.make_morphable(a, b)
            self.assertIsNone(pathdata.morph_problem(fa, fb), (a, b))
            if len(pathdata.to_subpaths(pathdata.parse(a))) != len(pathdata.to_subpaths(pathdata.parse(b))):
                continue  # padding adds collapsed contours, bounds change by design
            # geometry is preserved
            ba = pathdata.bounds(pathdata.to_subpaths(pathdata.parse(a)))
            bfa = pathdata.bounds(pathdata.to_subpaths(pathdata.parse(fa)))
            for u, v in zip(ba, bfa):
                self.assertAlmostEqual(u, v, delta=0.5)

    def test_trim(self):
        line = pathdata.to_subpaths(pathdata.parse("M0,0L10,0"))
        half = pathdata.trim_subpaths(line, 0.25, 0.75, 0)
        self.assertEqual(len(half), 1)
        self.assertAlmostEqual(half[0].start[0], 2.5, places=3)
        self.assertAlmostEqual(half[0].end()[0], 7.5, places=3)
        wrap = pathdata.trim_subpaths(line, 0.5, 1.0, 0.25)   # 0.75..1 + 0..0.25
        self.assertEqual(len(wrap), 2)
        self.assertEqual(pathdata.trim_subpaths(line, 0, 0, 0), [])
        # Only the first contour is trimmed (Android behavior)
        two = pathdata.to_subpaths(pathdata.parse("M0,0L10,0M0,5L10,5"))
        self.assertEqual(len(pathdata.trim_subpaths(two, 0, 0.5, 0)), 1)

    def test_transform(self):
        d = pathdata.transform_path_data("M0,0L1,0", (2, 0, 0, 2, 5, 5))
        subs = pathdata.to_subpaths(pathdata.parse(d))
        self.assertEqual(subs[0].start, (5.0, 5.0))
        self.assertEqual(subs[0].end(), (7.0, 5.0))


class InterpolatorTests(unittest.TestCase):
    def test_endpoints(self):
        for name in interpolators.CHOICES:
            f = interpolators.get(name)
            if interpolators.key(name) == "cycle":
                self.assertAlmostEqual(f(0.25), 1.0, places=6)
                continue
            self.assertAlmostEqual(f(0.0), 0.0, places=3, msg=name)
            self.assertAlmostEqual(f(1.0), 1.0, places=3, msg=name)

    def test_default_is_accelerate_decelerate(self):
        self.assertAlmostEqual(interpolators.get(None)(0.25), interpolators.get("@android:anim/accelerate_decelerate_interpolator")(0.25))
        self.assertLess(interpolators.get(None)(0.25), 0.25)

    def test_colors(self):
        self.assertEqual(colors.parse("#fff"), (255, 255, 255, 255))
        self.assertEqual(colors.parse("#8000ff00"), (128, 0, 255, 0))
        self.assertEqual(colors.lerp("#ff000000", "#ffffffff", 0.0), "#ff000000")
        self.assertEqual(colors.lerp("#ff000000", "#ffffffff", 1.0), "#ffffffff")
        # linear-light interpolation: midpoint is brighter than 0x80
        self.assertGreater(colors.parse(colors.lerp("#000000", "#ffffff", 0.5))[1], 0xb0)


class AnimationTests(unittest.TestCase):
    def doc(self):
        d = Document()
        d.root.children.append(Layer("group", {"name": "g"}))
        return d

    def test_offset_repeat_reverse(self):
        d = self.doc()
        d.blocks.append(AnimBlock("g", "translateX", start=100, duration=100, value_from=0.0, value_to=10.0,
                                  interpolator="@android:interpolator/linear", repeat_count=-1,
                                  repeat_mode="reverse"))
        g = d.root.children[0]
        val = lambda t: animation.evaluate(d, t).get(g.id, {}).get("translateX")  # noqa: E731
        self.assertIsNone(val(50))           # before start: static value
        self.assertAlmostEqual(val(150), 5.0)
        self.assertAlmostEqual(val(199), 9.9)
        self.assertAlmostEqual(val(250), 5.0)  # reversed iteration
        self.assertAlmostEqual(val(290), 1.0)

    def test_finite_hold_and_keyframes(self):
        d = self.doc()
        d.blocks.append(AnimBlock("g", "rotation", start=0, duration=100, interpolator="@android:interpolator/linear",
                                  keyframes=[Keyframe(0.0, 0.0), Keyframe(0.5, 90.0), Keyframe(1.0, 0.0)]))
        g = d.root.children[0]
        val = lambda t: animation.evaluate(d, t)[g.id]["rotation"]  # noqa: E731
        self.assertAlmostEqual(val(25), 45.0)
        self.assertAlmostEqual(val(50), 90.0)
        self.assertAlmostEqual(val(500), 0.0)

    def test_validate_reports_bad_morph(self):
        d = Document()
        d.root.children.append(Layer("path", {"name": "p", "pathData": "M0,0L1,1"}))
        d.blocks.append(AnimBlock("p", "pathData", "pathType", value_from="M0,0L1,1", value_to="M0,0C1,1 2,2 3,3"))
        self.assertTrue(any("morph" in i for i in animation.validate(d)))


@unittest.skipUnless(ICONS, "wx-icons folder not found")
class AndroidIconTests(unittest.TestCase):
    def test_roundtrip_is_stable_and_equivalent(self):
        for f in ICONS:
            with self.subTest(icon=os.path.basename(f)):
                d1 = io_android.load(f)
                self.assertFalse(d1.warnings)
                x1 = io_android.export(d1)
                d2 = io_android.loads(x1)
                self.assertEqual(io_android.export(d2), x1)
                self.assertEqual(len(d1.blocks), len(d2.blocks))
                ids1 = [l.id for l in d1.root.walk()]
                ids2 = [l.id for l in d2.root.walk()]
                for t in TIMES:
                    e1, e2 = animation.evaluate(d1, t), animation.evaluate(d2, t)
                    m1 = {ids1.index(k): v for k, v in e1.items()}
                    m2 = {ids2.index(k): v for k, v in e2.items()}
                    self.assertEqual(m1, m2)

    def test_semantics_match_source(self):
        """Exported XML keeps every animator attribute that affects playback."""
        keys = ("duration", "startOffset", "repeatCount", "repeatMode", "interpolator", "propertyName",
                "valueFrom", "valueTo", "fraction", "value")
        A = io_android.A

        def norm(v):
            try:
                return float(v)
            except ValueError:
                return v
        for f in ICONS:
            with self.subTest(icon=os.path.basename(f)):
                def collect(root):
                    out = []
                    for el in root.iter():
                        tag = io_android._local(el.tag)
                        if tag in ("objectAnimator", "propertyValuesHolder", "keyframe"):
                            out.append((tag, tuple(sorted((k, norm(el.get(A + k))) for k in keys if el.get(A + k)))))
                    return sorted(out)
                src = ET.parse(f).getroot()
                out = ET.fromstring(io_android.export(io_android.load(f)))
                self.assertEqual(collect(src), collect(out))

    def test_comments_preserved(self):
        f = [x for x in ICONS if x.endswith("wxa_test.xml")]
        if not f:
            self.skipTest("wxa_test.xml missing")
        text = io_android.export(io_android.load(f[0]))
        self.assertIn("Static full-size backdrop", text)

    def test_render_matches_qt_svg(self):
        """Our renderer vs QtSvg rendering of the exported static SVG (frame 0 static values)."""
        for f in ICONS:
            with self.subTest(icon=os.path.basename(f)):
                d = io_android.load(f)
                ours = render_image(d, 128, 128, None)
                theirs = svg_image(io_svg.export_svg(d), 128, 128)
                self.assertGreater(coverage(ours), 50)
                self.assertLess(diff_ratio(ours, theirs), 0.02)

    def test_render_frames_match_svg_frames(self):
        for f in ICONS:
            d = io_android.load(f)
            for t in (250, 900):
                with self.subTest(icon=os.path.basename(f), t=t):
                    ours = render_image(d, 96, 96, t)
                    theirs = svg_image(io_svg.export_svg(d, t), 96, 96)
                    self.assertLess(diff_ratio(ours, theirs), 0.03)

    def test_animated_svg_is_valid_xml(self):
        for f in ICONS:
            with self.subTest(icon=os.path.basename(f)):
                svg, _ = io_svg.export_animated_svg(io_android.load(f))
                root = ET.fromstring(svg)
                anims = [e for e in root.iter() if io_svg._local(e.tag) in ("animate", "animateTransform")]
                self.assertTrue(anims)
                for a in anims:
                    self.assertEqual(len(a.get("values").split(";")), len(a.get("keyTimes").split(";")))


class TransformTests(unittest.TestCase):
    def test_path_keeps_commands(self):
        d = "m4,4h10a3,3 0,0 1,3 3v6l-2,2s-1,1 -2,0q1,-1 0,-2t-1,0z M20,20C21,21 22,22 23,23"
        out = xform.map_path_data(d, 2.0, 0.5, 10.0, 10.0, 1.0, -1.0)
        self.assertIsNone(pathdata.morph_problem(d, out))
        mapped = [(10 + 2 * (x - 10) + 1, 10 + 0.5 * (y - 10) - 1) for x, y in
                  [pt for sp in pathdata.to_subpaths(pathdata.parse(d)) for pt in [sp.start] + [s[2] for s in sp.segs]]]
        got = [pt for sp in pathdata.to_subpaths(pathdata.parse(out)) for pt in [sp.start] + [s[2] for s in sp.segs]]
        for (ax, ay), (bx, by) in zip(mapped, got):
            self.assertAlmostEqual(ax, bx, delta=0.002)
            self.assertAlmostEqual(ay, by, delta=0.002)

    def test_rotated_arc_nonuniform_falls_back(self):
        out = xform.map_path_data("M0,0A5,3 30,0 1,10,0", 2.0, 1.0, 0, 0, 0, 0)
        self.assertNotIn("A", out.upper().replace("C", ""))

    def _world_bounds(self, doc, layer, t):
        """{path id: viewport bounds} for every path under layer at time t."""
        ov = animation.evaluate(doc, t)
        out = {}
        for l in layer.walk():
            if l.kind == "path":
                pts = list(xform._points(l, xform.parent_matrix(doc, l, ov), ov, True))
                if pts:
                    out[l.id] = (min(p[0] for p in pts), min(p[1] for p in pts),
                                 max(p[0] for p in pts), max(p[1] for p in pts))
        return out

    def _check(self, kx, ky, dx, dy, need_unrotated=False):
        checked = 0
        for f in ICONS:
            names = [l.name for l in io_android.load(f).root.children if l.kind == "group" and l.name]
            for name in names:
                d = io_android.load(f)
                g = d.find_by_name(name)
                if need_unrotated and any(x.kind == "group" and (x.get_float("rotation") or
                                          d.blocks_for(x.name, "rotation")) for x in g.walk()):
                    continue
                bb = xform.bounds(g)
                ax, ay = (bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2
                before = {t: self._world_bounds(d, g, t) for t in (0, 333, 1250)}
                xform.transform_layer(d, g, kx, ky, ax, ay, dx, dy)
                for t, bounds in before.items():
                    after = self._world_bounds(d, g, t)
                    with self.subTest(icon=os.path.basename(f), group=name, t=t):
                        self.assertEqual(set(bounds), set(after))
                        for pid, (x0, y0, x1, y1) in bounds.items():
                            exp = (ax + kx * (x0 - ax) + dx, ay + ky * (y0 - ay) + dy,
                                   ax + kx * (x1 - ax) + dx, ay + ky * (y1 - ay) + dy)
                            for u, v in zip(exp, after[pid]):
                                self.assertAlmostEqual(u, v, delta=0.08)
                checked += 1
        self.assertGreater(checked, 3)

    def test_move_group_is_exact_while_animating(self):
        self._check(1.0, 1.0, 3.25, -2.5)

    def test_uniform_scale_group_is_exact_while_animating(self):
        self._check(1.5, 1.5, 0.0, 0.0)

    def test_nonuniform_scale_unrotated_group(self):
        self._check(2.0, 0.5, 1.0, 0.0, need_unrotated=True)

    def test_bounds_after_resize(self):
        d = Document()
        p = Layer("path", {"name": "p", "pathData": "M2,2H10V6H2Z", "strokeColor": "#fff", "strokeWidth": 1.0})
        d.root.children.append(p)
        xform.transform_layer(d, p, 2.0, 2.0, 2.0, 2.0)          # top-left anchor
        self.assertEqual(tuple(round(v, 3) for v in xform.bounds(p)), (2.0, 2.0, 18.0, 10.0))
        self.assertEqual(p.get_float("strokeWidth"), 2.0)


WINDY = [x for x in ICONS if x.endswith("wxa_windy24.xml")]


def _geom(d):
    return contours.key(d)


class ContourTests(unittest.TestCase):
    def test_split_keeps_geometry(self):
        for d in ("M4,22H40a6,6 0,1 0,-6 -6M4,32H48a5,5 0,1 1,-5 5M12,44H38a4.5,4.5 0,1 1,-4.5 4.5",
                  "m1,1 2,0 0,2zm5,5l1,1m3,3h2", "M0,0L5,5 6,7Z M10,10C11,11 12,12 13,13"):
            cs = contours.split(d)
            self.assertEqual(len(cs), len(pathdata.to_subpaths(pathdata.parse(d))))
            self.assertTrue(all(c.startswith("M") for c in cs))
            self.assertEqual(_geom(contours.join(cs)), _geom(d))
            for c, sp in zip(cs, pathdata.to_subpaths(pathdata.parse(d))):
                (sc,) = pathdata.to_subpaths(pathdata.parse(c))
                pts_a = [sc.start] + [pt for s_ in sc.segs for pt in s_]
                pts_b = [sp.start] + [pt for s_ in sp.segs for pt in s_]
                self.assertEqual(len(pts_a), len(pts_b))
                for (x0, y0), (x1, y1) in zip(pts_a, pts_b):
                    self.assertAlmostEqual(x0, x1, delta=1e-6)
                    self.assertAlmostEqual(y0, y1, delta=1e-6)

    def test_move_one_relative_contour_leaves_others(self):
        doc = Document()
        p = Layer("path", {"name": "p", "pathData": "m1,1 2,0 0,2zm5,5l1,1m3,3h2"})
        doc.root.children.append(p)
        before = contours.of(p)
        contours.transform(doc, p, 1, dx=10, dy=0)
        after = contours.of(p)
        self.assertEqual(_geom(after[0]), _geom(before[0]))
        self.assertEqual(_geom(after[2]), _geom(before[2]))
        self.assertEqual(_geom(after[1]), _geom(xform.map_path_data(before[1], 1, 1, 0, 0, 10, 0)))

    @unittest.skipUnless(WINDY, "wxa_windy24.xml missing")
    def test_windy_guides_delete_add_move(self):
        doc = io_android.load(WINDY[0])
        g = doc.find_by_name("wind_guides")
        self.assertEqual(len(contours.of(g)), 3)
        # move only the middle guide
        top, mid, bot = contours.of(g)
        contours.apply_to_selection(doc, g, 1, dx=0, dy=3)
        self.assertEqual(contours.of(g)[0], top)
        self.assertEqual(contours.of(g)[2], bot)
        self.assertEqual(contours.bounds(g, 1)[1], contours.bounds(io_android.load(WINDY[0]).find_by_name("wind_guides"), 1)[1] + 3)
        self.assertEqual(doc.find_by_name("wind2").get("pathData"), "M4,32H48a5,5 0,1 1,-5 5")  # not linked
        # delete the top guide, add a new one, reorder
        contours.delete(doc, g, 0)
        self.assertEqual(len(contours.of(g)), 2)
        i = contours.add(doc, g, "M8,56H40")
        self.assertEqual(i, 2)
        j = contours.reorder(doc, g, 2, -1)
        self.assertEqual(j, 1)
        self.assertEqual(contours.of(g)[1], "M8,56H40")
        # the result still saves and reloads
        d2 = io_android.loads(io_android.export(doc))
        self.assertEqual(len(contours.of(d2.find_by_name("wind_guides"))), 3)

    @unittest.skipUnless(WINDY, "wxa_windy24.xml missing")
    def test_move_streak_with_its_guide(self):
        doc = io_android.load(WINDY[0])
        g, w1 = doc.find_by_name("wind_guides"), doc.find_by_name("wind1")
        self.assertEqual(len(contours.find_matches(doc, w1, {contours.key(c) for c in contours.of(w1)})), 1)
        contours.apply_to_selection(doc, w1, None, dx=2, dy=-1, move_matching=True)
        self.assertEqual(contours.key(contours.of(g)[0]), contours.key(w1.get("pathData")))
        self.assertNotEqual(contours.key(contours.of(g)[1]), contours.key(w1.get("pathData")))
        # and the other way round: move a guide contour, the streak follows
        contours.apply_to_selection(doc, g, 2, dx=-3, dy=0, move_matching=True)
        self.assertEqual(contours.key(contours.of(g)[2]), contours.key(doc.find_by_name("wind3").get("pathData")))

    @unittest.skipUnless(WINDY, "wxa_windy24.xml missing")
    def test_split_into_layers(self):
        doc = io_android.load(WINDY[0])
        g = doc.find_by_name("wind_guides")
        before = render_image(doc, 96, 96, None)
        new = contours.split_into_layers(doc, g)
        self.assertEqual([l.name for l in new], ["wind_guides", "wind_guides_2", "wind_guides_3"])
        self.assertLess(diff_ratio(before, render_image(doc, 96, 96, None), tol=4), 0.001)

    def test_animated_pathdata_kept_compatible(self):
        doc = Document()
        p = Layer("path", {"name": "p", "pathData": "M0,0L4,0M0,5L4,5"})
        doc.root.children.append(p)
        doc.blocks.append(AnimBlock("p", "pathData", "pathType", value_from="M0,0L4,0M0,5L4,5",
                                    value_to="M0,1L4,1M0,6L4,6"))
        contours.delete(doc, p, 0)
        contours.transform(doc, p, 0, dx=1)
        self.assertIsNone(pathdata.morph_problem(doc.blocks[0].value_from, doc.blocks[0].value_to))
        self.assertEqual(len(contours.split(doc.blocks[0].value_to)), 1)
        doc.blocks[0].value_to = "M0,0L1,1"
        p.props["pathData"] = "M0,0L1,1M2,2L3,3"
        with self.assertRaises(contours.ContourError):
            contours.delete(doc, p, 0)


SAMPLE_SVG = """<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"
     width="48" height="48" viewBox="0 0 48 48">
  <style>.blue{fill:#2196f3} .ring{fill:none;stroke:#e91e63;stroke-width:3}</style>
  <defs>
    <clipPath id="clipTop"><rect x="0" y="0" width="48" height="24"/></clipPath>
    <linearGradient id="grad"><stop offset="0" stop-color="#4caf50"/><stop offset="1" stop-color="#000"/></linearGradient>
    <circle id="dot" r="3" fill="orange"/>
  </defs>
  <rect class="blue" x="4" y="4" width="16" height="12" rx="3"/>
  <g transform="translate(24 24) rotate(30)">
    <rect x="-6" y="-6" width="12" height="12" fill="rgb(255,193,7)" opacity="0.8"/>
  </g>
  <g transform="matrix(1 0 0.5 1 0 0)"><polygon points="30,4 44,4 40,14" fill="#9c27b0"/></g>
  <circle class="ring" cx="12" cy="34" r="8"/>
  <ellipse cx="36" cy="36" rx="8" ry="5" fill="url(#grad)"/>
  <g clip-path="url(#clipTop)"><circle cx="24" cy="24" r="6" fill="black"/></g>
  <use xlink:href="#dot" x="44" y="44"/>
  <polyline points="2,46 10,40 18,46" fill="none" stroke="teal" stroke-width="2" stroke-linecap="round"/>
  <path d="M30 20 h6 v6 h-6 z M32 22 h2 v2 h-2 z" fill-rule="evenodd" fill="#795548"/>
</svg>"""


class SvgImportTests(unittest.TestCase):
    def test_import_structure(self):
        d = io_svg.loads(SAMPLE_SVG)
        kinds = [l.kind for l in d.root.walk()]
        self.assertIn("clip-path", kinds)
        self.assertEqual(d.viewport, (48.0, 48.0))
        rot = [l for l in d.root.walk() if l.kind == "group" and l.get_float("rotation")]
        self.assertTrue(rot and abs(rot[0].get_float("rotation") - 30) < 1e-6)
        self.assertTrue(any("gradient" in w for w in d.warnings))

    def test_import_renders_like_qtsvg(self):
        # QtSvg implements SVG Tiny (no clipPath), so the clipped group is compared separately.
        clip_line = '<g clip-path="url(#clipTop)"><circle cx="24" cy="24" r="6" fill="black"/></g>'
        svg = SAMPLE_SVG.replace(clip_line, "")
        ours = render_image(io_svg.loads(svg), 144, 144, None)
        theirs = svg_image(svg.replace('fill="url(#grad)"', 'fill="#4caf50"'), 144, 144)
        self.assertLess(diff_ratio(ours, theirs), 0.01)

    def test_clip_path(self):
        img = render_image(io_svg.loads(SAMPLE_SVG), 144, 144, None)
        self.assertEqual(img.pixelColor(72, 66).name(), "#000000")   # circle above the clip edge
        self.assertNotEqual(img.pixelColor(72, 80).name(), "#000000")  # clipped away below y=24

    def test_svg_to_android_and_back(self):
        d = io_svg.loads(SAMPLE_SVG)
        xml = io_android.export(d)
        d2 = io_android.loads(xml)
        a, b = render_image(d, 96, 96, None), render_image(d2, 96, 96, None)
        self.assertLess(diff_ratio(a, b, tol=8), 0.001)

    def test_viewbox_offset(self):
        svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="10 10 20 20"><rect x="10" y="10" width="10" height="10"/></svg>'
        d = io_svg.loads(svg)
        img = render_image(d, 40, 40, None)
        self.assertGreater(img.pixelColor(5, 5).alpha(), 200)
        self.assertEqual(img.pixelColor(30, 30).alpha(), 0)


class UiSmokeTests(unittest.TestCase):
    def test_main_window(self):
        from editmotion.ui.main_window import MainWindow
        w = MainWindow()
        w.resize(1200, 800)
        w.show()
        for f in ICONS[:3]:
            w.open_path(f)
            st = w.state
            for layer in st.doc.layers():
                st.select_layer(layer.id)
            st.set_time(500)
            w.grab()
            if st.doc.blocks:
                st.select_block(st.doc.blocks[0].id)
                w.grab()
            # add an animation through the properties panel, then undo it
            path = next(l for l in st.doc.layers() if l.kind == "path")
            st.select_layer(path.id)
            n = len(st.doc.blocks)
            w.props._add_block("fillAlpha")
            self.assertEqual(len(st.doc.blocks), n + 1)
            w.grab()
            st.undo()
            self.assertEqual(len(st.doc.blocks), n)
            st.redo()
            self.assertEqual(len(st.doc.blocks), n + 1)
            # resize + move through the properties panel
            st.select_layer(path.id)
            w.props._xf_edit("w", 10.0)
            w.props.move_selected(1.0, 0.0)
            w.grab()
        if WINDY:
            w.open_path(WINDY[0])
            g = st.doc.find_by_name("wind_guides")
            st.select_layer(g.id)
            st.set_contour(1)
            w.props._contour_dup()
            self.assertEqual(len(contours.of(st.doc.find_by_name("wind_guides"))), 4)
            w.props.move_selected(0.0, 2.0)
            w.props._contour_delete()
            self.assertEqual(len(contours.of(st.doc.find_by_name("wind_guides"))), 3)
            w.props._set_move_matching(True)
            st.set_contour(0)
            w.grab()
            st.mark_saved()
            st.mark_saved()
        w.close()


if __name__ == "__main__":
    unittest.main()
