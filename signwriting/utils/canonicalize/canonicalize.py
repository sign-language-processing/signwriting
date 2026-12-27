"""Rewrite a single FSW sign with its symbols in a canonical order.

Symbols are sorted by ISWA category, then top-to-bottom, left-to-right and
finally by symbol key within a category. The category order (faces first,
movement last) was derived empirically from the single_signs corpus - see
README.md.

The one wrinkle is overlapping glyphs. When two symbols' inked pixels
overlap, one is drawn on top of the other - but that only matters if the
two paint a shared pixel with different colors (e.g. one symbol's opaque
white fill covering the other's line). So overlapping pairs are rendered
both ways: if the images match, the order is free and we reorder to
canonical; if they differ, the pair keeps its input order. The sort is
therefore a topological one - the canonical order is the target, with
order-sensitive overlaps as hard precedence constraints layered on top.

Finally, the sign's box is recomputed to tightly fit the symbols (the same
calculation ``signwriting_to_image`` performs when ``trust_box`` is off).
"""
import re
from typing import Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFilter

from signwriting.formats.fsw_to_swu import key2id, symbol_fill, symbol_line
from signwriting.types import SignSymbol
from signwriting.visualizer.visualize import get_font, get_symbol_size

_BOX_RE = re.compile(r"([BLMR])\d{3}x\d{3}")
_SYMBOL_RE = re.compile(r"(S[123][0-9a-f]{2}[0-5][0-9a-f])(\d{3})x(\d{3})")


_FACE_MIN, _FACE_MAX = 0x2ff, 0x36c
_HEAD_SHAPE_MAX = 0x309  # Head (S2ff), Head Rims (S300), Head Movement (S301-S306), Face Direction (S307-S309)


def _category_rank(base: int, has_circle: bool = False) -> int:
    if _FACE_MIN <= base <= _HEAD_SHAPE_MAX and has_circle:  # head / face direction / rim with circle
        return 0
    if _FACE_FEATURE_MIN <= base <= _FACE_FEATURE_MAX and has_circle:  # facial feature with face circle
        return 1
    if _FACE_MIN <= base <= _FACE_MAX:  # bare facial symbol without face circle
        return 2
    if base >= 0x36d:  # other: trunk, limbs, location, punctuation
        return 3
    if base <= 0x204:  # hands
        return 4
    if base <= 0x220:  # contact
        return 5
    return 6  # movement (0x221-0x2fe)


# A sign's center pivot, ported from @sutton-signwriting/font-ttf signNormalize:
# when a sign contains a face it is centered horizontally on the face, when it
# contains a face or trunk it is centered vertically on those, and otherwise it
# falls back to the full bounding box.
_HCENTER_MIN, _HCENTER_MAX = 0x2ff, 0x36c  # head / face
_VCENTER_MIN, _VCENTER_MAX = 0x2ff, 0x375  # head / face + trunk

# Reverse bits within each byte so PIL mode-"1" rows (MSB-first) become
# LSB-first integers where bit x corresponds to pixel column x.
_BITREV = bytes(int(f"{b:08b}"[::-1], 2) for b in range(256))

# (width, height, cat_rank, is_hcenter, is_vcenter, black_rows, white_rows, ink_rows, has_white)
_SymbolInfo = Tuple[int, int, int, bool, bool, Tuple[int, ...], Tuple[int, ...], Tuple[int, ...], bool]
_SYMBOL_CACHE: Dict[str, _SymbolInfo] = {}

# (bare_symbol, dx, dy) inside a full-head face glyph, or None if not cleanly decomposable.
_FaceDecomp = Optional[Tuple[str, int, int]]
_FACE_DECOMP_CACHE: Dict[str, _FaceDecomp] = {}
# Inverse lookup: bare_symbol -> (head_symbol, dx, dy), populated lazily for exact-placement promotion.
_BARE_TO_HEAD_CACHE: Dict[str, Optional[Tuple[str, int, int]]] = {}
# (hdx, hdy) offset of the 36x36 head circle inside a face glyph, or None if no face circle.
_HEAD_CIRCLE_CACHE: Dict[str, Optional[Tuple[int, int]]] = {}
_HEAD_GRAY: Optional[Tuple[int, int, bytes, bytes]] = None

