"""Build ``face_decompositions.json`` from ``SuttonSignWritingOneD.ttf``.

Reads the TrueType composite glyph table from
``sign-language-processing/signwriting-fonts`` (``fonts/SuttonSignWritingOneD.ttf``)
to identify every decomposable full-head facial feature symbol (``S30a..S36c``)
composed of ``S2ff00`` plus one bare facial marker, then aligns offsets against
this package's bundled ``SuttonSignWritingLine.ttf``:

1. ``decompositions``: ``{full_head_sym: [bare_sym, dx, dy]}`` (all full-head
   symbols in this table have their 36x36 face circle at ``(0, 0)``).
2. ``head_circles``: ``{sym: [hdx, hdy]}`` for every other face-circle symbol
   in ``S2ff..S36c`` (excluding bare symbols such as ``S36b10`` that happen to
   be ~36x36 without a face circle).

Usage:
    python -m signwriting.utils.canonicalize.build_face_decompositions \\
        --font-1d /path/to/SuttonSignWritingOneD.ttf
"""
import argparse
import json
import re
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.request import urlopen

from fontTools.ttLib import TTFont  # pylint: disable=import-error
import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from signwriting.formats.fsw_to_swu import key2id, symbol_line
from signwriting.visualizer.visualize import get_font, get_symbol_size

DEFAULT_FONT_1D_URL = (
    "https://raw.githubusercontent.com/sign-language-processing/signwriting-fonts/"
    "main/fonts/SuttonSignWritingOneD.ttf"
)
DEFAULT_OUTPUT = Path(__file__).with_name("face_decompositions.json")

_FACE_RE = re.compile(r"^S(2ff|3[0-6][0-9a-f])[0-5][0-9a-f]$")
_FACE_MIN, _FACE_MAX = 0x2ff, 0x36c
_FACE_FEATURE_MIN = 0x30a
_UNITS_PER_PIXEL = 10.0
_PAD = 6  # keeps negative font bearings (e.g. top=-1 on S2ff00) unclipped
_INK_THRESHOLD = 56
_CIRCLE_MIN_DIM = 33
_CIRCLE_MIN_RECALL = 0.90


def _render_line_gray(symbol: str) -> np.ndarray:
    """Render ``symbol`` onto a padded grayscale canvas with origin at ``(_PAD, _PAD)``."""
    font = get_font("SuttonSignWritingLine")
    glyph = symbol_line(key2id(symbol))
    _, _, right, bottom = font.getbbox(glyph)
    img = Image.new("L", (max(right, 1) + _PAD * 2, max(bottom, 1) + _PAD * 2), 0)
    ImageDraw.Draw(img).text((_PAD, _PAD), glyph, fill=255, font=font)
    return np.array(img, dtype=np.float32)


def _refine_bare_offset(  # pylint: disable=too-many-locals
    full_g: np.ndarray, head_g: np.ndarray, bare_g: np.ndarray, dx0: int, dy0: int
) -> Tuple[int, int]:
    """Refine a 1D-font ``(dx, dy)`` within +/-2 px against ``SuttonSignWritingLine``."""
    best = None
    for ddy in range(-2, 3):
        for ddx in range(-2, 3):
            dx, dy = dx0 + ddx, dy0 + ddy
            h = max(full_g.shape[0], head_g.shape[0], bare_g.shape[0] + max(0, dy))
            w = max(full_g.shape[1], head_g.shape[1], bare_g.shape[1] + max(0, dx))
            c1 = np.zeros((h, w), dtype=np.float32)
            c2 = np.zeros((h, w), dtype=np.float32)
            c1[:full_g.shape[0], :full_g.shape[1]] = full_g
            c2[:head_g.shape[0], :head_g.shape[1]] = head_g
            y0, x0 = max(0, dy), max(0, dx)
            by0, bx0 = max(0, -dy), max(0, -dx)
            bh = min(bare_g.shape[0] - by0, h - y0)
            bw = min(bare_g.shape[1] - bx0, w - x0)
            if bh > 0 and bw > 0:
                c2[y0:y0 + bh, x0:x0 + bw] = np.maximum(
                    c2[y0:y0 + bh, x0:x0 + bw], bare_g[by0:by0 + bh, bx0:bx0 + bw]
                )
            score = (round(float(np.abs(c1 - c2).mean()), 3), abs(ddx) + abs(ddy))
            if best is None or score < best[0]:
                best = (score, dx, dy)
    return best[1], best[2]


def _extract_decompositions(glyf, head_g: np.ndarray) -> Dict[str, List]:
    """Read ``S30a..S36c`` -> ``[bare_symbol, dx, dy]`` from 1D composites and align to 2D line font."""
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
        if getattr(bare_comp, "transform", None) is not None or not _FACE_RE.match(bare_comp.glyphName):
            continue
        bare_glyph = glyf[bare_comp.glyphName]
        h_comp = head_comps[0]
        dx1d = round(((bare_glyph.xMin + bare_comp.x) - (head.xMin + h_comp.x)) / _UNITS_PER_PIXEL)
        dy1d = round(((head.yMax + h_comp.y) - (bare_glyph.yMax + bare_comp.y)) / _UNITS_PER_PIXEL)
        dx, dy = _refine_bare_offset(
            _render_line_gray(gname), head_g, _render_line_gray(bare_comp.glyphName), dx1d, dy1d
        )
        decompositions[gname] = [bare_comp.glyphName, dx, dy]

    return decompositions


