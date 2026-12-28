"""Build ``rust/signwriting/src/face_data.rs`` from ``SuttonSignWritingOneD.ttf`` and ``SuttonSignWritingLine.ttf``.

Combines:
1. Composite glyph pairs from ``sign-language-processing/signwriting-fonts``
   (``fonts/SuttonSignWritingOneD.ttf``), aligned to this package's bundled
   ``SuttonSignWritingLine.ttf`` (and verified against sibling bare fills so
   swapped 1D composites such as ``S36300``/``S36500`` use the matching bare glyph).
2. Same-base, same-rotation visual matching against ``SuttonSignWritingLine.ttf``
   for remaining single-bare full-head symbols (directional heads ``S3010x..S3090x``
   and simple-outline feature heads such as ``S359..S35d``, ``S35f..S361``,
   ``S33100``, ``S36a00..S36c00``).

Generated static tables in ``rust/signwriting/src/face_data.rs``:
- ``DECOMPOSITIONS``: ``(full_head_sym, (bare_sym, dx, dy))`` with ``(dx, dy)``
  relative to the 36x36 face-circle anchor.
- ``HEAD_CIRCLE_OFFSETS``: ``(sym, (hdx, hdy))`` for every face-circle glyph in
  ``S2ff..S36c`` (excluding bare ~36x36 glyphs such as ``S36b10``).
- ``BARE_TO_HEADS``: reverse map for blank-head (``S2ff00``) promotion.

Usage:
    python -m signwriting.utils.canonicalize.build_face_decompositions \\
        --font-1d /path/to/SuttonSignWritingOneD.ttf
"""
import argparse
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
DEFAULT_OUTPUT = Path(__file__).resolve().parents[3] / "rust" / "signwriting" / "src" / "face_data.rs"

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


_RUST_LOOKUP_TAIL = """
use std::sync::OnceLock;

const FACE_BASE_MIN: u32 = 0x2ff;
const FACE_BASE_MAX: u32 = 0x36c;
const FACE_GLYPH_MIN: usize = ((FACE_BASE_MIN - 0x100) as usize) * 96; // 49,056
const FACE_SLOTS: usize = ((FACE_BASE_MAX - FACE_BASE_MIN + 1) as usize) * 96; // 110 * 96 = 10,560

#[inline]
fn face_slot(key: &[u8; 6]) -> Option<usize> {
    let hex = |b: u8| match b {
        b'0'..=b'9' => Some(u32::from(b - b'0')),
        b'a'..=b'f' => Some(u32::from(b - b'a' + 10)),
        _ => None,
    };
    if key[1] == b'3' {
        if !(matches!(key[2], b'0'..=b'5') || (key[2] == b'6' && key[3] <= b'c')) {
            return None;
        }
    } else if !(key[1] == b'2' && key[2] == b'f' && key[3] == b'f') {
        return None;
    }
    let base = (hex(key[1])? << 8) | (hex(key[2])? << 4) | hex(key[3])?;
    let fill = hex(key[4])?;
    let rot = hex(key[5])?;
    Some(((base - FACE_BASE_MIN) * 96 + fill * 16 + rot) as usize)
}

#[inline(always)]
fn face_slot_from_glyph(glyph: usize) -> Option<usize> {
    let slot = glyph.wrapping_sub(FACE_GLYPH_MIN);
    (slot < FACE_SLOTS).then_some(slot)
}

struct FaceTables {
    /// `u16::MAX` sentinel = absent; else index into `HEAD_CIRCLE_OFFSETS`.
    head_idx: Vec<u16>,
    /// `u16::MAX` sentinel = absent; else index into `DECOMPOSITIONS`.
    decomp_idx: Vec<u16>,
    /// `u16::MAX` sentinel = absent; else index into `BARE_TO_HEADS`.
    bare_idx: Vec<u16>,
}

fn tables() -> &'static FaceTables {
    static T: OnceLock<FaceTables> = OnceLock::new();
    T.get_or_init(|| {
        let mut head_idx = vec![u16::MAX; FACE_SLOTS];
        for (i, (k, _)) in HEAD_CIRCLE_OFFSETS.iter().enumerate() {
            head_idx[face_slot(k).unwrap()] = i as u16;
        }
        let mut decomp_idx = vec![u16::MAX; FACE_SLOTS];
        for (i, (k, _)) in DECOMPOSITIONS.iter().enumerate() {
            decomp_idx[face_slot(k).unwrap()] = i as u16;
        }
        let mut bare_idx = vec![u16::MAX; FACE_SLOTS];
        for (i, (k, _)) in BARE_TO_HEADS.iter().enumerate() {
            bare_idx[face_slot(k).unwrap()] = i as u16;
        }
        FaceTables { head_idx, decomp_idx, bare_idx }
    })
}

#[inline]
pub fn decomposition(key: &[u8; 6]) -> Option<PlacedOffset> {
    let slot = face_slot(key)?;
    let idx = tables().decomp_idx[slot];
    (idx != u16::MAX).then(|| DECOMPOSITIONS[usize::from(idx)].1)
}

#[inline]
pub fn decomposition_by_glyph(glyph: usize) -> Option<PlacedOffset> {
    let slot = face_slot_from_glyph(glyph)?;
    let idx = tables().decomp_idx[slot];
    (idx != u16::MAX).then(|| DECOMPOSITIONS[usize::from(idx)].1)
}

#[inline]
pub fn head_circle_offset(key: &[u8; 6]) -> Option<(i32, i32)> {
    let slot = face_slot(key)?;
    let idx = tables().head_idx[slot];
    (idx != u16::MAX).then(|| HEAD_CIRCLE_OFFSETS[usize::from(idx)].1)
}

#[inline]
pub fn head_circle_offset_by_glyph(glyph: usize) -> Option<(i32, i32)> {
    let slot = face_slot_from_glyph(glyph)?;
    let idx = tables().head_idx[slot];
    (idx != u16::MAX).then(|| HEAD_CIRCLE_OFFSETS[usize::from(idx)].1)
}

#[inline]
pub fn bare_to_heads(key: &[u8; 6]) -> &'static [PlacedOffset] {
    let Some(slot) = face_slot(key) else {
        return &[];
    };
    let idx = tables().bare_idx[slot];
    if idx == u16::MAX { &[] } else { BARE_TO_HEADS[usize::from(idx)].1 }
}

#[inline]
pub fn bare_to_heads_by_glyph(glyph: usize) -> &'static [PlacedOffset] {
    let Some(slot) = face_slot_from_glyph(glyph) else {
        return &[];
    };
    let idx = tables().bare_idx[slot];
    if idx == u16::MAX { &[] } else { BARE_TO_HEADS[usize::from(idx)].1 }
}
""".lstrip("\n")