_FACE_FEATURE_MIN, _FACE_FEATURE_MAX = 0x30a, 0x36c
_HEAD_MIN_DIM = 34
_HEAD_MAX_DIM = 40
_PROMOTE_TOLERANCE_PX = 1
_MAX_DECOMP_MAE = 12.0


def _render_line_gray(symbol: str) -> Tuple[int, int, Image.Image]:
    """Render a symbol's antialiased line glyph in grayscale ``L`` mode."""
    width, height = get_symbol_size(symbol)
    img = Image.new("L", (width, height), 0)
    ImageDraw.Draw(img).text((0, 0), symbol_line(key2id(symbol)), fill=255, font=get_font("SuttonSignWritingLine"))
    return width, height, img


def _get_head_gray() -> Tuple[int, int, bytes, bytes]:
    """Cached ``(w, h, raw_bytes, dilated_bytes)`` of ``S2ff00`` in grayscale ``L`` mode."""
    global _HEAD_GRAY  # pylint: disable=global-statement
    if _HEAD_GRAY is not None:
        return _HEAD_GRAY
    w, h, img = _render_line_gray("S2ff00")
    dil = img.filter(ImageFilter.MaxFilter(3))
    _HEAD_GRAY = (w, h, img.tobytes(), dil.tobytes())
    return _HEAD_GRAY


def _head_circle_offset(symbol: str) -> Optional[Tuple[int, int]]:  # pylint: disable=too-many-locals
    """Return ``(hdx, hdy)`` of the 36x36 face circle inside ``symbol``, or
    ``None`` when ``symbol`` is not a face-circle glyph."""
    if symbol in _HEAD_CIRCLE_CACHE:
        return _HEAD_CIRCLE_CACHE[symbol]

    base = int(symbol[1:4], 16)
    if not _FACE_MIN <= base <= _FACE_MAX:
        _HEAD_CIRCLE_CACHE[symbol] = None
        return None

    w, h = get_symbol_size(symbol)
    if w < _HEAD_MIN_DIM or h < _HEAD_MIN_DIM:
        _HEAD_CIRCLE_CACHE[symbol] = None
        return None
    if w <= _HEAD_MAX_DIM and h <= _HEAD_MAX_DIM:
        _HEAD_CIRCLE_CACHE[symbol] = (0, 0)
        return (0, 0)

    # Oversized head glyph (e.g. S301-S309 head movement / face direction with
    # arrow above the circle, S2ff2x, S36a00): locate the 36x36 circle inside it.
    _, _, full_img = _render_line_gray(symbol)
    dil_bytes = full_img.filter(ImageFilter.MaxFilter(3)).tobytes()
    hw, hh, head_bytes, _ = _get_head_gray()
    head_pts = [(x, y) for y in range(hh) for x in range(hw) if head_bytes[y * hw + x] >= 56]
    if not head_pts:
        _HEAD_CIRCLE_CACHE[symbol] = None
        return None
    best_rec = 0.0
    best_off = (0, 0)
    for dy in range(max(1, h - hh + 1)):
        for dx in range(max(1, w - hw + 1)):
            hits = sum(
                1
                for hx, hy in head_pts
                if dx + hx < w and dy + hy < h and dil_bytes[(dy + hy) * w + (dx + hx)] >= 56
            )
            rec = hits / len(head_pts)
            if rec > best_rec:
                best_rec = rec
                best_off = (dx, dy)
    res: Optional[Tuple[int, int]] = best_off if best_rec >= 0.75 else None
    _HEAD_CIRCLE_CACHE[symbol] = res
    return res


def _is_full_head_symbol(symbol: str) -> bool:
    """True for facial glyphs that include the face circle (``S2ff..S36c``)."""
    return _head_circle_offset(symbol) is not None


