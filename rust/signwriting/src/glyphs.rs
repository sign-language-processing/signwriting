//! Baked 1-bit glyph table built by `signwriting.utils.canonicalize.build_glyph_table`.

use std::sync::OnceLock;

use crate::face_data::head_circle_offset_by_glyph;

static BLOB: &[u8] = include_bytes!("../data/glyphs.bin");
const N: usize = 768 * 96;
const NO_WHITE: u32 = u32::MAX;

#[derive(Clone, Copy)]
struct GlyphDesc {
    ox: i8,
    oy: i8,
    bw: u8,
    bh: u8,
    /// Offset into `lines_u64` (when `bw <= 64`) or `wide_raw` (when `bw > 64`).
    line_off: u32,
    /// Offset into `whites_u64` (when `bw <= 64`) or `wide_raw` (when `bw > 64`); `NO_WHITE` if no white pixels.
    white_off: u32,
}

pub struct Glyphs {
    /// Interleaved `(w: 7b) | (h: 7b << 7) | (has_white: 1b << 14) | (is_head: 1b << 15)` — single `u16` load.
    meta: Vec<u16>,
    /// Compact per-glyph ink descriptor — single cache-line read.
    desc: Vec<GlyphDesc>,
    /// Pre-unpacked left-aligned `u64` line rows for all glyphs with `bw <= 64` (99.89% of glyphs).
    lines_u64: Vec<u64>,
    /// Pre-unpacked left-aligned `u64` bare-white (`fill & !line`) rows for `bw <= 64` glyphs with white pixels.
    whites_u64: Vec<u64>,
    /// Pre-unpacked left-aligned `u128` rows for the 43 wide glyphs with `bw > 64`.
    wide_u128: Vec<u128>,
}

/// One symbol's ink, positioned in sign coordinates.
pub enum InkRows<'a> {
    U64 { line: &'a [u64], white: &'a [u64] },
    U128 { line: &'a [u128], white: &'a [u128] },
}

pub struct Ink<'a> {
    x: i32,
    y: i32,
    w: i32,
    h: i32,
    rows: InkRows<'a>,
}

#[inline]
fn unpack_row_u64(bits: &[u8]) -> u64 {
    let mut v = 0u64;
    for &b in bits {
        v = (v << 8) | u64::from(b);
    }
    v << (64 - 8 * bits.len())
}

#[inline]
fn unpack_row_u128(bits: &[u8]) -> u128 {
    let mut v = 0u128;
    for &b in bits {
        v = (v << 8) | u128::from(b);
    }
    v << (128 - 8 * bits.len())
}

