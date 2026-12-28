//! Baked 1-bit glyph table built by `signwriting.utils.canonicalize.build_glyph_table`.

use std::sync::OnceLock;

static BLOB: &[u8] = include_bytes!("../data/glyphs.bin");
const N: usize = 768 * 96;

pub struct Glyphs {
    raw: Vec<u8>,
    /// Interleaved `(w: 7 bits) | (h: 7 bits << 7) | (has_white: 1 bit << 14)` — single cache-line read.
    meta: Vec<u16>,
    /// Byte offset of each key's line bitmap; its white (`fill & !line`) bitmap sits `white_delta` further.
    offset: Vec<u32>,
    white_delta: usize,
}

/// One symbol's ink, positioned in sign coordinates.
pub struct Ink<'a> {
    x: i32,
    y: i32,
    w: i32,
    h: i32,
    stride: usize,
    line: &'a [u8],
    white: &'a [u8],
}

pub fn glyphs() -> &'static Glyphs {
    static G: OnceLock<Glyphs> = OnceLock::new();
    G.get_or_init(|| {
        let body = BLOB.strip_prefix(b"SWGLYPH1\n").expect("glyph table magic");
        let header_end = body.iter().position(|&b| b == b'\n').expect("glyph table header") + 1;
        let mut raw = miniz_oxide::inflate::decompress_to_vec_zlib(&body[header_end + 4..]).expect("glyph table zlib");
        let len = u32::from_le_bytes(body[header_end..header_end + 4].try_into().unwrap());
        assert_eq!(raw.len(), len as usize, "glyph table length");
        let mut offset = Vec::with_capacity(N);
        let mut at = 6 * N;
        for i in 0..N {
            offset.push(at as u32);
            at += (raw[4 * N + i] as usize).div_ceil(8) * raw[5 * N + i] as usize;
        }
        let white_delta = at - 6 * N;
        assert_eq!(at + white_delta, raw.len(), "glyph table bitmaps");
        let mut meta_packed = vec![0u16; N];
        // Convert fill bitmaps in-place to bare white (`fill & !line`) and populate interleaved `meta`.
        let (meta_raw, bitmaps) = raw.split_at_mut(6 * N);
        let (lines_part, fills_part) = bitmaps.split_at_mut(white_delta);
        for i in 0..N {
            let w = u16::from(meta_raw[i]);
            let h = u16::from(meta_raw[N + i]);
            let bw = usize::from(meta_raw[4 * N + i]);
            let bh = usize::from(meta_raw[5 * N + i]);
            let mut has_w = 0u16;
            if bw != 0 && bh != 0 {
                let len = bw.div_ceil(8) * bh;
                let lo = offset[i] as usize - 6 * N;
                let mut any = 0u8;
                for (l, f) in lines_part[lo..lo + len].iter().zip(&mut fills_part[lo..lo + len]) {
                    let wb = *f & !*l;
                    *f = wb;
                    any |= wb;
                }
                if any != 0 {
                    has_w = 1 << 14;
                }
            }
            meta_packed[i] = w | (h << 7) | has_w;
        }
        Glyphs { raw, meta: meta_packed, offset, white_delta }
    })
}

/// Parse an ASCII FSW symbol key (`S[1-3][0-9a-f]{2}[0-5][0-9a-f]`) into `(base, glyph_index)`.
#[inline]
pub fn parse_key(key: &[u8]) -> Option<(u32, usize)> {
    if key.len() != 6 || key[0] != b'S' || !matches!(key[1], b'1'..=b'3') || !matches!(key[4], b'0'..=b'5') {
        return None;
    }
    let hex = |b: u8| match b {
        b'0'..=b'9' => Some(u32::from(b - b'0')),
        b'a'..=b'f' => Some(u32::from(b - b'a' + 10)),
        _ => None,
    };
    let base = (hex(key[1])? << 8) | (hex(key[2])? << 4) | hex(key[3])?;
    let fill = hex(key[4])?;
    let rot = hex(key[5])?;
    let glyph = ((base - 0x100) * 96 + fill * 16 + rot) as usize;
    Some((base, glyph))
}

/// Return `(width, height)` of an FSW symbol key (matches `get_symbol_size`).
pub fn get_symbol_size(symbol: &str) -> Option<(i32, i32)> {
    let (_, glyph) = parse_key(symbol.as_bytes())?;
    if glyph >= N {
        return None;
    }
    Some(glyphs().size(glyph))
}