def _host_priority(symbol: str, is_decomposable: bool) -> Tuple[int, str]:
    """Deterministic host-head precedence when multiple heads share a circle:
    1. Structural / directional head symbols (``S2ff`` non-blank, ``S300..S309``)
    2. Non-decomposable feature heads (e.g. ``S36a00``, ``S33000``, ``S31700``)
    3. Decomposable feature heads (``S30a..S36c``), lowest symbol key first."""
    base = int(symbol[1:4], 16)
    if base <= _HEAD_SHAPE_MAX:
        return (0, symbol)
    if not is_decomposable:
        return (1, symbol)
    return (2, symbol)


def _bare_fill_for_head(base_hex: str, fill: int, rot: str) -> Optional[int]:
    """Return the bare-feature fill corresponding to a full-head ``fill`` (or None)."""
    # Bilateral bases (brows, eyes, cheeks, ears) use fills 0/1/2 for full-head
    # both/right/left and fills 3/4/5 for bare both/right/left; centered bases
    # (mouths, nose, forehead, gaze) use fill 0 for full-head and fill 1 for bare.
    w1, h1 = get_symbol_size(f"S{base_hex}1{rot}")
    if w1 >= _HEAD_MIN_DIM and h1 >= _HEAD_MIN_DIM:
        return fill + 3 if fill in (0, 1, 2) else None
    return 1 if fill == 0 else None


# pylint: disable=too-many-arguments,too-many-locals
def _verify_decomp_visual(
    full_img: Image.Image,
    full_bytes: bytes,
    bare_bytes: bytes,
    bw: int,
    bh: int,
    dx: int,
    dy: int,
) -> bool:
    """True when ``S2ff00 + bare`` at ``(dx, dy)`` preserves both pixel MAE
    and bidirectional 1-px-tolerant ink coverage against ``full_img``."""
    w, h = full_img.size
    hw, hh, head_bytes, _ = _get_head_gray()
    composed_bytes = bytearray(w * h)
    diff_sum = 0
    for y in range(h):
        row_off = y * w
        h_off = y * hw
        by = y - dy
        for x in range(w):
            hv = head_bytes[h_off + x] if (x < hw and y < hh) else 0
            bx = x - dx
            bv = bare_bytes[by * bw + bx] if (0 <= bx < bw and 0 <= by < bh) else 0
            composed = hv if hv > bv else bv
            composed_bytes[row_off + x] = composed
            diff_sum += abs(composed - full_bytes[row_off + x])
    if diff_sum / (w * h) > _MAX_DECOMP_MAE:
        return False
    full_dil = full_img.filter(ImageFilter.MaxFilter(3)).tobytes()
    comp_dil = Image.frombytes("L", (w, h), bytes(composed_bytes)).filter(ImageFilter.MaxFilter(3)).tobytes()
    full_ink = sum(1 for v in full_bytes if v >= 56)
    comp_ink = sum(1 for v in composed_bytes if v >= 56)
    if full_ink == 0 or comp_ink == 0:
        return False
    full_hit = sum(1 for v, d in zip(full_bytes, comp_dil) if v >= 56 and d >= 56)
    comp_hit = sum(1 for v, d in zip(composed_bytes, full_dil) if v >= 56 and d >= 56)
    return full_hit / full_ink >= 0.96 and comp_hit / comp_ink >= 0.96


# pylint: disable=too-many-locals
def _find_bare_offset(symbol: str, bare_sym: str) -> Optional[Tuple[int, int]]:
    """Find the visually exact ``(dx, dy)`` offset of ``bare_sym`` inside
    ``symbol`` using antialiased grayscale glyphs, returning ``None`` if
    substituting ``S2ff00 + bare_sym`` would alter the rendered visual."""
    w, h, full_img = _render_line_gray(symbol)
    bw, bh, bare_img = _render_line_gray(bare_sym)
    hw, hh, _, head_dil = _get_head_gray()
    full_bytes = full_img.tobytes()
    bare_bytes = bare_img.tobytes()

    interior = bytearray(w * h)
    int_sum = 0
    for y in range(h):
        row_off = y * w
        h_off = y * hw
        for x in range(w):
            hv = head_dil[h_off + x] if (x < hw and y < hh) else 0
            iv = full_bytes[row_off + x] if hv < 32 else 0
            interior[row_off + x] = iv
            int_sum += iv
    if int_sum == 0 or sum(bare_bytes) == 0:
        return None

    best_l1 = 1 << 60
    best_dx = 0
    best_dy = 0
    for dy in range(h - bh + 1):
        for dx in range(w - bw + 1):
            delta = 0
            for by in range(bh):
                i_off = (dy + by) * w + dx
                b_off = by * bw
                for bx in range(bw):
                    iv = interior[i_off + bx]
                    bv = bare_bytes[b_off + bx]
                    delta += abs(iv - bv) - iv
            l1 = int_sum + delta
            if l1 < best_l1:
                best_l1 = l1
                best_dx = dx
                best_dy = dy

    if not _verify_decomp_visual(full_img, full_bytes, bare_bytes, bw, bh, best_dx, best_dy):
        return None
    return (best_dx, best_dy)


