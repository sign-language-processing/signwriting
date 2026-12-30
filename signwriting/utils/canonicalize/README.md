# canonicalize

Rewrite a single SignWriting sign so co-located face markers are normalized,
symbols are listed in a canonical order, the sign is centered, and its box fits
tightly.

```python
from signwriting.utils.canonicalize import canonicalize

canonicalize("M521x547S20310506x500S33100482x443")
# "M521x554S33100482x482S20310506x539"
```

`canonicalize` accepts ASCII **Formal SignWriting (FSW)**. For SWU input,
convert first via `signwriting.formats.swu_to_fsw.swu2fsw`.

A string may hold several whitespace-separated signs; each is canonicalized
independently and the results are re-joined with a single space.

```python
canonicalize("M524x520S15a11501x497S20600487x479 M507x507S1f720487x492")
# "M519x521S15a11496x498S20600482x480 M510x508S1f720490x493"
```

## Algorithm

1. **Normalize co-located face markers.** Multi-feature faces are commonly
   authored in two incompatible ways: stacking multiple full-head symbols on
   the same face circle (e.g. `S30a00482x482S35000482x482`), or placing bare
   feature overlays inside a blank `S2ff00` circle
   (`S2ff00482x482S30a30488x488S35010495x507`). Before sorting, `canonicalize`
   unifies both to a single form with **one full-head symbol plus bare feature
   overlays for all remaining features at that head**:
   - Group full-head symbols whose 36×36 face-circle anchors are within `±1 px`
     (connected components, so grouping is permutation-invariant and
     idempotent). Drop any redundant plain `S2ff00`, deduplicate identical
     co-located heads, keep one deterministic host head — giving precedence to
     non-decomposable full heads (`S2ff` non-blank, head rims `S300`,
     tilted/open-top `S301-S303`, `S306`, `S31700`, `S32a00`, `S33000`,
     `S35e`), then decomposable structural/directional heads (`S3010x-S3090x`),
     else lowest-key decomposable feature head (`S30a-S36c`) — and rewrite all
     other co-located decomposable heads to their bare overlay at
     `(hx + dx, hy + dy)`.
   - When a standalone `S2ff00` has bare feature marker(s) at their canonical
     placement (`±1 px`), promote the lowest-key matching marker into its
     full-head symbol and drop `S2ff00`; custom-shifted bare markers and
     distinct-position multi-head sequences are left untouched.
   - The decomposition table (317 single-bare `S301-S36c` full heads) and
     face-circle offsets (465 face-circle symbols total) are compiled into
     `rust/signwriting/src/face_data.rs`, built offline from
     `signwriting-fonts`'s `SuttonSignWritingOneD.ttf` composites plus
     same-base visual matching against this package's bundled
     `SuttonSignWritingLine.ttf` via
     `python -m signwriting.utils.canonicalize.build_face_decompositions`.

2. **Order by category.** Each symbol belongs to one ISWA category, sorted in
   the order below.

   | Rank | Category | Base range  |
   | ---- | -------- | ----------- |
   | 0    | faces    | `S2ff-S36c` |
   | 1    | other    | `S36d+`     |
   | 2    | hands    | `S100-S204` |
   | 3    | contact  | `S205-S220` |
   | 4    | movement | `S221-S2fe` |

   This order was derived empirically: across the `single_signs` corpus, for
   every pair of categories the dominant writing order is faces → other →
   hands → contact → movement (e.g. faces precede hands 69% of the time,
   hands precede movement 78%). Within faces, bare facial markers are grouped
   with their nearest head (ordered by face-circle anchor, top-to-bottom then
   left-to-right), with each head's circle written before its own bare markers
   (even arrows placed above the head) so multi-head signs finish one head
   completely before moving to the next.

   For each non-face category, choose one symbol at a time. Comparing the
   centers lets a short handshape stay beside a taller neighbor even when
   their top edges differ.

   - A symbol waits if another remaining symbol is higher by more than 65%
     of their average height. For variants of the same base symbol (different
     fills or rotations), allow up to 90% to accommodate staggered pairs.
   - Among the symbols that can go next, choose the smallest `y + 2x` using
     the center of each bounding box. Smaller x favors the left. Break ties
     by center x, left edge, top edge, then symbol key.
   - Remove the chosen symbol from consideration and repeat. This gives a
     preferred order. Visible overlaps still take priority in step 3.

   For example, two 30-unit-tall variants of the same handshape can differ
   by up to 27 units in center height before the upper one must come first.
   The same rules apply to fingerspelling and other arrangements. This can
   change the serialized sequence for existing signs, so use the same
   canonicalizer version when preparing training data and running inference.