impl Glyphs {
    /// `get_symbol_size(key)`.
    #[inline]
    pub fn size(&self, key: usize) -> (i32, i32) {
        let m = self.meta[key];
        (i32::from(m & 0x7f), i32::from((m >> 7) & 0x7f))
    }

    /// `(width, height, has_white)` in a single `u16` load.
    #[inline]
    pub fn size_and_white(&self, key: usize) -> (i32, i32, bool) {
        let m = self.meta[key];
        (i32::from(m & 0x7f), i32::from((m >> 7) & 0x7f), (m & (1 << 14)) != 0)
    }

    /// True if `key` has at least one opaque white fill pixel (`fill & !line != 0`).
    #[inline]
    pub fn has_white(&self, key: usize) -> bool {
        (self.meta[key] & (1 << 14)) != 0
    }

    /// Ink of `key` drawn at `(x, y)`.
    #[inline]
    pub fn ink(&self, key: usize, x: i32, y: i32) -> Ink<'_> {
        let field = |f: usize| self.raw[f * N + key];
        let (w, h) = (usize::from(field(4)), usize::from(field(5)));
        let stride = w.div_ceil(8);
        let line = self.offset[key] as usize;
        let white = line + self.white_delta;
        Ink {
            x: x + i32::from(field(2) as i8),
            y: y + i32::from(field(3) as i8),
            w: w as i32,
            h: h as i32,
            stride,
            line: &self.raw[line..line + stride * h],
            white: &self.raw[white..white + stride * h],
        }
    }
}

#[inline(always)]
fn load_row_u128(bits: &[u8], at: usize, stride: usize) -> u128 {
    let v = bits[at..at + stride].iter().fold(0u128, |v, &b| (v << 8) | u128::from(b));
    v << (128 - 8 * stride)
}

/// Fast specialized check for `(line_a & white_b) | (line_b & white_a)` inside `clip`.
#[inline]
pub fn any_order_conflict(
    a: &Ink,
    a_has_white: bool,
    b: &Ink,
    b_has_white: bool,
    clip: (i32, i32, i32, i32),
) -> bool {
    let x0 = clip.0.max(a.x).max(b.x);
    let x1 = clip.2.min(a.x + a.w).min(b.x + b.w);
    let y0 = clip.1.max(a.y).max(b.y);
    let y1 = clip.3.min(a.y + a.h).min(b.y + b.h);
    if x0 >= x1 || y0 >= y1 {
        return false;
    }
    let cols = (u128::MAX >> (x0 - a.x)) & (u128::MAX << (128 - (x1 - a.x)));
    let shift = b.x - a.x;
    let align = |v: u128| if shift >= 0 { v >> shift } else { v << -shift };
    let mut ay = (y0 - a.y) as usize * a.stride;
    let mut by = (y0 - b.y) as usize * b.stride;
    for _ in y0..y1 {
        let mut hit = 0u128;
        if b_has_white {
            hit |= load_row_u128(a.line, ay, a.stride) & align(load_row_u128(b.white, by, b.stride));
        }
        if a_has_white {
            hit |= load_row_u128(a.white, ay, a.stride) & align(load_row_u128(b.line, by, b.stride));
        }
        if (hit & cols) != 0 {
            return true;
        }
        ay += a.stride;
        by += b.stride;
    }
    false
}

/// True if `test(line_a, white_a, line_b, white_b)` is non-zero on any pixel inside `clip = (x0, y0, x1, y1)`.
#[inline]
pub fn any_pixel(a: &Ink, b: &Ink, clip: (i32, i32, i32, i32), test: impl Fn(u128, u128, u128, u128) -> u128) -> bool {
    let x0 = clip.0.max(a.x).max(b.x);
    let x1 = clip.2.min(a.x + a.w).min(b.x + b.w);
    let y0 = clip.1.max(a.y).max(b.y);
    let y1 = clip.3.min(a.y + a.h).min(b.y + b.h);
    if x0 >= x1 || y0 >= y1 {
        return false;
    }
    let cols = (u128::MAX >> (x0 - a.x)) & (u128::MAX << (128 - (x1 - a.x)));
    let shift = b.x - a.x;
    let align = |v: u128| if shift >= 0 { v >> shift } else { v << -shift };
    (y0..y1).any(|y| {
        let ay = (y - a.y) as usize * a.stride;
        let by = (y - b.y) as usize * b.stride;
        let la = load_row_u128(a.line, ay, a.stride);
        let wa = load_row_u128(a.white, ay, a.stride);
        let lb = load_row_u128(b.line, by, b.stride);
        let wb = load_row_u128(b.white, by, b.stride);
        test(la, wa, align(lb), align(wb)) & cols != 0
    })
}