def _decompose_face_symbol(symbol: str) -> _FaceDecomp:
    """Map a full-head face feature (e.g. ``S30a00``, ``S35000``) to its
    equivalent bare marker and pixel offset ``(bare_symbol, dx, dy)`` inside
    the 36x36 head box, derived directly from the 1-bit font masks.

    Returns ``None`` for blank/modified heads (``S2ffxx``), partial rims
    (``S300xx``), or rim-modifying/oversized heads (e.g. ``S36a00``, ``S33000``)
    that have no drop-in bare equivalent.
    """
    if symbol in _FACE_DECOMP_CACHE:
        return _FACE_DECOMP_CACHE[symbol]

    base_hex = symbol[1:4]
    base = int(base_hex, 16)
    fill = int(symbol[4], 16)
    rot = symbol[5]
    if not _FACE_FEATURE_MIN <= base <= _FACE_FEATURE_MAX:
        _FACE_DECOMP_CACHE[symbol] = None
        return None

    w, h = get_symbol_size(symbol)
    if not (_HEAD_MIN_DIM <= w <= _HEAD_MAX_DIM and _HEAD_MIN_DIM <= h <= _HEAD_MAX_DIM):
        _FACE_DECOMP_CACHE[symbol] = None
        return None

    bare_fill = _bare_fill_for_head(base_hex, fill, rot)
    if bare_fill is None:
        _FACE_DECOMP_CACHE[symbol] = None
        return None

    bare_sym = f"S{base_hex}{bare_fill}{rot}"
    bw, bh = get_symbol_size(bare_sym)
    is_smaller = 0 < bw <= w and 0 < bh <= h and not (bw >= _HEAD_MIN_DIM and bh >= _HEAD_MIN_DIM)
    if not is_smaller:
        _FACE_DECOMP_CACHE[symbol] = None
        return None

    offset = _find_bare_offset(symbol, bare_sym)
    result: _FaceDecomp = (bare_sym, offset[0], offset[1]) if offset is not None else None
    _FACE_DECOMP_CACHE[symbol] = result
    return result


def _bare_to_head_symbol(bare_sym: str) -> Optional[Tuple[str, int, int]]:
    """Inverse of ``_decompose_face_symbol``: given a bare facial marker, return
    ``(head_symbol, dx, dy)`` if it corresponds to a canonical full-head glyph."""
    if bare_sym in _BARE_TO_HEAD_CACHE:
        return _BARE_TO_HEAD_CACHE[bare_sym]

    base_hex = bare_sym[1:4]
    base = int(base_hex, 16)
    fill = int(bare_sym[4], 16)
    rot = bare_sym[5]
    if not _FACE_FEATURE_MIN <= base <= _FACE_FEATURE_MAX:
        _BARE_TO_HEAD_CACHE[bare_sym] = None
        return None

    bw, bh = get_symbol_size(bare_sym)
    if bw <= 0 or bh <= 0 or (bw >= _HEAD_MIN_DIM and bh >= _HEAD_MIN_DIM):
        _BARE_TO_HEAD_CACHE[bare_sym] = None
        return None

    w1, h1 = get_symbol_size(f"S{base_hex}1{rot}")
    if w1 >= _HEAD_MIN_DIM and h1 >= _HEAD_MIN_DIM:
        if fill not in (3, 4, 5):
            _BARE_TO_HEAD_CACHE[bare_sym] = None
            return None
        head_fill = fill - 3
    else:
        if fill != 1:
            _BARE_TO_HEAD_CACHE[bare_sym] = None
            return None
        head_fill = 0

    head_sym = f"S{base_hex}{head_fill}{rot}"
    decomp = _decompose_face_symbol(head_sym)
    res: Optional[Tuple[str, int, int]] = (
        (head_sym, decomp[1], decomp[2]) if (decomp and decomp[0] == bare_sym) else None
    )
    _BARE_TO_HEAD_CACHE[bare_sym] = res
    return res


