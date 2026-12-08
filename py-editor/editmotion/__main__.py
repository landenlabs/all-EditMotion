"""EditMotion entry point.

    python -m editmotion [file]                    open the editor
    python -m editmotion convert IN OUT            convert between .xml / .svg (see --help)
    python -m editmotion render IN OUT.png [--time MS] [--size PX]
    python -m editmotion check IN                  list problems Android would hit
"""
from __future__ import annotations

import argparse
import os
import sys


def _load(path):
    from .ui.main_window import load_any
    return load_any(path)


def _cli(argv) -> int:
    ap = argparse.ArgumentParser(prog="editmotion")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("convert", help="convert IN to OUT; format chosen by OUT's extension")
    c.add_argument("src")
    c.add_argument("dst")
    c.add_argument("--format", choices=["auto", "avd", "vector", "svg", "svg-anim"], default="auto",
                   help="auto: .xml -> avd if animated else vector, .svg -> static svg")
    r = sub.add_parser("render", help="render one frame to PNG")
    r.add_argument("src")
    r.add_argument("dst")
    r.add_argument("--time", type=float, default=0.0, help="time in ms")
    r.add_argument("--size", type=int, default=256, help="longest side in px")
    k = sub.add_parser("check", help="report Android problems")
    k.add_argument("src")
    a = ap.parse_args(argv)

    from . import animation, io_android, io_svg
    if a.cmd == "check":
        doc = _load(a.src)
        issues = doc.warnings + animation.validate(doc)
        for i in issues:
            print("•", i)
        print("OK" if not issues else f"{len(issues)} issue(s)")
        return 1 if issues else 0
    if a.cmd == "convert":
        doc = _load(a.src)
        fmt = a.format
        if fmt == "auto":
            fmt = "svg" if a.dst.lower().endswith(".svg") else ("avd" if doc.blocks else "vector")
        notes = list(doc.warnings)
        if fmt == "avd":
            text = io_android.export_avd(doc)
        elif fmt == "vector":
            text = io_android.export_vector(doc)
        elif fmt == "svg":
            text = io_svg.export_svg(doc)
        else:
            text, more = io_svg.export_animated_svg(doc)
            notes += more
        with open(a.dst, "w", encoding="utf-8") as f:
            f.write(text)
        for n in notes:
            print("note:", n, file=sys.stderr)
        print(f"wrote {a.dst} ({fmt})")
        return 0
    if a.cmd == "render":
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtGui import QGuiApplication
        app = QGuiApplication([])  # noqa: F841 - needed for QImage text/painting
        from .render import render_image
        doc = _load(a.src)
        w, h = doc.size_dp
        s = a.size / max(w, h)
        render_image(doc, round(w * s), round(h * s), a.time).save(a.dst)
        print(f"wrote {a.dst}")
        return 0
    return 2


def main(argv=None) -> int:
    argv = sys.argv if argv is None else argv
    if len(argv) > 1 and argv[1] in ("convert", "render", "check", "-h", "--help"):
        return _cli(argv[1:])
    from .ui.main_window import run
    return run(argv)


if __name__ == "__main__":
    sys.exit(main())