pub fn glyphs() -> &'static Glyphs {
    static G: OnceLock<Glyphs> = OnceLock::new();
    G.get_or_init(|| {
        let body = BLOB.strip_prefix(b"SWGLYPH1\n").expect("glyph table magic");
        let header_end = body.iter().position(|&b| b == b'\n').expect("glyph table header") + 1;
        let raw = miniz_oxide::inflate::decompress_to_vec_zlib(&body[header_end + 4..]).expect("glyph table zlib");
        let len = u32::from_le_bytes(body[header_end..header_end + 4].try_into().unwrap());
        assert_eq!(raw.len(), len as usize, "glyph table length");

        let mut raw_off = Vec::with_capacity(N);
        let mut at = 6 * N;
        let mut total_u64_rows = 0usize;
        for i in 0..N {
            raw_off.push(at as u32);
            let bw = usize::from(raw[4 * N + i]);
            let bh = usize::from(raw[5 * N + i]);
            at += bw.div_ceil(8) * bh;
            if bw > 0 && bw <= 64 {
                total_u64_rows += bh;
            }
        }
        let fill_delta = at - 6 * N;
        assert_eq!(at + fill_delta, raw.len(), "glyph table bitmaps");

        let mut meta = vec![0u16; N];
        let mut desc = vec![
            GlyphDesc { ox: 0, oy: 0, bw: 0, bh: 0, line_off: 0, white_off: NO_WHITE };
            N
        ];
        let mut lines_u64 = Vec::with_capacity(total_u64_rows);
        let mut whites_u64 = Vec::with_capacity(total_u64_rows / 3);
        let mut wide_u128 = Vec::new();

        for i in 0..N {
            let w = u16::from(raw[i]);
            let h = u16::from(raw[N + i]);
            let ox = raw[2 * N + i] as i8;
            let oy = raw[3 * N + i] as i8;
            let bw = raw[4 * N + i];
            let bh = raw[5 * N + i];
            let is_h: u16 = if head_circle_offset_by_glyph(i).is_some() { 1 << 15 } else { 0 };
            if bw == 0 || bh == 0 {
                meta[i] = w | (h << 7) | is_h;
                continue;
            }
            let stride = usize::from(bw).div_ceil(8);
            let bh_u = usize::from(bh);
            let lo = raw_off[i] as usize;
            let fo = lo + fill_delta;
            if bw <= 64 {
                let line_off = lines_u64.len() as u32;
                let mut any_white = 0u64;
                let mut tmp_white = [0u64; 128];
                for r in 0..bh_u {
                    let lr = unpack_row_u64(&raw[lo + r * stride..lo + (r + 1) * stride]);
                    let fr = unpack_row_u64(&raw[fo + r * stride..fo + (r + 1) * stride]);
                    let wr = fr & !lr;
                    lines_u64.push(lr);
                    tmp_white[r] = wr;
                    any_white |= wr;
                }
                let (white_off, has_w) = if any_white != 0 {
                    let wo = whites_u64.len() as u32;
                    whites_u64.extend_from_slice(&tmp_white[..bh_u]);
                    (wo, 1u16 << 14)
                } else {
                    (NO_WHITE, 0u16)
                };
                meta[i] = w | (h << 7) | has_w | is_h;
                desc[i] = GlyphDesc { ox, oy, bw, bh, line_off, white_off };
            } else {
                let line_off = wide_u128.len() as u32;
                let mut any_white = 0u128;
                let mut tmp_white = [0u128; 128];
                for r in 0..bh_u {
                    let lr = unpack_row_u128(&raw[lo + r * stride..lo + (r + 1) * stride]);
                    let fr = unpack_row_u128(&raw[fo + r * stride..fo + (r + 1) * stride]);
                    let wr = fr & !lr;
                    wide_u128.push(lr);
                    tmp_white[r] = wr;
                    any_white |= wr;
                }
                let (white_off, has_w) = if any_white != 0 {
                    let wo = wide_u128.len() as u32;
                    wide_u128.extend_from_slice(&tmp_white[..bh_u]);
                    (wo, 1u16 << 14)
                } else {
                    (NO_WHITE, 0u16)
                };
                meta[i] = w | (h << 7) | has_w | is_h;
                desc[i] = GlyphDesc { ox, oy, bw, bh, line_off, white_off };
            }
        }
        Glyphs { meta, desc, lines_u64, whites_u64, wide_u128 }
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

    /// `(width, height, has_white, is_head)` in a single `u16` load.
    #[inline(always)]
    pub fn meta_flags(&self, key: usize) -> (u8, u8, bool, bool) {
        let m = self.meta[key];
        ((m & 0x7f) as u8, ((m >> 7) & 0x7f) as u8, (m & (1 << 14)) != 0, (m & (1 << 15)) != 0)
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
        let d = self.desc[key];
        let bh = usize::from(d.bh);
        let lo = d.line_off as usize;
        let rows = if d.bw <= 64 {
            let line = &self.lines_u64[lo..lo + bh];
            let white = if d.white_off == NO_WHITE {
                &[]
            } else {
                let wo = d.white_off as usize;
                &self.whites_u64[wo..wo + bh]
            };
            InkRows::U64 { line, white }
        } else {
            let line = &self.wide_u128[lo..lo + bh];
            let white = if d.white_off == NO_WHITE {
                &[]
            } else {
                let wo = d.white_off as usize;
                &self.wide_u128[wo..wo + bh]
            };
            InkRows::U128 { line, white }
        };
        Ink { x: x + i32::from(d.ox), y: y + i32::from(d.oy), w: i32::from(d.bw), h: i32::from(d.bh), rows }
    }
}

#[inline(always)]
fn row_u128(rows: &InkRows<'_>, idx: usize) -> (u128, u128) {
    match rows {
        InkRows::U64 { line, white } => (
            u128::from(line[idx]) << 64,
            if white.is_empty() { 0 } else { u128::from(white[idx]) << 64 },
        ),
        InkRows::U128 { line, white } => (line[idx], if white.is_empty() { 0 } else { white[idx] }),
    }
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
    let shift = b.x - a.x;
    let ay0 = (y0 - a.y) as usize;
    let by0 = (y0 - b.y) as usize;
    let nrows = (y1 - y0) as usize;

    if let (InkRows::U64 { line: al, white: aw }, InkRows::U64 { line: bl, white: bw }) = (&a.rows, &b.rows) {
        let cols = (u64::MAX >> (x0 - a.x)) & (u64::MAX << (64 - (x1 - a.x)));
        let al = &al[ay0..ay0 + nrows];
        let bl = &bl[by0..by0 + nrows];
        if shift >= 0 {
            let s = shift as u32;
            if b_has_white && !a_has_white {
                let bw = &bw[by0..by0 + nrows];
                return al.iter().zip(bw).any(|(&la, &wb)| (la & (wb >> s)) & cols != 0);
            }
            if a_has_white && !b_has_white {
                let aw = &aw[ay0..ay0 + nrows];
                return aw.iter().zip(bl).any(|(&wa, &lb)| (wa & (lb >> s)) & cols != 0);
            }
            let aw = &aw[ay0..ay0 + nrows];
            let bw = &bw[by0..by0 + nrows];
            for r in 0..nrows {
                if ((al[r] & (bw[r] >> s)) | (aw[r] & (bl[r] >> s))) & cols != 0 {
                    return true;
                }
            }
            return false;
        } else {
            let s = (-shift) as u32;
            if b_has_white && !a_has_white {
                let bw = &bw[by0..by0 + nrows];
                return al.iter().zip(bw).any(|(&la, &wb)| (la & (wb << s)) & cols != 0);
            }
            if a_has_white && !b_has_white {
                let aw = &aw[ay0..ay0 + nrows];
                return aw.iter().zip(bl).any(|(&wa, &lb)| (wa & (lb << s)) & cols != 0);
            }
            let aw = &aw[ay0..ay0 + nrows];
            let bw = &bw[by0..by0 + nrows];
            for r in 0..nrows {
                if ((al[r] & (bw[r] << s)) | (aw[r] & (bl[r] << s))) & cols != 0 {
                    return true;
                }
            }
            return false;
        }
    }

    let cols = (u128::MAX >> (x0 - a.x)) & (u128::MAX << (128 - (x1 - a.x)));
    let align = |v: u128| if shift >= 0 { v >> shift } else { v << -shift };
    for r in 0..nrows {
        let (la, wa) = row_u128(&a.rows, ay0 + r);
        let (lb, wb) = row_u128(&b.rows, by0 + r);
        if ((la & align(wb)) | (wa & align(lb))) & cols != 0 {
            return true;
        }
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
    let ay0 = (y0 - a.y) as usize;
    let by0 = (y0 - b.y) as usize;
    let nrows = (y1 - y0) as usize;
    (0..nrows).any(|r| {
        let (la, wa) = row_u128(&a.rows, ay0 + r);
        let (lb, wb) = row_u128(&b.rows, by0 + r);
        test(la, wa, align(lb), align(wb)) & cols != 0
    })
}