def _apply_rewrites(
    matches: List[Tuple[str, int, int]],
    rewritten: Dict[int, Optional[Tuple[str, int, int]]],
) -> List[Tuple[str, int, int]]:
    out: List[Tuple[str, int, int]] = []
    for idx, item in enumerate(matches):
        if idx in rewritten:
            rep = rewritten[idx]
            if rep is not None:
                out.append(rep)
        else:
            out.append(item)
    return out


# pylint: disable=too-many-locals
def _promote_blank_heads(matches: List[Tuple[str, int, int]]) -> List[Tuple[str, int, int]]:
    """Promote a plain blank ``S2ff00`` plus a bare marker at its exact
    canonical placement into a single real full-head symbol."""
    blank_heads = [i for i, (sym, _, _) in enumerate(matches) if sym == "S2ff00"]
    if not blank_heads:
        return matches

    occupied = set()
    for sym, x, y in matches:
        if sym != "S2ff00":
            off = _head_circle_offset(sym)
            if off is not None:
                occupied.add((x + off[0], y + off[1]))
    promoted: Dict[int, Optional[Tuple[str, int, int]]] = {}
    used_bare = set()
    for bi in blank_heads:
        _, hx, hy = matches[bi]
        if (hx, hy) in occupied:
            continue
        candidates = []
        for j, (sym, bx, by) in enumerate(matches):
            if j == bi or j in used_bare:
                continue
            inv = _bare_to_head_symbol(sym)
            if inv is None:
                continue
            head_sym, dx, dy = inv
            if abs((hx + dx) - bx) <= _PROMOTE_TOLERANCE_PX and abs((hy + dy) - by) <= _PROMOTE_TOLERANCE_PX:
                candidates.append((head_sym, j))
        if candidates:
            candidates.sort()
            best_head, best_j = candidates[0]
            promoted[bi] = (best_head, hx, hy)
            promoted[best_j] = None
            used_bare.add(best_j)

    return _apply_rewrites(matches, promoted) if promoted else matches


# pylint: disable=too-many-locals,too-many-branches
def _normalize_colocated_faces(matches: List[Tuple[str, int, int]]) -> List[Tuple[str, int, int]]:
    """Normalize facial markers sharing the same head placement so each head
    carries exactly one full-head ``fill=0`` symbol followed by bare markers."""
    if len(matches) < 2:
        return matches

    # Group full-head symbols by their 36x36 face-circle anchor (allowing +/-1 px
    # tolerance for oversized S301-S309 directional glyphs whose top arrow shifts
    # the bounding box by 1 px relative to standard 36x36 heads).
    head_groups: List[Tuple[int, int, List[int]]] = []
    for idx, (sym, x, y) in enumerate(matches):
        off = _head_circle_offset(sym)
        if off is None:
            continue
        cx, cy = x + off[0], y + off[1]
        placed = False
        for gx, gy, idxs in head_groups:
            if abs(cx - gx) <= 1 and abs(cy - gy) <= 1:
                idxs.append(idx)
                placed = True
                break
        if not placed:
            head_groups.append((cx, cy, [idx]))

    rewritten: Dict[int, Optional[Tuple[str, int, int]]] = {}
    for _, _, idxs in head_groups:
        if len(idxs) < 2:
            continue
        non_blank = [i for i in idxs if matches[i][0] != "S2ff00"]
        if not non_blank:
            for i in idxs[1:]:
                rewritten[i] = None
            continue
        for i in idxs:
            if matches[i][0] == "S2ff00":
                rewritten[i] = None
        if len(non_blank) == 1:
            continue

        decomps = {i: _decompose_face_symbol(matches[i][0]) for i in non_blank}
        host = min(non_blank, key=lambda i, d=decomps: _host_priority(matches[i][0], d[i] is not None))
        host_sym, host_x, host_y = matches[host]
        host_off = _head_circle_offset(host_sym) or (0, 0)
        hx, hy = host_x + host_off[0], host_y + host_off[1]
        for i in non_blank:
            if i == host:
                continue
            dec = decomps[i]
            if dec is not None:
                bare_sym, dx, dy = dec
                rewritten[i] = (bare_sym, hx + dx, hy + dy)

    if rewritten:
        matches = _apply_rewrites(matches, rewritten)
    return _promote_blank_heads(matches)