3. **Keep an overlap only when its draw order is visible.** When two glyphs
   share an inked pixel, one is drawn on top of the other - but that only
   affects the image if the two paint a shared pixel with *different* colors
   (e.g. a hand's opaque white fill covering a face's line). So each
   overlapping pair is checked with 1-bit line/fill masks: if swapping draw
   order leaves the image unchanged, the pair sorts into canonical order; if it
   differs, the pair keeps its input order. These order-sensitive pairs become
   hard precedence constraints, and the canonical order is produced by a
   topological sort that honours them while otherwise following the category
   order above.

4. **Center the sign.** The sign is translated so its center lands on
   (500, 500). The pivot is the face/trunk when present, and the full bounding
   box otherwise - a port of `@sutton-signwriting/font-ttf`'s `signNormalize`:

   | Axis       | Pivot when present | Range       |
   | ---------- | ------------------ | ----------- |
   | horizontal | face               | `S2ff-S36c` |
   | vertical   | face + trunk       | `S2ff-S375` |

   So a sign with a face is centered horizontally on the face (the hands and
   movements sit around it), matching how SignWriting anchors the body rather
   than centering the whole drawing as a blob.

5. **Tighten the box.** The box's bottom-right corner is recomputed from the
   symbols' rendered sizes (the same calculation `signwriting_to_image`
   performs with `trust_box=False`, exposed as
   `signwriting.visualizer.visualize.signwriting_box`) and shifted by the
   centering offset. The box marker (`M`/`L`/`R`/`B`) is preserved.

`canonicalize` is idempotent. When no co-located face symbols are rewritten,
`render(canonicalize(sign))` is pixel-identical to `render(sign)` (cropped to
its content); when stacked full-head symbols or `S2ff00` + bare markers are
unified, the single face circle plus font-aligned bare overlays preserve the
rendered sign visually (eliminating redundant overlapping head circles).

## Caveats

* Overlap detection relies on the `SuttonSignWriting` fonts being available
  (loaded via `signwriting.visualizer.visualize`).
* Overlap and the both-ways render comparison use crisp 1-bit glyph masks.
  Antialiased rendering can blend glyph fringes that the 1-bit masks treat as
  disjoint, so the strict pixel-identity guarantee for reorder-only signs holds
  for non-antialiased rendering.
* The centering *rule* matches signmaker's `signNormalize` exactly, but glyph
  sizes are measured with this package's renderer (`get_symbol_size`) rather
  than font-ttf's Chrome-canvas metrics, so centered coordinates can differ
  from signmaker by ≤1px on some glyphs.

## Examples

