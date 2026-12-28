"""Bake the 1-bit glyph table used by the Rust core into ``rust/signwriting/data/glyphs.bin``.

Re-run whenever the bundled ``SuttonSignWriting{Line,Fill}.ttf`` fonts change::

    python -m signwriting.utils.canonicalize.build_glyph_table

Binary format (``SWGLYPH1``):
  - Magic: ``b"SWGLYPH1\\n"``
  - One ASCII provenance header line ending in ``"\\n"``
  - Little-endian ``u32`` uncompressed payload length
  - Zlib-compressed raw payload for ``N = 768 * 96`` keys (``S100..S3ff``, 6 fills x 16 rotations):
    - ``w[N], h[N]`` (``u8``): ``get_symbol_size(key)`` (missing glyphs are ``30 x 0``)
    - ``ox[N], oy[N]`` (``i8``): top-left of ink bounding box relative to draw origin
    - ``bw[N], bh[N]`` (``u8``): ink bounding box size (``0 x 0`` when empty)
    - Line bitmaps for every glyph in key order, then fill bitmaps:
      ``bh`` rows of ``ceil(bw / 8)`` bytes, MSB = leftmost pixel.
"""
import hashlib
import struct
import sys
import zlib
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, features

import signwriting.visualizer.visualize as vis
from signwriting.formats.fsw_to_swu import key2id, symbol_fill, symbol_line

CANVAS = 224
ORIGIN = 72
DEFAULT_OUT = Path(__file__).resolve().parents[3] / "rust" / "signwriting" / "data" / "glyphs.bin"


def _ink(char: str, font_name: str) -> np.ndarray:
    image = Image.new("RGBA", (CANVAS, CANVAS), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.fontmode = "1"
    draw.text((ORIGIN, ORIGIN), char, fill=(0, 0, 0, 255), font=vis.get_font(font_name))
    return np.asarray(image)[:, :, 3] > 0


def _render_glyph(index: int, line_font):
    key = f"S{0x100 + index // 96:03x}{(index % 96) // 16:x}{index % 16:x}"
    sym_id = key2id(key)
    bbox = line_font.getbbox(symbol_line(sym_id))
    width, height = bbox[2] - bbox[0], bbox[3] - bbox[1]
    if width <= 0 or height <= 0:
        return (width, height, 0, 0, 0, 0), None, None
    line = _ink(symbol_line(sym_id), "SuttonSignWritingLine")
    fill = _ink(symbol_fill(sym_id), "SuttonSignWritingFill")
    both = line | fill
    if both[0].any() or both[-1].any() or both[:, 0].any() or both[:, -1].any():
        raise RuntimeError(f"Glyph {key} touched canvas edge")
    ys, xs = np.nonzero(both)
    if ys.size == 0:
        raise RuntimeError(f"Glyph {key} has non-zero size ({width}x{height}) but no ink")
    crop = (slice(int(ys.min()), int(ys.max()) + 1), slice(int(xs.min()), int(xs.max()) + 1))
    return (
        (width, height, crop[1].start - ORIGIN, crop[0].start - ORIGIN,
         crop[1].stop - crop[1].start, crop[0].stop - crop[0].start),
        np.packbits(line[crop], axis=1).tobytes(),
        np.packbits(fill[crop], axis=1).tobytes(),
    )


def build_glyph_table(out_path: Path = DEFAULT_OUT) -> None:
    """Render all ISWA keys with the bundled fonts and write ``glyphs.bin``."""
    n = 768 * 96
    meta = np.zeros((6, n), dtype=np.int16)
    lines = []
    fills = []
    line_font = vis.get_font("SuttonSignWritingLine")
    for index in range(n):
        row, line_bytes, fill_bytes = _render_glyph(index, line_font)
        meta[:, index] = row
        if line_bytes is not None:
            lines.append(line_bytes)
            fills.append(fill_bytes)

    if meta[[0, 1, 4, 5]].min() < 0 or meta[[0, 1, 4, 5]].max() >= 128 or abs(meta[2:4]).max() >= 128:
        raise RuntimeError("Glyph metadata exceeded int8/uint8 bounds")

    raw = b"".join(
        [meta[i].astype(np.uint8 if i not in (2, 3) else np.int8).tobytes() for i in range(6)]
        + lines
        + fills
    )
    font_dir = Path(vis.__file__).parent
    sha = {
        name: hashlib.sha256((font_dir / f"SuttonSignWriting{name}.ttf").read_bytes()).hexdigest()[:16]
        for name in ("Line", "Fill")
    }
    header = (
        f"freetype={features.version('freetype2')} px=30 fontmode=1 "
        f"line_sha256={sha['Line']} fill_sha256={sha['Fill']} glyphs={len(lines)}\n"
    )
    blob = b"SWGLYPH1\n" + header.encode("ascii") + struct.pack("<I", len(raw)) + zlib.compress(raw, 9)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(blob)
    print(f"Wrote {out_path} ({len(blob):,} bytes, raw={len(raw):,} bytes, glyphs={len(lines):,})")


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_OUT
    build_glyph_table(target)