def _bitmap_rows(image: Image.Image, width: int, height: int) -> Tuple[int, ...]:
    if width <= 0 or height <= 0:
        return ()
    stride = (width + 7) // 8
    raw = image.tobytes().translate(_BITREV)
    return tuple(
        int.from_bytes(raw[y * stride:(y + 1) * stride], "little")
        for y in range(height)
    )


def _load_symbol(symbol: str) -> _SymbolInfo:
    """Compute and cache dimensions, category metadata, and 1-bit row-packed
    masks for a symbol rendered at the origin."""
    width, height = get_symbol_size(symbol)
    base = int(symbol[1:4], 16)
    cat_rank = _category_rank(base, _is_full_head_symbol(symbol))
    is_hcenter = _HCENTER_MIN <= base <= _HCENTER_MAX
    is_vcenter = _VCENTER_MIN <= base <= _VCENTER_MAX

    symbol_id = key2id(symbol)
    fill_img = Image.new("1", (width, height), 0)
    ImageDraw.Draw(fill_img).text((0, 0), symbol_fill(symbol_id), fill=1, font=get_font("SuttonSignWritingFill"))
    fill_rows = _bitmap_rows(fill_img, width, height)

    line_img = Image.new("1", (width, height), 0)
    ImageDraw.Draw(line_img).text((0, 0), symbol_line(symbol_id), fill=1, font=get_font("SuttonSignWritingLine"))
    black_rows = _bitmap_rows(line_img, width, height)

    white_rows = tuple(f & ~b for f, b in zip(fill_rows, black_rows))
    ink_rows = tuple(f | b for f, b in zip(fill_rows, black_rows))
    info: _SymbolInfo = (
        width, height, cat_rank, is_hcenter, is_vcenter,
        black_rows, white_rows, ink_rows, any(white_rows),
    )
    _SYMBOL_CACHE[symbol] = info
    return info


def _get_symbol_info(symbol: str) -> _SymbolInfo:
    info = _SYMBOL_CACHE.get(symbol)
    if info is None:
        return _load_symbol(symbol)
    return info


def _symbols_share_ink(a: SignSymbol, b: SignSymbol) -> bool:  # pylint: disable=too-many-locals
    """True if two positioned symbols share an inked pixel (a real glyph
    overlap, not merely intersecting bounding boxes)."""
    (ax, ay), (bx, by) = a["position"], b["position"]
    aw, ah, _, _, _, _, _, a_ink, _ = _get_symbol_info(a["symbol"])
    bw, bh, _, _, _, _, _, b_ink, _ = _get_symbol_info(b["symbol"])

    if ax >= bx + bw or bx >= ax + aw or ay >= by + bh or by >= ay + ah:
        return False

    top = ay if ay > by else by
    bottom = (ay + ah) if (ay + ah) < (by + bh) else (by + bh)
    dx = bx - ax
    if dx >= 0:
        for y in range(top, bottom):
            if a_ink[y - ay] & (b_ink[y - by] << dx):
                return True
    else:
        shift = -dx
        for y in range(top, bottom):
            if (a_ink[y - ay] << shift) & b_ink[y - by]:
                return True
    return False


