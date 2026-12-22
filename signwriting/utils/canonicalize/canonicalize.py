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
from typing import Dict, Tuple

from PIL import Image, ImageDraw

from signwriting.formats.fsw_to_swu import key2id, symbol_fill, symbol_line
from signwriting.types import SignSymbol
from signwriting.visualizer.visualize import get_font, get_symbol_size

_BOX_RE = re.compile(r"([BLMR])\d{3}x\d{3}")
_SYMBOL_RE = re.compile(r"(S[123][0-9a-f]{2}[0-5][0-9a-f])(\d{3})x(\d{3})")


def _category_rank(base: int) -> int:
    if 0x2ff <= base <= 0x36c:  # faces
        return 0
    if base >= 0x36d:  # other: head, trunk, limbs, location, punctuation
        return 1
    if base <= 0x204:  # hands
        return 2
    if base <= 0x220:  # contact
        return 3
    return 4  # movement (0x221-0x2fe)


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
    cat_rank = _category_rank(base)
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
    matches = _SYMBOL_RE.findall(fsw)
    if not matches:
        return fsw

    if len(fsw) >= 8 and fsw[0] in "MLRB" and fsw[4] == "x" and fsw[1:4].isdecimal() and fsw[5:8].isdecimal():
        box_symbol = fsw[0]
    else:
        box_match = _BOX_RE.search(fsw)
        box_symbol = box_match.group(1) if box_match is not None else "M"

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
    for sym, sx_s, sy_s in matches:
        x = int(sx_s)
        y = int(sy_s)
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
