"""Rewrite a single FSW sign with its symbols in a canonical order.

Before sorting, co-located facial markers sharing the same face circle are
unified into one full-head symbol plus bare feature overlays (and a standalone
blank ``S2ff00`` with a bare feature at its canonical placement is promoted to
that full-head symbol). Symbols are then sorted by ISWA category (faces, other,
hands, contact, movement). Within a non-face category, clearly higher symbols
come first. Among the remaining candidates, the scan favors the left using
the symbol centers. Within faces, symbols are grouped per head (by
face-circle anchor) so each head's circle and all of its bare feature markers
finish before the next head begins.

Overlapping pairs whose draw order changes the 1-bit render keep their original
relative order via a lexicographic topological sort. Finally, the sign is
centered on (500, 500) - on its face/trunk when present, otherwise on its
bounding box - and the box is recomputed to fit tightly.

The implementation lives in the pure-Rust ``signwriting`` crate
(``rust/signwriting``) and is exposed here through ``signwriting._rust``.
"""
from typing import Dict, Tuple

from signwriting import _rust
from signwriting.types import SignSymbol

_FACE_DECOMPOSITIONS: Dict[str, Tuple[str, int, int]] = _rust.face_decompositions()
_HEAD_CIRCLE_OFFSET: Dict[str, Tuple[int, int]] = _rust.head_circle_offsets()


def _is_full_head_symbol(symbol: str) -> bool:
    """True for facial glyphs that include the ``S2ff00`` face circle."""
    return _rust.is_full_head_symbol(symbol)


def _symbols_share_ink(a: SignSymbol, b: SignSymbol) -> bool:
    """True if two positioned symbols share an inked pixel (a real glyph
    overlap, not merely intersecting bounding boxes)."""
    (ax, ay), (bx, by) = a["position"], b["position"]
    return _rust.symbols_share_ink(a["symbol"], ax, ay, b["symbol"], bx, by)


def _order_matters(a: SignSymbol, b: SignSymbol) -> bool:
    """True if the draw order of two symbols affects the rendered image.

    In 1-bit rendering each symbol paints only opaque black (line) and opaque
    white (fill not covered by its own line). Swapping draw order changes a
    pixel if and only if one symbol paints white where the other paints black.
    """
    (ax, ay), (bx, by) = a["position"], b["position"]
    return _rust.order_matters(a["symbol"], ax, ay, b["symbol"], bx, by)


def canonicalize(fsw: str) -> str:
    """Rewrite each FSW sign with normalized co-located face markers, symbols
    in canonical order, centered, with a tight box.

    ``fsw`` may hold multiple whitespace-separated signs; each is canonicalized
    independently. ``fsw`` must be ASCII Formal SignWriting. For SWU input,
    convert with ``signwriting.formats.swu_to_fsw.swu2fsw`` first.
    """
    return _rust.canonicalize(fsw)
