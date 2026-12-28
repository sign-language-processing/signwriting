"""Build ``face_decompositions.json`` from ``SuttonSignWritingOneD.ttf`` and ``SuttonSignWritingLine.ttf``.

Combines:
1. Composite glyph pairs from ``sign-language-processing/signwriting-fonts``
   (``fonts/SuttonSignWritingOneD.ttf``), aligned to this package's bundled
   ``SuttonSignWritingLine.ttf`` (and verified against sibling bare fills so
   swapped 1D composites such as ``S36300``/``S36500`` use the matching bare glyph).
2. Same-base, same-rotation visual matching against ``SuttonSignWritingLine.ttf``
   for remaining single-bare full-head symbols (directional heads ``S3010x..S3090x``
   and simple-outline feature heads such as ``S359..S35d``, ``S35f..S361``,
   ``S33100``, ``S36a00..S36c00``).

Output sections in ``face_decompositions.json``:
- ``decompositions``: ``{full_head_sym: [bare_sym, dx, dy]}`` with ``(dx, dy)``
  relative to the 36x36 face-circle anchor.
- ``head_circles``: ``{sym: [hdx, hdy]}`` for every non-decomposable face-circle
  glyph in ``S2ff..S36c`` plus any decomposable head whose circle offset is
  non-zero (excluding bare ~36x36 glyphs such as ``S36b10``).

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
# S2ff/S300 have no bare overlays; S306 (spin ring) and S35e (cheek bulge)
# open/deform the face circle, so S2ff00 + bare draws a closed rim across them.
_NON_COMPOSABLE_BASES = frozenset({0x2ff, 0x300, 0x306, 0x35e})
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


def _symbol_exists(symbol: str) -> bool:
    try:
        w, h = get_symbol_size(symbol)
    except Exception:  # pylint: disable=broad-exception-caught
        return False
    return w > 0 and h > 0 and bool((_render_line_gray(symbol) >= _INK_THRESHOLD).any())


def _compose_and_score(  # pylint: disable=too-many-locals
    full_c: np.ndarray, head_c: np.ndarray, bare_g: np.ndarray, dx: int, dy: int
) -> Tuple[float, np.ndarray, np.ndarray]:
    ch, cw = full_c.shape
    bh, bw = bare_g.shape
    h = max(ch, bh + max(0, dy))
    w = max(cw, bw + max(0, dx))
    c1 = np.zeros((h, w), dtype=np.float32)
    c2 = np.zeros((h, w), dtype=np.float32)
    c1[:ch, :cw] = full_c
    c2[:ch, :cw] = head_c
    y0, x0 = max(0, dy), max(0, dx)
    sy0, sx0 = max(0, -dy), max(0, -dx)
    rh = min(bh - sy0, h - y0)
    rw = min(bw - sx0, w - x0)
    if rh > 0 and rw > 0:
        c2[y0:y0 + rh, x0:x0 + rw] = np.maximum(c2[y0:y0 + rh, x0:x0 + rw], bare_g[sy0:sy0 + rh, sx0:sx0 + rw])
    return float(np.abs(c1 - c2).mean()), c1, c2


def _coverage(c1: np.ndarray, c2: np.ndarray) -> float:
    """Return minimum 1-px-tolerant bidirectional ink coverage."""
    m1 = c1 >= _INK_THRESHOLD
    m2 = c2 >= _INK_THRESHOLD
    d1 = np.array(Image.fromarray(m1.astype(np.uint8) * 255).filter(ImageFilter.MaxFilter(3))) > 0
    d2 = np.array(Image.fromarray(m2.astype(np.uint8) * 255).filter(ImageFilter.MaxFilter(3))) > 0
    return min(
        float((m1 & d2).sum()) / max(1, int(m1.sum())),
        float((m2 & d1).sum()) / max(1, int(m2.sum())),
    )


def _align_head_canvas(  # pylint: disable=too-many-locals
    full_g: np.ndarray, head_g: np.ndarray, hdx: int, hdy: int
) -> Tuple[np.ndarray, np.ndarray]:
    fh, fw = full_g.shape
    hh, hw = head_g.shape
    ch, cw = max(fh, hh + max(0, hdy)), max(fw, hw + max(0, hdx))
    full_c = np.zeros((ch, cw), dtype=np.float32)
    head_c = np.zeros((ch, cw), dtype=np.float32)
    full_c[:fh, :fw] = full_g
    hy0, hx0 = max(0, hdy), max(0, hdx)
    sy0, sx0 = max(0, -hdy), max(0, -hdx)
    rh, rw = min(hh - sy0, ch - hy0), min(hw - sx0, cw - hx0)
    if rh > 0 and rw > 0:
        head_c[hy0:hy0 + rh, hx0:hx0 + rw] = head_g[sy0:sy0 + rh, sx0:sx0 + rw]
    return full_c, head_c


def _refine_bare_offset(
    full_g: np.ndarray, head_g: np.ndarray, bare_g: np.ndarray, dx0: int, dy0: int
) -> Tuple[float, int, int]:
    """Refine a 1D-font ``(dx, dy)`` within +/-2 px against ``SuttonSignWritingLine``."""
    full_c, head_c = _align_head_canvas(full_g, head_g, 0, 0)
    best = None
    for ddy in range(-2, 3):
        for ddx in range(-2, 3):
            mae, _, _ = _compose_and_score(full_c, head_c, bare_g, dx0 + ddx, dy0 + ddy)
            score = (round(mae, 3), abs(ddx) + abs(ddy))
            if best is None or score < best[0]:
                best = (score, mae, dx0 + ddx, dy0 + ddy)
    return best[1], best[2], best[3]


def _match_bare_in_line_font(  # pylint: disable=too-many-locals
    full_sym: str, hdx: int, hdy: int, bare_syms: List[str], head_g: np.ndarray
) -> Optional[Tuple[float, float, str, int, int]]:
    """Find the best matching bare symbol and circle-relative ``(dx, dy)`` in ``SuttonSignWritingLine``."""
    full_c, head_c = _align_head_canvas(_render_line_gray(full_sym), head_g, hdx, hdy)
    res_pts = np.argwhere(np.maximum(0.0, full_c - head_c) >= 100)
    if len(res_pts) == 0:
        return None
    ry_min, rx_min = int(res_pts[:, 0].min()) - _PAD, int(res_pts[:, 1].min()) - _PAD

    best = None
    for bsym in bare_syms:
        bare_g = _render_line_gray(bsym)
        b_pts = np.argwhere(bare_g >= 100)
        if len(b_pts) == 0:
            continue
        dx0 = rx_min - (int(b_pts[:, 1].min()) - _PAD)
        dy0 = ry_min - (int(b_pts[:, 0].min()) - _PAD)
        for dy in range(dy0 - 8, dy0 + 9):
            for dx in range(dx0 - 8, dx0 + 9):
                mae, c1, c2 = _compose_and_score(full_c, head_c, bare_g, dx, dy)
                if best is None or mae < best[0]:
                    best = (mae, bsym, dx - hdx, dy - hdy, c1, c2)
    if best is None:
        return None
    return best[0], _coverage(best[4], best[5]), best[1], best[2], best[3]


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


def _extract_all_head_circles(head_g: np.ndarray) -> Dict[str, Tuple[int, int]]:
    """Locate the ``S2ff00`` face circle in every ``S2ff..S36c`` head glyph."""
    head_pts = np.argwhere(head_g >= _INK_THRESHOLD)
    hy_pts = head_pts[:, 0] - _PAD
    hx_pts = head_pts[:, 1] - _PAD
    head_vals = head_g[head_pts[:, 0], head_pts[:, 1]]
    circles: Dict[str, Tuple[int, int]] = {}

    for base in range(_FACE_MIN, _FACE_MAX + 1):
        for fill in range(6):
            for rot in range(16):
                sym = f"S{base:03x}{fill}{rot:x}"
                off = _find_head_circle(sym, hx_pts, hy_pts, head_vals)
                if off is not None:
                    circles[sym] = off
    return circles


def _same_base_bare(sym: str, all_circles: Dict[str, Tuple[int, int]]) -> List[str]:
    base_prefix, rot = sym[:4], sym[5]
    return [
        f"{base_prefix}{f}{rot}"
        for f in range(6)
        if f"{base_prefix}{f}{rot}" not in all_circles and _symbol_exists(f"{base_prefix}{f}{rot}")
    ]


def _extract_decompositions(  # pylint: disable=too-many-locals
    glyf, all_circles: Dict[str, Tuple[int, int]], head_g: np.ndarray
) -> Dict[str, List]:
    """Build ``S301..S36c`` -> ``[bare_symbol, dx, dy]`` from 1D composites plus 2D line matching."""
    head = glyf["S2ff00"]
    decompositions: Dict[str, List] = {}

    # 1. Authoritative composite pairs from SuttonSignWritingOneD.ttf, verified against Line.ttf.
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
        mae_1d, dx, dy = _refine_bare_offset(
            _render_line_gray(gname), head_g, _render_line_gray(bare_comp.glyphName), dx1d, dy1d
        )
        bare_name = bare_comp.glyphName
        # Catch swapped sibling bare fills in the 1D font (e.g. S36300/S36500).
        siblings = _same_base_bare(gname, all_circles)
        if len(siblings) >= 2:
            matched = _match_bare_in_line_font(gname, 0, 0, siblings, head_g)
            if matched is not None and matched[2] != bare_name and matched[1] >= 0.99 and matched[0] + 1.5 < mae_1d:
                bare_name, dx, dy = matched[2], matched[3], matched[4]
        decompositions[gname] = [bare_name, dx, dy]

    # 2. Fill in remaining single-bare S301..S36c heads (directional heads such as
    # S3010x..S3090x and simple-outline feature heads such as S359..S361, S36a..S36c).
    for sym, (hdx, hdy) in sorted(all_circles.items()):
        base = int(sym[1:4], 16)
        if base in _NON_COMPOSABLE_BASES or sym in decompositions:
            continue
        bare_cands = _same_base_bare(sym, all_circles)
        if not bare_cands:
            continue
        matched = _match_bare_in_line_font(sym, hdx, hdy, bare_cands, head_g)
        if matched is not None and matched[1] >= 0.94 and matched[0] <= 13.5:
            decompositions[sym] = [matched[2], matched[3], matched[4]]

    return decompositions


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
    all_circles = _extract_all_head_circles(head_g)
    decompositions = _extract_decompositions(glyf, all_circles, head_g)
    # Keep every non-decomposable head circle plus any decomposable head whose circle offset != (0, 0).
    head_circles = {
        sym: [off[0], off[1]]
        for sym, off in all_circles.items()
        if sym not in decompositions or off != (0, 0)
    }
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
        f"{len(data['head_circles'])} head_circles entries"
    )


if __name__ == "__main__":
    main()
