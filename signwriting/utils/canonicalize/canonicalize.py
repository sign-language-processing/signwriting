"""Rewrite a single FSW sign with its symbols in a canonical order.

Before sorting, co-located facial markers sharing the same face circle are
unified into one full-head symbol plus bare feature overlays (and a standalone
blank ``S2ff00`` with a bare feature at its canonical placement is promoted to
that full-head symbol). Symbols are then sorted by ISWA category (faces, other,
hands, contact, movement), then top-to-bottom, left-to-right, and finally by
symbol key within a category. Within faces, symbols are grouped per head (by
face-circle anchor) so each head's circle and all of its bare feature markers
finish before the next head begins.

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
import json
from pathlib import Path
import re
from typing import Dict, List, Optional, Tuple

from PIL import Image, ImageDraw

from signwriting.formats.fsw_to_swu import key2id, symbol_fill, symbol_line
from signwriting.types import SignSymbol
from signwriting.visualizer.visualize import get_font, get_symbol_size

_BOX_RE = re.compile(r"([BLMR])\d{3}x\d{3}")
_SYMBOL_RE = re.compile(r"(S[123][0-9a-f]{2}[0-5][0-9a-f])(\d{3})x(\d{3})")

_FACE_MIN, _FACE_MAX = 0x2ff, 0x36c
_HEAD_SHAPE_MAX = 0x309  # Head (S2ff), Head Rims (S300), Head Movement (S301-S306), Face Direction (S307-S309)
_PROMOTE_TOLERANCE_PX = 1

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
_Provenance = List[Optional[Tuple[Tuple[str, int, int], ...]]]
_SYMBOL_CACHE: Dict[str, _SymbolInfo] = {}

# Precomputed face composition table built via build_face_decompositions.py.
# _HEAD_CIRCLE_OFFSET is the authoritative set of all face-circle glyphs in
# S2ff..S36c and maps each to the (hdx, hdy) offset of its 36x36 circle.
_FACE_DATA = json.loads(Path(__file__).with_name("face_decompositions.json").read_text(encoding="utf-8"))
_FACE_DECOMPOSITIONS: Dict[str, Tuple[str, int, int]] = {
    sym: (bare, int(dx), int(dy)) for sym, (bare, dx, dy) in _FACE_DATA["decompositions"].items()
}
_HEAD_CIRCLE_OFFSET: Dict[str, Tuple[int, int]] = {sym: (0, 0) for sym in _FACE_DECOMPOSITIONS}
_HEAD_CIRCLE_OFFSET.update({
    sym: (int(dx), int(dy)) for sym, (dx, dy) in _FACE_DATA["head_circles"].items()
})
_BARE_TO_HEADS: Dict[str, List[Tuple[str, int, int]]] = {}
for _head_sym, (_bare_sym, _dx, _dy) in sorted(_FACE_DECOMPOSITIONS.items()):
    _BARE_TO_HEADS.setdefault(_bare_sym, []).append((_head_sym, _dx, _dy))


def _is_full_head_symbol(symbol: str) -> bool:
    """True for facial glyphs that include the ``S2ff00`` face circle."""
    return symbol in _HEAD_CIRCLE_OFFSET


def _category_rank(base: int) -> int:
    if _FACE_MIN <= base <= _FACE_MAX:  # faces
        return 0
    if base >= 0x36d:  # other: trunk, limbs, location, punctuation
        return 1
    if base <= 0x204:  # hands
        return 2
    if base <= 0x220:  # contact
        return 3
    return 4  # movement (0x221-0x2fe)


def _host_priority(symbol: str) -> Tuple[int, str]:
    """Deterministic host-head precedence when multiple heads share a circle:
    1. Non-decomposable full heads (``S2ff`` non-blank, ``S300`` rims, tilted/open-top
       ``S301..S303``, ``S306``, ``S31700``, ``S32a00``, ``S33000``, ``S35e``, etc.)
    2. Decomposable structural/directional heads (``S3010x..S3090x``)
    3. Decomposable feature heads (``S30a..S36c``), lowest symbol key first."""
    if symbol not in _FACE_DECOMPOSITIONS:
        return (0, symbol)
    if int(symbol[1:4], 16) <= _HEAD_SHAPE_MAX:
        return (1, symbol)
    return (2, symbol)


def _apply_rewrites(
    matches: List[Tuple[str, int, int]],
    rewritten: Dict[int, Optional[Tuple[str, int, int]]],
    provenance: _Provenance,
    rewritten_prov: Dict[int, Tuple[Tuple[str, int, int], ...]],
) -> Tuple[List[Tuple[str, int, int]], _Provenance]:
    out: List[Tuple[str, int, int]] = []
    out_prov: _Provenance = []
    for idx, item in enumerate(matches):
        if idx in rewritten:
            rep = rewritten[idx]
            if rep is not None:
                out.append(rep)
                out_prov.append(rewritten_prov[idx])
        else:
            out.append(item)
            out_prov.append(provenance[idx])
    return out, out_prov


def _promotion_slot(matches: List[Tuple[str, int, int]], bi: int, j: int) -> Optional[int]:
    """Choose the index (``bi`` or ``j``) for promoting ``S2ff00`` + bare
    marker without crossing any intervening z-order constraint, or ``None`` if
    an intervening symbol is constrained against both."""
    lo, hi = (bi, j) if bi < j else (j, bi)
    if hi - lo <= 1:
        return bi
    blank = matches[bi]
    bare = matches[j]
    blank_info = _get_symbol_info("S2ff00")
    bare_info = _get_symbol_info(bare[0])
    blank_blocked = False
    bare_blocked = False
    for k in matches[lo + 1:hi]:
        kinfo = _get_symbol_info(k[0])
        blank_blocked = blank_blocked or _glyphs_order_matters(blank[1], blank[2], blank_info, k[1], k[2], kinfo)
        bare_blocked = bare_blocked or _glyphs_order_matters(bare[1], bare[2], bare_info, k[1], k[2], kinfo)
        if blank_blocked and bare_blocked:
            return None
    return j if bare_blocked else bi


def _promote_blank_heads(  # pylint: disable=too-many-locals
    matches: List[Tuple[str, int, int]],
    provenance: Optional[_Provenance],
) -> Tuple[List[Tuple[str, int, int]], Optional[_Provenance]]:
    """Promote a standalone ``S2ff00`` plus a bare marker at its canonical
    placement into a single full-head symbol."""
    blank_heads = sorted(
        ((hy, hx, bi) for bi, (sym, hx, hy) in enumerate(matches) if sym == "S2ff00")
    )
    promoted: Dict[int, Optional[Tuple[str, int, int]]] = {}
    promoted_prov: Dict[int, Tuple[Tuple[str, int, int], ...]] = {}
    used_bare = set()
    for hy, hx, bi in blank_heads:
        best: Optional[Tuple[str, int, int, int, int]] = None
        for j, (bsym, bx, by) in enumerate(matches):
            if j == bi or j in used_bare:
                continue
            for head_sym, dx, dy in _BARE_TO_HEADS.get(bsym, ()):
                if abs((hx + dx) - bx) <= _PROMOTE_TOLERANCE_PX and abs((hy + dy) - by) <= _PROMOTE_TOLERANCE_PX:
                    slot = _promotion_slot(matches, bi, j)
                    if slot is not None and (best is None or (head_sym, by, bx, j, slot) < best):
                        best = (head_sym, by, bx, j, slot)
                    break
        if best is not None:
            head_sym, _, _, j, slot = best
            other = j if slot == bi else bi
            hdx, hdy = _HEAD_CIRCLE_OFFSET[head_sym]
            promoted[slot] = (head_sym, hx - hdx, hy - hdy)
            promoted[other] = None
            pi = provenance[bi] if (provenance is not None and provenance[bi] is not None) else (matches[bi],)
            pj = provenance[j] if (provenance is not None and provenance[j] is not None) else (matches[j],)
            promoted_prov[slot] = pi + pj
            used_bare.add(j)

    if not promoted:
        return matches, provenance
    base_prov: _Provenance = provenance if provenance is not None else [None] * len(matches)
    return _apply_rewrites(matches, promoted, base_prov, promoted_prov)


def _anchor_components(nodes, x_idx: int, y_idx: int, min_size: int = 1):
    """Group positioned tuples into connected components under +/-1 px
    Chebyshev distance so grouping is permutation-invariant and idempotent."""
    m = len(nodes)
    visited = [False] * m
    components = []
    for start in range(m):
        if visited[start]:
            continue
        comp = []
        stack = [start]
        visited[start] = True
        while stack:
            u = stack.pop()
            comp.append(nodes[u])
            ux, uy = nodes[u][x_idx], nodes[u][y_idx]
            for v in range(m):
                if not visited[v] and abs(ux - nodes[v][x_idx]) <= 1 and abs(uy - nodes[v][y_idx]) <= 1:
                    visited[v] = True
                    stack.append(v)
        if len(comp) >= min_size:
            components.append(comp)
    return components


def _rewrite_head_group(
    comp: List[Tuple[int, str, int, int, int, int]],
    rewritten: Dict[int, Optional[Tuple[str, int, int]]],
) -> None:
    non_blank = [h for h in comp if h[1] != "S2ff00"]
    if not non_blank:
        keep_idx = min(comp, key=lambda h: (h[3], h[2], h[0]))[0]
        for h in comp:
            if h[0] != keep_idx:
                rewritten[h[0]] = None
        return

    for h in comp:
        if h[1] == "S2ff00":
            rewritten[h[0]] = None
    if len(non_blank) == 1:
        return

    host = min(non_blank, key=lambda h: (_host_priority(h[1]), h[3], h[2]))
    hx, hy = host[4], host[5]
    seen_syms = {host[1]}
    for idx, sym, _, _, _, _ in sorted(non_blank, key=lambda h: (h[1], h[3], h[2])):
        if idx == host[0]:
            continue
        if sym in seen_syms:
            rewritten[idx] = None
            continue
        seen_syms.add(sym)
        dec = _FACE_DECOMPOSITIONS.get(sym)
        if dec is not None:
            rewritten[idx] = (dec[0], hx + dec[1], hy + dec[2])


def _normalize_colocated_faces(
    matches: List[Tuple[str, int, int]],
) -> Tuple[List[Tuple[str, int, int]], Optional[_Provenance]]:
    """Normalize facial markers sharing the same head placement so each head
    carries one full-head symbol followed by bare feature overlays."""
    if len(matches) < 2:
        return matches, None

    heads: List[Tuple[int, str, int, int, int, int]] = []
    has_blank = False
    head_offset_get = _HEAD_CIRCLE_OFFSET.get
    for idx, (sym, x, y) in enumerate(matches):
        off = head_offset_get(sym)
        if off is not None:
            heads.append((idx, sym, x, y, x + off[0], y + off[1]))
            if sym == "S2ff00":
                has_blank = True

    if len(heads) < 2 and not has_blank:
        return matches, None

    rewritten: Dict[int, Optional[Tuple[str, int, int]]] = {}
    if len(heads) >= 2:
        for comp in _anchor_components(heads, 4, 5, min_size=2):
            _rewrite_head_group(comp, rewritten)

    provenance: Optional[_Provenance] = None
    if rewritten:
        rewritten_prov = {idx: (matches[idx],) for idx, rep in rewritten.items() if rep is not None}
        matches, provenance = _apply_rewrites(matches, rewritten, [None] * len(matches), rewritten_prov)
    return _promote_blank_heads(matches, provenance) if has_blank else (matches, provenance)


def _bitmap_rows(image: Image.Image, width: int, height: int) -> Tuple[int, ...]:
    if width <= 0 or height <= 0:
        return ()
    stride = (width + 7) // 8
    raw = image.tobytes().translate(_BITREV)
    return tuple(
        int.from_bytes(raw[y * stride:(y + 1) * stride], "little")
        for y in range(height)
    )


def _nearest_head_anchor(anchors: List[Tuple[int, int, int, int]], b2x: int, b2y: int) -> Tuple[int, int]:
    """Return ``(cy, cx)`` of the head anchor whose center is closest to ``(b2x, b2y)``."""
    best = min(anchors, key=lambda a: ((b2x - a[2]) ** 2 + (b2y - a[3]) ** 2, a[0], a[1]))
    return best[0], best[1]


def _collect_head_anchors(
    items,
) -> Tuple[List[Tuple[int, int, int, int]], Dict[int, Tuple[int, int, int]]]:
    """Extract canonical face-circle anchors (merging co-located non-decomposable
    heads within +/-1 px) and map each head item index to ``(cy, cx, sub_rank)``."""
    raw_heads = []
    for idx, item in enumerate(items):
        if item[0] != 0:
            continue
        sym, x, y = item[3], item[2], item[1]
        off = _HEAD_CIRCLE_OFFSET.get(sym)
        if off is not None:
            raw_heads.append((idx, y + off[1], x + off[0], 2 * (x + off[0]) + 36, 2 * (y + off[1]) + 36))
        elif sym.startswith("S2ff"):  # open-top S2ff1x sequential heads
            raw_heads.append((idx, y, x, 2 * x + item[6][0], 2 * y + item[6][1]))

    anchors: List[Tuple[int, int, int, int]] = []
    idx_to_group: Dict[int, Tuple[int, int, int]] = {}
    for comp in _anchor_components(raw_heads, 2, 1):
        rep = min(comp, key=lambda h: (h[1], h[2]))
        anchors.append((rep[1], rep[2], rep[3], rep[4]))
        for h in comp:
            sub = 0 if int(items[h[0]][3][1:4], 16) <= _HEAD_SHAPE_MAX else 1
            idx_to_group[h[0]] = (rep[1], rep[2], sub)
    return anchors, idx_to_group


def _face_sort_keys(items):
    """Build per-item sort keys that group bare facial markers with their
    nearest head so each head finishes (circle first, then its bare markers)
    before the next head begins."""
    anchors, idx_to_group = _collect_head_anchors(items)
    if not anchors:
        return None

    keys = []
    for idx, (cat, y, x, sym, _, _, info) in enumerate(items):
        if cat == 0:
            grp = idx_to_group.get(idx)
            if grp is None:
                gy, gx = _nearest_head_anchor(anchors, 2 * x + info[0], 2 * y + info[1])
                grp = (gy, gx, 2)
            keys.append((0, grp[0], grp[1], grp[2], y, x, sym))
        else:
            keys.append((cat, y, x, 0, y, x, sym))
    return keys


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


def _raw_pair_order_matters(
    item_i,
    prov_i: Optional[Tuple[Tuple[str, int, int], ...]],
    item_j,
    prov_j: Optional[Tuple[Tuple[str, int, int], ...]],
) -> bool:
    """True if any pre-rewrite symbol pair corresponding to ``(item_i, item_j)``
    had a visible draw-order dependency, preventing 1-px glyph outline
    differences introduced by face normalization from inventing spurious
    z-order constraints."""
    if prov_i is None and prov_j is None:
        return True
    raw_i = prov_i if prov_i is not None else ((item_i[3], item_i[2], item_i[1]),)
    raw_j = prov_j if prov_j is not None else ((item_j[3], item_j[2], item_j[1]),)
    for sa, ax, ay in raw_i:
        ga = _get_symbol_info(sa)
        for sb, bx, by in raw_j:
            gb = _get_symbol_info(sb)
            if (ga[8] or gb[8]) and _glyphs_order_matters(ax, ay, ga, bx, by, gb):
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


def _toposort_items(items, successors, indegree, sort_keys=None):
    n = len(items)
    if sort_keys is None:
        keys = [(items[i][0], items[i][1], items[i][2], items[i][3], i) for i in range(n)]
    else:
        keys = [(*sort_keys[i], i) for i in range(n)]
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

    matches, provenance = _normalize_colocated_faces([(sym, int(sx_s), int(sy_s)) for sym, sx_s, sy_s in raw_matches])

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
    face_count = 0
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
            face_count += 1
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
                            if provenance is None or _raw_pair_order_matters(
                                items[i], provenance[i], tj, provenance[j]
                            ):
                                if successors is None:
                                    successors = [[] for _ in range(n)]
                                    indegree = [0] * n
                                successors[i].append(j)
                                indegree[j] += 1

        face_keys = _face_sort_keys(items) if face_count >= 2 else None
        if successors is None:
            if face_keys is None:
                items.sort()
            else:
                items = [items[i] for i in sorted(range(n), key=face_keys.__getitem__)]
        else:
            items = _toposort_items(items, successors, indegree, face_keys)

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
    """Rewrite each FSW sign with normalized co-located face markers, symbols
    in canonical order, centered, with a tight box.

    Co-located face markers sharing a circle are unified into one full-head
    symbol plus bare feature overlays (and a standalone ``S2ff00`` with a bare
    marker at its canonical offset is promoted to that full-head symbol).
    Symbols are then ordered by category (faces, other, hands, contact,
    movement) and within a category top-to-bottom, left-to-right, then by
    symbol key - with face symbols grouped per head so each head's circle and
    its bare feature markers finish before the next head begins. Overlapping
    symbols whose draw order is visible keep their original relative order.
    Each sign is centered on (500, 500) - on its face/trunk when present,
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