# pylint: disable=too-many-arguments,too-many-locals
def _glyphs_order_matters(
    ax: int, ay: int, ag: _SymbolInfo,
    bx: int, by: int, bg: _SymbolInfo,
) -> bool:
    if not (ag[8] or bg[8]):
        return False
    aw, ah, _, _, _, a_black, a_white, _, _ = ag
    bw, bh, _, _, _, b_black, b_white, _, _ = bg
    if ax >= bx + bw or bx >= ax + aw or ay >= by + bh or by >= ay + ah:
        return False

    top = ay if ay > by else by
    bottom = (ay + ah) if (ay + ah) < (by + bh) else (by + bh)
    dx = bx - ax
    if dx >= 0:
        for y in range(top, bottom):
            ya = y - ay
            yb = y - by
            if (a_white[ya] & (b_black[yb] << dx)) or (a_black[ya] & (b_white[yb] << dx)):
                return True
    else:
        shift = -dx
        for y in range(top, bottom):
            ya = y - ay
            yb = y - by
            if ((a_white[ya] << shift) & b_black[yb]) or ((a_black[ya] << shift) & b_white[yb]):
                return True
    return False


def _order_matters(a: SignSymbol, b: SignSymbol) -> bool:
    """True if the draw order of two symbols affects the rendered image.

    In 1-bit rendering each symbol paints only opaque black (line) and opaque
    white (fill not covered by its own line). Swapping draw order changes a
    pixel if and only if one symbol paints white where the other paints black.
    """
    (ax, ay), (bx, by) = a["position"], b["position"]
    return _glyphs_order_matters(ax, ay, _get_symbol_info(a["symbol"]), bx, by, _get_symbol_info(b["symbol"]))


def _toposort_items(items, successors, indegree):
    n = len(items)
    keys = [(items[i][0], items[i][1], items[i][2], items[i][3], i) for i in range(n)]
    placed = [False] * n
    ordered = []
    for _ in range(n):
        chosen = -1
        chosen_key = None
        for i in range(n):
            if not placed[i] and indegree[i] == 0:
                k = keys[i]
                if chosen == -1 or k < chosen_key:
                    chosen = i
                    chosen_key = k
        placed[chosen] = True
        ordered.append(items[chosen])
        for j in successors[chosen]:
            indegree[j] -= 1
    return ordered


def _format_clamped(box_symbol: str, box_x: int, box_y: int, items, offset_x: int, offset_y: int) -> str:
    """Out-of-range fallback: clamp every coordinate to [250, 749] like sign_to_fsw."""
    bx = 250 if box_x < 250 else (749 if box_x > 749 else box_x)
    by = 250 if box_y < 250 else (749 if box_y > 749 else box_y)
    parts = [f"{box_symbol}{bx}x{by}"]
    for _, y, x, sym, _, _, _ in items:
        sx = x - offset_x
        sy = y - offset_y
        sx = 250 if sx < 250 else (749 if sx > 749 else sx)
        sy = 250 if sy < 250 else (749 if sy > 749 else sy)
        parts.append(f"{sym}{sx}x{sy}")
    return "".join(parts)