def _format_rust(decompositions: Dict[str, List], head_circles: Dict[str, Tuple[int, int]]) -> str:
    """Format the static face composition tables as ``rust/signwriting/src/face_data.rs``."""
    bare_to_heads: Dict[str, List[Tuple[str, int, int]]] = {}
    for head_sym, (bare_sym, dx, dy) in sorted(decompositions.items()):
        bare_to_heads.setdefault(bare_sym, []).append((head_sym, int(dx), int(dy)))

    lines = [
        "//! Precomputed face composition tables generated by",
        "//! `python -m signwriting.utils.canonicalize.build_face_decompositions`.",
        "",
        "pub type SymKey = [u8; 6];",
        "pub type PlacedOffset = (SymKey, i32, i32);",
        "",
        "pub const DECOMPOSITIONS: &[(SymKey, PlacedOffset)] = &[",
    ]
    for sym, (bare, dx, dy) in sorted(decompositions.items()):
        lines.append(f'    (*b"{sym}", (*b"{bare}", {int(dx)}, {int(dy)})),')
    lines.extend(["];", "", "pub const HEAD_CIRCLE_OFFSETS: &[([u8; 6], (i32, i32))] = &["])
    for sym, (dx, dy) in sorted(head_circles.items()):
        lines.append(f'    (*b"{sym}", ({int(dx)}, {int(dy)})),')
    lines.extend(["];", "", "pub const BARE_TO_HEADS: &[(SymKey, &[PlacedOffset])] = &["])
    for bare, heads in sorted(bare_to_heads.items()):
        items = ", ".join(f'(*b"{h}", {dx}, {dy})' for h, dx, dy in heads)
        lines.append(f'    (*b"{bare}", &[{items}]),')
    lines.extend(["];", "", _RUST_LOOKUP_TAIL])
    return "\n".join(lines)


def build_face_decompositions(font_1d_path: Path, output_path: Path = DEFAULT_OUTPUT) -> dict:
    glyf = TTFont(str(font_1d_path))["glyf"]
    head_g = _render_line_gray("S2ff00")
    all_circles = _extract_all_head_circles(head_g)
    decompositions = _extract_decompositions(glyf, all_circles, head_g)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(_format_rust(decompositions, all_circles), encoding="utf-8")
    return {"decompositions": decompositions, "head_circles": all_circles}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--font-1d", type=Path, help="Local path to SuttonSignWritingOneD.ttf")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="Output Rust source path")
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
