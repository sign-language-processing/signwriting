"""Build ``face_decompositions.json`` from ``SuttonSignWritingOneD.ttf``.

Reads the TrueType composite glyph table produced by
``sign-language-processing/signwriting-fonts`` (``fonts/SuttonSignWritingOneD.ttf``)
to extract:

1. ``decompositions``: mapping every decomposable full-head facial feature
   symbol (``S30a..S36c``) composed of ``S2ff00`` plus one bare facial marker
   to ``[bare_symbol, dx, dy]`` in SignWriting 2D pixel coordinates.
2. ``head_circles``: mapping every oversized face-circle glyph (``S2ff..S36c``
   whose box exceeds 40x40, such as ``S301..S309`` head movement / face
   direction arrows or ``S36a00``) to the ``[hdx, hdy]`` offset of its 36x36
   head circle so co-located heads group cleanly without runtime image search.

Usage:
    python -m signwriting.utils.canonicalize.build_face_decompositions \\
        --font-1d /path/to/SuttonSignWritingOneD.ttf
"""
import argparse
import json
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.request import urlopen

from fontTools.ttLib import TTFont  # pylint: disable=import-error
from PIL import Image, ImageDraw, ImageFilter

from signwriting.formats.fsw_to_swu import key2id, symbol_line
from signwriting.visualizer.visualize import get_font, get_symbol_size

DEFAULT_FONT_1D_URL = (
    "https://raw.githubusercontent.com/sign-language-processing/signwriting-fonts/"
    "main/fonts/SuttonSignWritingOneD.ttf"
)
DEFAULT_OUTPUT = Path(__file__).with_name("face_decompositions.json")

_FACE_RE = re.compile(r"^S(2ff|3[0-6][0-9a-f])[0-5][0-9a-f]$")
_FACE_FEATURE_MIN = 0x30a
_UNITS_PER_PIXEL = 10.0
_HEAD_MIN_DIM = 34
_HEAD_MAX_DIM = 40


def _render_line_gray(symbol: str) -> Tuple[int, int, Image.Image]:
    width, height = get_symbol_size(symbol)
    img = Image.new("L", (width, height), 0)
    ImageDraw.Draw(img).text((0, 0), symbol_line(key2id(symbol)), fill=255, font=get_font("SuttonSignWritingLine"))
    return width, height, img


def _find_head_circle_in_line_font(
    symbol: str, head_pts: List[Tuple[int, int]], hw: int, hh: int
) -> Optional[Tuple[int, int]]:
    w, h, img = _render_line_gray(symbol)
    if w < _HEAD_MIN_DIM or h < _HEAD_MIN_DIM:
        return None
    dil = img.filter(ImageFilter.MaxFilter(3)).tobytes()
    best_rec = 0.0
    best_off = (0, 0)
    for dy in range(max(1, h - hh + 1)):
        for dx in range(max(1, w - hw + 1)):
            hits = sum(
                1
                for hx, hy in head_pts
                if dx + hx < w and dy + hy < h and dil[(dy + hy) * w + (dx + hx)] >= 56
            )
            rec = hits / len(head_pts)
            if rec > best_rec:
                best_rec = rec
                best_off = (dx, dy)
    return best_off if best_rec >= 0.75 else None


def _extract_decompositions(glyf) -> Dict[str, List]:
    """Read ``S30a..S36c`` -> ``[bare_symbol, dx, dy]`` from 1D TTF composites."""
    head = glyf["S2ff00"]
    decompositions: Dict[str, List] = {}

    for gname in sorted(glyf.keys()):
        if not _FACE_RE.match(gname) or int(gname[1:4], 16) < _FACE_FEATURE_MIN:
            continue
        glyph = glyf[gname]
        if not glyph.isComposite():
            continue
        head_comps = [c for c in glyph.components if c.glyphName == "S2ff00"]
        other_comps = [c for c in glyph.components if c.glyphName != "S2ff00"]
        if len(head_comps) != 1 or len(other_comps) != 1:
            continue
        bare_comp = other_comps[0]
        if getattr(bare_comp, "transform", None) is not None:
            continue
        bare_name = bare_comp.glyphName
        if not _FACE_RE.match(bare_name):
            continue
        bare_glyph = glyf[bare_name]
        h_comp = head_comps[0]
        # Convert y-UP 1D font units (10 units/px) to y-DOWN 2D SignWriting pixel offsets.
        dx = round(((bare_glyph.xMin + bare_comp.x) - (head.xMin + h_comp.x)) / _UNITS_PER_PIXEL)
        dy = round(((head.yMax + h_comp.y) - (bare_glyph.yMax + bare_comp.y)) / _UNITS_PER_PIXEL)
        decompositions[gname] = [bare_name, dx, dy]

    return decompositions