# pylint: disable=too-many-locals,too-many-branches,too-many-statements,too-many-nested-blocks
# pylint: disable=consider-using-min-builtin,consider-using-max-builtin
def _canonicalize_sign(fsw: str) -> str:
    raw_matches = _SYMBOL_RE.findall(fsw)
    if not raw_matches:
        return fsw

    if len(fsw) >= 8 and fsw[0] in "MLRB" and fsw[4] == "x" and fsw[1:4].isdecimal() and fsw[5:8].isdecimal():
        box_symbol = fsw[0]
    else:
        box_match = _BOX_RE.search(fsw)
        box_symbol = box_match.group(1) if box_match is not None else "M"

    matches = _normalize_colocated_faces([(sym, int(sx_s), int(sy_s)) for sym, sx_s, sy_s in raw_matches])

    cache_get = _SYMBOL_CACHE.get
    n = len(matches)

    # Single pass: look up cached glyph metadata and compute full + face/trunk
    # bounding boxes simultaneously.
    left = 10000
    top = 10000
    right = 0
    bottom = 0
    face_left = 10000
    face_right = -1
    body_top = 10000
    body_bottom = -1
    any_white = False

    items = []
    append_item = items.append
    for sym, x, y in matches:
        info = cache_get(sym)
        if info is None:
            info = _load_symbol(sym)
        r = x + info[0]
        b = y + info[1]
        if x < left:
            left = x
        if y < top:
            top = y
        if r > right:
            right = r
        if b > bottom:
            bottom = b
        if info[3]:  # face (horizontal center pivot)
            if x < face_left:
                face_left = x
            if r > face_right:
                face_right = r
        if info[4]:  # face + trunk (vertical center pivot)
            if y < body_top:
                body_top = y
            if b > body_bottom:
                body_bottom = b
        if info[8]:
            any_white = True
        append_item((info[2], y, x, sym, r, b, info))

    if n > 1:
        successors = None
        indegree = None
        if any_white:
            # Symbols whose draw order is visible must keep their input order:
            # edge i -> j whenever i precedes j in the input and swapping them
            # would change the image. Edges only ever point forward, so acyclic.
            for i in range(n - 1):
                _, ayi, axi, _, ari, abi, gi = items[i]
                a_has_white = gi[8]
                for j in range(i + 1, n):
                    tj = items[j]
                    if axi < tj[4] and tj[2] < ari and ayi < tj[5] and tj[1] < abi:
                        if (a_has_white or tj[6][8]) and _glyphs_order_matters(axi, ayi, gi, tj[2], tj[1], tj[6]):
                            if successors is None:
                                successors = [[] for _ in range(n)]
                                indegree = [0] * n
                            successors[i].append(j)
                            indegree[j] += 1

        if successors is None:
            items.sort()
        else:
            items = _toposort_items(items, successors, indegree)

    if face_right >= 0:
        cx_left, cx_right = face_left, face_right
    else:
        cx_left, cx_right = left, right
    if body_bottom >= 0:
        cy_top, cy_bottom = body_top, body_bottom
    else:
        cy_top, cy_bottom = top, bottom

    offset_x = ((cx_left + cx_right) >> 1) - 500
    offset_y = ((cy_top + cy_bottom) >> 1) - 500

    box_x = right - offset_x
    box_y = bottom - offset_y

    # Check if all shifted coordinates stay in [250, 750] (matches sign_to_fsw).
    min_x = left - offset_x
    min_y = top - offset_y
    if min_x >= 250 and min_y >= 250 and box_x <= 750 and box_y <= 750:
        return f"{box_symbol}{box_x}x{box_y}" + "".join(
            [f"{sym}{x - offset_x}x{y - offset_y}" for _, y, x, sym, _, _, _ in items]
        )

    return _format_clamped(box_symbol, box_x, box_y, items, offset_x, offset_y)


def canonicalize(fsw: str) -> str:
    """Rewrite each FSW sign with its symbols in canonical order, centered, with
    a tight box.

    Symbols are ordered by category (faces, other, hands, contact, movement)
    and within a category top-to-bottom, then left-to-right, then by symbol
    key (which orders symbols stacked on one point); overlapping symbols
    keep their original relative order so the rendered image is unchanged. Each
    sign is then centered on (500, 500) - on its face/trunk when present,
    otherwise on its bounding box - and the box recomputed to fit tightly.

    ``fsw`` may hold multiple whitespace-separated signs; each is canonicalized
    independently (``fsw_to_sign`` greedily absorbs every symbol into the first
    box, so treating the whole string as one sign would merge them).

    ``fsw`` must be ASCII Formal SignWriting. For SWU input, convert with
    ``signwriting.formats.swu_to_fsw.swu2fsw`` first.
    """
    if not fsw.isascii():
        raise ValueError("canonicalize expects ASCII FSW; convert SWU input via swu2fsw first")

    signs = fsw.split()
    if not signs:
        return ""
    if len(signs) == 1:
        return _canonicalize_sign(signs[0])
    return " ".join(_canonicalize_sign(sign) for sign in signs)