def _find_head_circle(  # pylint: disable=too-many-locals
    sym: str, hx_pts: np.ndarray, hy_pts: np.ndarray, head_vals: np.ndarray
) -> Optional[Tuple[int, int]]:
    """Return the ``(dx, dy)`` offset of ``S2ff00`` inside ``sym``, or ``None``."""
    try:
        w, h = get_symbol_size(sym)
    except Exception:  # pylint: disable=broad-exception-caught
        return None
    if w < _CIRCLE_MIN_DIM or h < _CIRCLE_MIN_DIM:
        return None
    g = _render_line_gray(sym)
    if not (g >= _INK_THRESHOLD).any():
        return None
    dil = (
        np.array(Image.fromarray(((g >= _INK_THRESHOLD) * 255).astype(np.uint8)).filter(ImageFilter.MaxFilter(3))) > 0
    )
    gh, gw = g.shape
    cands = []
    for dy in range(-2, max(1, gh - _PAD - 32)):
        ys = hy_pts + _PAD + dy
        if ys.min() < 0 or ys.max() >= gh:
            continue
        for dx in range(-2, max(1, gw - _PAD - 32)):
            xs = hx_pts + _PAD + dx
            if xs.min() < 0 or xs.max() >= gw:
                continue
            rec = float(dil[ys, xs].sum()) / len(head_vals)
            if rec >= _CIRCLE_MIN_RECALL:
                l1 = float(np.abs(g[ys, xs] - head_vals).mean())
                cands.append((l1, -rec, abs(dx) + abs(dy), dx, dy))
    if not cands:
        return None
    cands.sort()
    return cands[0][3], cands[0][4]


def _extract_head_circles(decompositions: Dict[str, List], head_g: np.ndarray) -> Dict[str, List[int]]:
    """Locate the ``S2ff00`` face circle in every non-decomposable ``S2ff..S36c`` head glyph."""
    head_pts = np.argwhere(head_g >= _INK_THRESHOLD)
    hy_pts = head_pts[:, 0] - _PAD
    hx_pts = head_pts[:, 1] - _PAD
    head_vals = head_g[head_pts[:, 0], head_pts[:, 1]]
    head_circles: Dict[str, List[int]] = {}

    for base in range(_FACE_MIN, _FACE_MAX + 1):
        for fill in range(6):
            for rot in range(16):
                sym = f"S{base:03x}{fill}{rot:x}"
                off = _find_head_circle(sym, hx_pts, hy_pts, head_vals)
                if off is None:
                    continue
                if sym in decompositions:
                    if off != (0, 0):
                        raise ValueError(f"Expected (0, 0) circle offset for decomposable {sym}, got {off}")
                else:
                    head_circles[sym] = [off[0], off[1]]

    return head_circles


def _format_json(data: dict) -> str:
    """Format JSON with one compact line per symbol entry for clean diffs."""
    lines = [
        "{",
        f'  "source": {json.dumps(data["source"])},',
        '  "decompositions": {',
    ]
    for section, trailing in (("decompositions", ","), ("head_circles", "")):
        if section != "decompositions":
            lines.append(f'  "{section}": {{')
        items = sorted(data[section].items())
        for idx, (k, v) in enumerate(items):
            comma = "," if idx + 1 < len(items) else ""
            lines.append(f'    {json.dumps(k)}: {json.dumps(v)}{comma}')
        lines.append(f"  }}{trailing}")
    lines.append("}")
    return "\n".join(lines) + "\n"


def build_face_decompositions(font_1d_path: Path, output_path: Path = DEFAULT_OUTPUT) -> dict:
    glyf = TTFont(str(font_1d_path))["glyf"]
    head_g = _render_line_gray("S2ff00")
    decompositions = _extract_decompositions(glyf, head_g)
    head_circles = _extract_head_circles(decompositions, head_g)
    data = {
        "source": "sign-language-processing/signwriting-fonts fonts/SuttonSignWritingOneD.ttf",
        "decompositions": decompositions,
        "head_circles": head_circles,
    }
    output_path.write_text(_format_json(data), encoding="utf-8")
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--font-1d", type=Path, help="Local path to SuttonSignWritingOneD.ttf")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="Output JSON path")
    args = parser.parse_args()

    if args.font_1d is not None:
        data = build_face_decompositions(args.font_1d, args.output)
    else:
        with tempfile.TemporaryDirectory() as tmpdir:
            font_path = Path(tmpdir) / "SuttonSignWritingOneD.ttf"
            with urlopen(DEFAULT_FONT_1D_URL, timeout=60) as resp:  # nosec B310
                font_path.write_bytes(resp.read())
            data = build_face_decompositions(font_path, args.output)

    print(
        f"Wrote {args.output}: {len(data['decompositions'])} decompositions, "
        f"{len(data['head_circles'])} other head circles"
    )


if __name__ == "__main__":
    main()
