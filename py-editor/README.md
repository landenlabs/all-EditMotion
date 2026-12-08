# EditMotion: Android animated vector drawable editor

A desktop editor (Python + PyQt6) for Android `VectorDrawable` / `AnimatedVectorDrawable` XML and SVG,
modeled on [ShapeShifter](https://github.com/alexjlockwood/ShapeShifter).

```
pip3 install -r requirements.txt
python3 run.py                         # open the editor
python3 run.py ../wx-icons/wxa_sun32.xml
```

## Layout

| Area | What it does |
|---|---|
| Layers (left) | Tree of vector / group / path / clip-path. Add, duplicate, delete, reorder, move into or out of groups, wrap in a group, rename (double-click), hide in the preview (👁). Animated layers are orange. |
| Canvas (center) | Live preview at the playhead time. Click a shape to select it; wheel zooms; double-click resets. View menu: background, pixel grid, selection outline. |
| Properties (right) | Every attribute of the selected layer. **⏱** next to an animatable property adds an animation block at the playhead. With a block selected: start offset, duration, interpolator, repeat count/mode, value type, from/to or a keyframe table, Android problem check, and **Make paths morphable**. |
| Position & size (right, under the properties) | Origin **X/Y** and size **W/H** of the selected layer's bounds, in its parent's units (viewport units for top-level layers). Type a new X/Y to move the layer. Type a new W/H to scale it; 🔒 keeps the aspect ratio. You can scale from the center or the top-left, and choose whether stroke widths scale too. ← → ↑ ↓ move it by a step, and **Center** centers it in the viewport. On the canvas, drag a shape to move it (Shift locks to one axis). With the canvas focused, the arrow keys move the selection by 1, Shift+arrow by 10, Alt+arrow by 0.1. |
| Contours (right, for paths) | One path can draw several separate shapes (one per `M…` contour). In `wxa_windy24`, for example, the three faint guides are all in `wind_guides`. The list shows each contour with its bounds. Select one, or click the selected path again on the canvas, to work on just that shape: **+ Add** (a short line, typed path data, or a copy of another path), **⧉** duplicate, **✕** delete, **↑/↓** reorder (trim paths only trim the first contour), and **Split** (one path layer per contour). Position & size, the arrow keys and canvas dragging then act on that contour only. Esc goes back to the whole layer. With **Also move identical copies in other paths** on, a streak and its guide move together; the copies are outlined in pink. |
| Timeline (bottom) | One row per animated property. Drag a block to move it, drag its right edge to change the duration (10 ms snap, Alt for 1 ms), double-click a row to add a block, right-click for duplicate/delete. Click or drag the ruler to scrub. Ctrl+wheel zooms, Shift+wheel pans. |

Shortcuts: Space play/pause, Home rewind, ←/→ step 10 ms, Ctrl+Z / Ctrl+Shift+Z undo/redo,
Delete removes the selected block or layer, Ctrl+U shows the generated XML.

## Formats

| | Import | Export |
|---|---|---|
| Android `<animated-vector>` (inline `aapt:attr`, or `@drawable/` / `@animator/` files in sibling `res/` folders) | ✓ | ✓ |
| Android `<vector>` | ✓ | ✓ |
| SVG (static) | ✓ | ✓ (also "current frame") |
| SVG animated (SMIL) | | ✓ |
| PNG (frame, or frame sequence) | | ✓ |

Round trips keep attribute order, unknown attributes, XML comments (header, layers, targets) and path
gradients (`aapt:attr` inside a path; kept but not drawn). `objectAnimator`s with several
`propertyValuesHolder`s are written back as one animator.

## How the preview follows Android

* `startOffset` delays only the first iteration; `repeatCount` / `repeatMode=reverse` behave like `ValueAnimator`.
* Without an `android:interpolator` the default is `accelerate_decelerate`, as on Android.
* The animator interpolator is applied first, then each keyframe's interpolator shapes the interval that ends at it.
* `<set ordering="sequentially">` is flattened to absolute start times.
* Colors interpolate in linear light, like `ArgbEvaluator` on API 24+.
* Group matrix order: pivot → scale → rotate → translate. Stroke width uses Android's matrix scale.
* Trim paths only trim the **first contour**, and the range wraps around with `trimPathOffset`, as on a device.
* `clip-path` clips the siblings that follow it in its group.
* A path morph is allowed only if both paths have the same commands and the same number of values per command (`PathParser.canMorph`). **Make paths morphable** converts both paths to absolute cubics, pads missing contours, splits segments until the counts match, and picks the start point and direction that need the least movement.

## Move / resize

The layer's geometry is rewritten, and path commands stay as written, so morphs remain compatible.
For a group, its pivot and contents move or scale together and its translation scales, so its
rotate and scale animations still turn around the right point. Animated `pathData`, `pivotX/Y` and
`translateX/Y` values are updated the same way. One exception: a different W and H scale inside a
rotated group can't be exact, and the editor warns when that happens. The sizes shown are the static,
non-animated bounds.

## SVG import

Supports `path`, `rect` (rounded), `circle`, `ellipse`, `line`, `polyline`, `polygon`, `g`, nested `svg`, `use`/`symbol`,
`clipPath`, presentation attributes, `style=""`, and simple `<style>` rules (`.class`, `#id`, `tag`). It also handles
`fill-rule`, opacity, and the transform functions `matrix`, `translate`, `scale`, `rotate` and `skew`.
Transforms that can be expressed without skew become group properties, so they can be animated.
Skewed transforms are baked into the path coordinates. Gradients become their first stop color.
`text`, `image`, masks, filters and dashes are reported and skipped.

## Animated SVG export

Animated values are sampled at 60 fps into SMIL `<animate>` / `<animateTransform>` elements. Finite parts
play once and then hold. Repeating parts loop over the least common multiple of their periods.
Animated trim paths are exported as stroke dashes, so fills are not trimmed.

## Command line

```
python3 -m editmotion convert in.svg out.xml          # .xml -> AVD if animated else vector
python3 -m editmotion convert in.xml out.svg --format svg-anim
python3 -m editmotion render in.xml frame.png --time 500 --size 512
python3 -m editmotion check in.xml                    # problems Android would hit
```

## Tests

```
cd editor
python3 -m unittest discover -s tests
```

These cover path parsing, arcs, trimming and the morph fix; interpolators and colors; repeat and keyframe
timing; a stable round trip and identical animator semantics for every icon in `../wx-icons`; and
pixel comparisons against QtSvg for the static export, animation frames and SVG import. A UI smoke test
runs the main window offscreen.

## Not implemented yet

* Dragging path points on the canvas (edit `pathData` in the properties panel instead).
* Drawing gradients in the preview, and gradient import from SVG.
* Motion-path animators (`propertyXName` / `propertyYName` + `pathData`).