Real signs from the `single_signs` corpus, one per kind of fix. Images are
rendered live by
[signbank.org's glyphogram](https://www.signbank.org/signpuddle2.0/glyphogram.php),
which trusts the box in the FSW (so a wrong box shows up as clipping or
padding).

| Fix | Source | Target |
| --- | --- | --- |
| **Box too small.** The downward arrow (`S21b00` at y=582) falls below the stated box (`550`), so it renders clipped. The symbols are already in canonical order; the sign is re-centered and the box recomputed to fit, so the full arrow is shown. | `M521x550S36d00479x450S1001c494x520S21b00500x582` <br> ![](https://www.signbank.org/signpuddle2.0/glyphogram.php?text=M521x550S36d00479x450S1001c494x520S21b00500x582&pad=10&size=2) | `M521x639S36d00479x498S1001c494x568S21b00500x630` <br> ![](https://www.signbank.org/signpuddle2.0/glyphogram.php?text=M521x639S36d00479x498S1001c494x568S21b00500x630&pad=10&size=2) |
| **Order fixed, no overlap.** The face (`S32400`) is written after the hand (`S18500`), but faces come first. They don't overlap, so the face moves to the front; the image is unchanged. | `M563x553S18500536x495S32400482x483S29900549x521` <br> ![](https://www.signbank.org/signpuddle2.0/glyphogram.php?text=M563x553S18500536x495S32400482x483S29900549x521&pad=10&size=2) | `M563x552S32400482x482S18500536x494S29900549x520` <br> ![](https://www.signbank.org/signpuddle2.0/glyphogram.php?text=M563x552S32400482x482S18500536x494S29900549x520&pad=10&size=2) |
| **Order fixed despite overlap.** The face (`S33100`) overlaps the hand (`S11511`), but the hand has no fill there, so rendering both orders is identical - the face can safely move to the front. | `M544x527S11511503x500S33100482x482S20600522x495` <br> ![](https://www.signbank.org/signpuddle2.0/glyphogram.php?text=M544x527S11511503x500S33100482x482S20600522x495&pad=10&size=2) | `M544x527S33100482x482S11511503x500S20600522x495` <br> ![](https://www.signbank.org/signpuddle2.0/glyphogram.php?text=M544x527S33100482x482S11511503x500S20600522x495&pad=10&size=2) |
| **Order fixed despite overlap.** The eyebrow (`S30a00`) overlaps the hand (`S10000`), but again neither covers the other, so the rendered image is unaffected and the face is written first. | `M518x529S10000469x499S30a00482x482` <br> ![](https://www.signbank.org/signpuddle2.0/glyphogram.php?text=M518x529S10000469x499S30a00482x482&pad=10&size=2) | `M518x529S30a00482x482S10000469x499` <br> ![](https://www.signbank.org/signpuddle2.0/glyphogram.php?text=M518x529S30a00482x482S10000469x499&pad=10&size=2) |
| **Order can't be fixed.** Two hands (`S10010`, `S15d59`) overlap, and the right one's opaque white fill covers the left one's lines - rendering the two orders gives different images, so the input order is kept. We'd normally write the top-left hand (`S15d59`) first, but here it has to come second. | `M515x516S10010500x486S15d59485x484` <br> ![](https://www.signbank.org/signpuddle2.0/glyphogram.php?text=M515x516S10010500x486S15d59485x484&pad=10&size=2) | `M515x516S10010500x486S15d59485x484` <br> ![](https://www.signbank.org/signpuddle2.0/glyphogram.php?text=M515x516S10010500x486S15d59485x484&pad=10&size=2) |
| **Stacked heads normalized.** Three full-head symbols (`S36a00`, `S30a00`, `S35000`) share one face circle. `S30a00` hosts the single face circle and the other two become bare overlays (`S35010`, `S36a10`), eliminating redundant overlapping head circles. | `M518x582S36a00482x477S20e00494x517S10a00493x531S22e04493x564S30a00482x477S35000482x477` <br> ![](https://www.signbank.org/signpuddle2.0/glyphogram.php?text=M518x582S36a00482x477S20e00494x517S10a00493x531S22e04493x564S30a00482x477S35000482x477&pad=10&size=2) | `M518x583S30a00482x478S35010495x503S36a10490x510S10a00493x532S20e00494x518S22e04493x565` <br> ![](https://www.signbank.org/signpuddle2.0/glyphogram.php?text=M518x583S30a00482x478S35010495x503S36a10490x510S10a00493x532S20e00494x518S22e04493x565&pad=10&size=2) |

### Centering

Centering is a uniform translation, so it never changes the rendered image -
its job is to give every equivalent sign one set of coordinates. The same sign
drawn at two different offsets normalizes to a single form:

```python
canonicalize("M544x527S11511503x500S33100482x482S20600522x495")  # as authored
canonicalize("M564x547S11511523x520S33100502x502S20600542x515")  # shifted +20,+20
# both -> "M544x527S33100482x482S11511503x500S20600522x495"
```

With a face present, the horizontal pivot is the face, not the whole drawing -
so the face's midpoint lands on `x=500` regardless of where the hands reach:

```python
canonicalize("M620x540S33000482x460S10000600x500")
# "M609x552S33000476x482S10000594x522"  (face S33000 centered on x=500)
```