def _extract_oversized_head_circles(glyf) -> Dict[str, List[int]]:
    """Locate the 36x36 head circle inside oversized ``S2ff..S36c`` face glyphs."""
    hw, hh, head_img = _render_line_gray("S2ff00")
    head_bytes = head_img.tobytes()
    head_pts = [(x, y) for y in range(hh) for x in range(hw) if head_bytes[y * hw + x] >= 56]
    head_circles: Dict[str, List[int]] = {}

    for gname in sorted(glyf.keys()):
        if not _FACE_RE.match(gname):
            continue
        try:
            w, h = get_symbol_size(gname)
        except Exception:  # pylint: disable=broad-exception-caught
            continue
        if w < _HEAD_MIN_DIM or h < _HEAD_MIN_DIM:
            continue
        if w <= _HEAD_MAX_DIM and h <= _HEAD_MAX_DIM:
            continue
        off = _find_head_circle_in_line_font(gname, head_pts, hw, hh)
        if off is not None:
            head_circles[gname] = [off[0], off[1]]

    return head_circles


def _format_json(data: dict) -> str:
    """Format JSON with one compact line per symbol entry for clean diffs."""
    lines = [
        "{",
        f'  "source": {json.dumps(data["source"])},',
        '  "decompositions": {',
    ]
    decomp_items = sorted(data["decompositions"].items())
    for idx, (k, v) in enumerate(decomp_items):
        comma = "," if idx + 1 < len(decomp_items) else ""
        lines.append(f'    {json.dumps(k)}: {json.dumps(v)}{comma}')
    lines.append("  },")
    lines.append('  "head_circles": {')
    circle_items = sorted(data["head_circles"].items())
    for idx, (k, v) in enumerate(circle_items):
        comma = "," if idx + 1 < len(circle_items) else ""
        lines.append(f'    {json.dumps(k)}: {json.dumps(v)}{comma}')
    lines.append("  }")
    lines.append("}")
    return "\n".join(lines) + "\n"


def build_face_decompositions(font_1d_path: Path, output_path: Path = DEFAULT_OUTPUT) -> dict:
    tt = TTFont(str(font_1d_path))
    glyf = tt["glyf"]
    data = {
        "source": "sign-language-processing/signwriting-fonts fonts/SuttonSignWritingOneD.ttf",
        "decompositions": _extract_decompositions(glyf),
        "head_circles": _extract_oversized_head_circles(glyf),
    }
    output_path.write_text(_format_json(data), encoding="utf-8")
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--font-1d", type=Path, help="Local path to SuttonSignWritingOneD.ttf")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="Output JSON path")
    args = parser.parse_args()

    font_path = args.font_1d
    tmp_path = None
    if font_path is None:
        tmp_path = Path("/tmp/SuttonSignWritingOneD.ttf")
        with urlopen(DEFAULT_FONT_1D_URL, timeout=60) as resp:  # nosec B310
            tmp_path.write_bytes(resp.read())
        font_path = tmp_path

    try:
        data = build_face_decompositions(font_path, args.output)
        print(
            f"Wrote {args.output}: {len(data['decompositions'])} decompositions, "
            f"{len(data['head_circles'])} oversized head circles"
        )
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink()


if __name__ == "__main__":
    main()
