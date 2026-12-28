//! Canonical FSW rewriting: co-located face normalization, per-head face grouping,
//! z-order-preserving topological sort, face/trunk centering, and tight sign box.

use std::fmt;
use std::mem::MaybeUninit;

use crate::face_data::{
    bare_to_heads_by_glyph, decomposition_by_glyph, head_circle_offset, head_circle_offset_by_glyph,
};
use crate::formats::{hex_digit, push_bytes_3digits, py_space, scan_fsw_sign, Placed};
use crate::glyphs::{any_order_conflict, any_pixel, glyphs, parse_key, Glyphs};

const HEAD_SHAPE_MAX: u32 = 0x309;
const PROMOTE_TOLERANCE_PX: i32 = 1;
const BLANK_HEAD_GLYPH: usize = (0x2ff - 0x100) * 96; // S2ff00
const STACK_CAP: usize = 16;

/// Error returned when an input cannot be canonicalized.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum CanonicalizeError {
    NonAscii,
    GlyphOutOfRange,
    InvalidSymbol,
}

impl fmt::Display for CanonicalizeError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::NonAscii => write!(f, "canonicalize expects ASCII FSW; convert SWU input via swu2fsw first"),
            Self::GlyphOutOfRange => write!(f, "chr() arg not in range(0x110000)"),
            Self::InvalidSymbol => write!(f, "invalid FSW symbol key"),
        }
    }
}

impl std::error::Error for CanonicalizeError {}

/// Compact 24-byte positioned symbol carrying precomputed glyph id, metadata, and face-group key.
#[derive(Clone, Copy)]
struct Symbol {
    key: [u8; 6],
    glyph: u16,
    base: u16,
    x: i16,
    y: i16,
    grp_x: i16,
    grp_y: i16,
    w: u8,
    h: u8,
    /// Bits 0..3: category rank (0..4); bit 6: `is_head`; bit 7: `has_white`.
    flags: u8,
    sub: u8,
}

impl Symbol {
    const ZERO: Self = Self {
        key: [0; 6],
        glyph: 0,
        base: 0,
        x: 0,
        y: 0,
        grp_x: 0,
        grp_y: 0,
        w: 0,
        h: 0,
        flags: 0,
        sub: 0,
    };

    #[inline(always)]
    fn cat(self) -> u8 {
        self.flags & 0x0f
    }

    #[inline(always)]
    fn is_head(self) -> bool {
        (self.flags & 0x40) != 0
    }

    #[inline(always)]
    fn has_white(self) -> bool {
        (self.flags & 0x80) != 0
    }

    #[inline(always)]
    fn sort_key_simple(self) -> u64 {
        let y = (i32::from(self.y) + 2048) as u64;
        let x = (i32::from(self.x) + 2048) as u64;
        (u64::from(self.cat()) << 48) | (y << 32) | (x << 16) | u64::from(self.glyph)
    }

    #[inline(always)]
    fn sort_key_grouped(self) -> u128 {
        let gy = (i32::from(self.grp_y) + 2048) as u128;
        let gx = (i32::from(self.grp_x) + 2048) as u128;
        let y = (i32::from(self.y) + 2048) as u128;
        let x = (i32::from(self.x) + 2048) as u128;
        (u128::from(self.cat()) << 80)
            | (gy << 64)
            | (gx << 48)
            | (u128::from(self.sub) << 44)
            | (y << 30)
            | (x << 16)
            | u128::from(self.glyph)
    }
}

/// Zero-init stack-backed small buffer (`MaybeUninit` avoids `memset` of unused slots).
struct SmallBuf<T: Copy> {
    stack: [MaybeUninit<T>; STACK_CAP],
    len: usize,
    heap: Vec<T>,
}

impl<T: Copy> SmallBuf<T> {
    #[inline(always)]
    fn new() -> Self {
        Self {
            stack: [MaybeUninit::uninit(); STACK_CAP],
            len: 0,
            heap: Vec::new(),
        }
    }

    #[inline(always)]
    fn push(&mut self, val: T) {
        if self.heap.is_empty() {
            if self.len < STACK_CAP {
                self.stack[self.len].write(val);
                self.len += 1;
                return;
            }
            self.heap.reserve(STACK_CAP * 2);
            for slot in &self.stack[..self.len] {
                // SAFETY: `0..self.len` are initialized.
                self.heap.push(unsafe { slot.assume_init() });
            }
        }
        self.heap.push(val);
    }

    #[inline(always)]
    fn truncate(&mut self, new_len: usize) {
        if self.heap.is_empty() {
            debug_assert!(new_len <= self.len);
            self.len = new_len;
        } else {
            self.heap.truncate(new_len);
        }
    }

    #[inline(always)]
    fn as_slice(&self) -> &[T] {
        if self.heap.is_empty() {
            // SAFETY: `0..self.len` are initialized and `MaybeUninit<T>` has the same layout as `T`.
            unsafe { std::slice::from_raw_parts(self.stack.as_ptr().cast::<T>(), self.len) }
        } else {
            self.heap.as_slice()
        }
    }

    #[inline(always)]
    fn as_mut_slice(&mut self) -> &mut [T] {
        if self.heap.is_empty() {
            // SAFETY: `0..self.len` are initialized and `MaybeUninit<T>` has the same layout as `T`.
            unsafe { std::slice::from_raw_parts_mut(self.stack.as_mut_ptr().cast::<T>(), self.len) }
        } else {
            self.heap.as_mut_slice()
        }
    }

    #[inline(always)]
    fn len(&self) -> usize {
        if self.heap.is_empty() { self.len } else { self.heap.len() }
    }

    #[inline(always)]
    fn is_empty(&self) -> bool {
        self.len() == 0
    }
}

/// Compact pre-rewrite provenance for one symbol: 0 = unchanged, 1 = rewritten from 1 symbol,
/// 2 = promoted from `S2ff00` + bare marker.
#[derive(Clone, Copy)]
struct ProvEntry {
    count: u8,
    raw: [Symbol; 2],
}

impl ProvEntry {
    const UNCHANGED: Self = Self { count: 0, raw: [Symbol::ZERO; 2] };

    #[inline]
    fn one(r: Symbol) -> Self {
        Self { count: 1, raw: [r, Symbol::ZERO] }
    }

    #[inline]
    fn two(a: Symbol, b: Symbol) -> Self {
        Self { count: 2, raw: [a, b] }
    }
}

/// True for facial glyphs that include the `S2ff00` face circle.
#[inline]
pub fn is_full_head_symbol(symbol: &str) -> bool {
    let bytes = symbol.as_bytes();
    if bytes.len() != 6 {
        return false;
    }
    let key: [u8; 6] = bytes.try_into().unwrap();
    head_circle_offset(&key).is_some()
}

#[inline(always)]
fn category_rank(base: u32) -> u8 {
    match base {
        0x2ff..=0x36c => 0,
        0x36d.. => 1,
        ..=0x204 => 2,
        0x205..=0x220 => 3,
        _ => 4,
    }
}

#[inline(always)]
fn build_symbol(g: &Glyphs, key: [u8; 6], base: u32, glyph: usize, x: i32, y: i32) -> Result<Symbol, CanonicalizeError> {
    if glyph + 1 >= 0x10000 {
        return Err(CanonicalizeError::GlyphOutOfRange);
    }
    let (w, h, has_white, is_head) = g.meta_flags(glyph);
    let cat = category_rank(base);
    let flags = cat | if is_head { 0x40 } else { 0 } | if has_white { 0x80 } else { 0 };
    Ok(Symbol {
        key,
        glyph: glyph as u16,
        base: base as u16,
        x: x as i16,
        y: y as i16,
        grp_x: x as i16,
        grp_y: y as i16,
        w,
        h,
        flags,
        sub: 0,
    })
}

#[inline]
fn build_symbol_from_key(g: &Glyphs, key: [u8; 6], x: i32, y: i32) -> Symbol {
    let h1 = u32::from(key[1] - b'0');
    let h2 = hex_digit(key[2]).unwrap();
    let h3 = hex_digit(key[3]).unwrap();
    let h4 = u32::from(key[4] - b'0');
    let h5 = hex_digit(key[5]).unwrap();
    let base = (h1 << 8) | (h2 << 4) | h3;
    let glyph = ((base - 0x100) * 96 + h4 * 16 + h5) as usize;
    build_symbol(g, key, base, glyph, x, y).unwrap()
}

#[inline]
fn symbol_from_str(g: &Glyphs, sym: &str, x: i32, y: i32) -> Result<Symbol, CanonicalizeError> {
    let bytes = sym.as_bytes();
    let (base, glyph) = parse_key(bytes).ok_or(CanonicalizeError::InvalidSymbol)?;
    let key: [u8; 6] = bytes.try_into().unwrap();
    build_symbol(g, key, base, glyph, x, y)
}

#[inline]
fn glyphs_share_ink(g: &Glyphs, a: &Symbol, b: &Symbol) -> bool {
    let (ax, ay, aw, ah) = (i32::from(a.x), i32::from(a.y), i32::from(a.w), i32::from(a.h));
    let (bx, by, bw, bh) = (i32::from(b.x), i32::from(b.y), i32::from(b.w), i32::from(b.h));
    if ax >= bx + bw || bx >= ax + aw || ay >= by + bh || by >= ay + ah {
        return false;
    }
    let (ia, ib) = (g.ink(usize::from(a.glyph), ax, ay), g.ink(usize::from(b.glyph), bx, by));
    let both = (ax.max(bx), ay.max(by), (ax + aw).min(bx + bw), (ay + ah).min(by + bh));
    any_pixel(&ia, &ib, both, |la, wa, lb, wb| (la | wa) & (lb | wb))
}

#[inline(always)]
fn glyphs_order_matters(g: &Glyphs, a: &Symbol, b: &Symbol) -> bool {
    let ahw = a.has_white();
    let bhw = b.has_white();
    if !(ahw || bhw) {
        return false;
    }
    let (ax, ay, aw, ah) = (i32::from(a.x), i32::from(a.y), i32::from(a.w), i32::from(a.h));
    let (bx, by, bw, bh) = (i32::from(b.x), i32::from(b.y), i32::from(b.w), i32::from(b.h));
    if ax >= bx + bw || bx >= ax + aw || ay >= by + bh || by >= ay + ah {
        return false;
    }
    let (ia, ib) = (g.ink(usize::from(a.glyph), ax, ay), g.ink(usize::from(b.glyph), bx, by));
    let both = (ax.max(bx), ay.max(by), (ax + aw).min(bx + bw), (ay + ah).min(by + bh));
    any_order_conflict(&ia, ahw, &ib, bhw, both)
}

/// True if two positioned FSW symbols share at least one inked pixel.
pub fn symbols_share_ink(
    a_sym: &str, ax: i32, ay: i32,
    b_sym: &str, bx: i32, by: i32,
) -> Result<bool, CanonicalizeError> {
    let g = glyphs();
    let a = symbol_from_str(g, a_sym, ax, ay)?;
    let b = symbol_from_str(g, b_sym, bx, by)?;
    Ok(glyphs_share_ink(g, &a, &b))
}

/// True if swapping the draw order of two positioned FSW symbols changes the 1-bit render.
pub fn order_matters(
    a_sym: &str, ax: i32, ay: i32,
    b_sym: &str, bx: i32, by: i32,
) -> Result<bool, CanonicalizeError> {
    let g = glyphs();
    let a = symbol_from_str(g, a_sym, ax, ay)?;
    let b = symbol_from_str(g, b_sym, bx, by)?;
    Ok(glyphs_order_matters(g, &a, &b))
}

#[inline]
fn host_priority(h: HeadNode) -> (u8, [u8; 6]) {
    if decomposition_by_glyph(h.glyph).is_none() {
        return (0, h.key);
    }
    if u32::from(h.base) <= HEAD_SHAPE_MAX {
        return (1, h.key);
    }
    (2, h.key)
}

fn for_each_anchor_component<T: Copy>(
    nodes: &[T],
    coords: impl Fn(&T) -> (i32, i32),
    min_size: usize,
    mut on_comp: impl FnMut(&[T]),
) {
    let m = nodes.len();
    if m <= 32 {
        let mut visited = 0u32;
        let mut stack = [0usize; 32];
        let mut comp = [nodes[0]; 32];
        for start in 0..m {
            if (visited & (1u32 << start)) != 0 {
                continue;
            }
            visited |= 1u32 << start;
            stack[0] = start;
            let mut sp = 1usize;
            let mut cp = 0usize;
            while sp > 0 {
                sp -= 1;
                let u = stack[sp];
                comp[cp] = nodes[u];
                cp += 1;
                let (ux, uy) = coords(&nodes[u]);
                for (v, node_v) in nodes.iter().enumerate() {
                    if (visited & (1u32 << v)) == 0 {
                        let (vx, vy) = coords(node_v);
                        if (ux - vx).abs() <= 1 && (uy - vy).abs() <= 1 {
                            visited |= 1u32 << v;
                            stack[sp] = v;
                            sp += 1;
                        }
                    }
                }
            }
            if cp >= min_size {
                on_comp(&comp[..cp]);
            }
        }
        return;
    }

    let mut visited = vec![false; m];
    let mut stack = Vec::new();
    let mut comp = Vec::new();
    for start in 0..m {
        if visited[start] {
            continue;
        }
        comp.clear();
        stack.clear();
        stack.push(start);
        visited[start] = true;
        while let Some(u) = stack.pop() {
            comp.push(nodes[u]);
            let (ux, uy) = coords(&nodes[u]);
            for (v, node_v) in nodes.iter().enumerate() {
                if !visited[v] {
                    let (vx, vy) = coords(node_v);
                    if (ux - vx).abs() <= 1 && (uy - vy).abs() <= 1 {
                        visited[v] = true;
                        stack.push(v);
                    }
                }
            }
        }
        if comp.len() >= min_size {
            on_comp(&comp);
        }
    }
}

#[derive(Clone, Copy)]
enum Rewrite {
    Keep,
    Delete,
    Replace(Symbol),
}

/// Compact `symbols` and `prov` in-place (zero temporary `SmallBuf` copies or `memmove`s).
fn apply_rewrites_in_place(
    symbols: &mut SmallBuf<Symbol>,
    rewritten: &[Rewrite],
    prov: &mut SmallBuf<ProvEntry>,
    has_prov: &mut bool,
    rewritten_prov: &[ProvEntry],
) {
    let n = symbols.len();
    if !*has_prov {
        for _ in 0..n {
            prov.push(ProvEntry::UNCHANGED);
        }
        *has_prov = true;
    }
    let syms = symbols.as_mut_slice();
    let provs = prov.as_mut_slice();
    let mut w = 0usize;
    for r in 0..n {
        match rewritten[r] {
            Rewrite::Keep => {
                if w != r {
                    syms[w] = syms[r];
                    provs[w] = provs[r];
                }
                w += 1;
            }
            Rewrite::Delete => {}
            Rewrite::Replace(rep) => {
                syms[w] = rep;
                provs[w] = rewritten_prov[r];
                w += 1;
            }
        }
    }
    symbols.truncate(w);
    prov.truncate(w);
}

#[inline]
fn promotion_slot(g: &Glyphs, syms: &[Symbol], bi: usize, j: usize) -> Option<usize> {
    let (lo, hi) = if bi < j { (bi, j) } else { (j, bi) };
    if hi - lo <= 1 {
        return Some(bi);
    }
    let blank = &syms[bi];
    let bare = &syms[j];
    let mut blank_blocked = false;
    let mut bare_blocked = false;
    for k in &syms[lo + 1..hi] {
        blank_blocked = blank_blocked || glyphs_order_matters(g, blank, k);
        bare_blocked = bare_blocked || glyphs_order_matters(g, bare, k);
        if blank_blocked && bare_blocked {
            return None;
        }
    }
    Some(if bare_blocked { j } else { bi })
}

fn promote_blank_heads(
    g: &Glyphs,
    symbols: &mut SmallBuf<Symbol>,
    prov: &mut SmallBuf<ProvEntry>,
    has_prov: &mut bool,
) {
    let s_slice = symbols.as_slice();
    let n = s_slice.len();
    let mut blank_buf = [(0i32, 0i32, 0usize); 16];
    let mut blank_len = 0usize;
    let mut blank_overflow: Vec<(i32, i32, usize)> = Vec::new();
    for (bi, s) in s_slice.iter().enumerate() {
        if usize::from(s.glyph) == BLANK_HEAD_GLYPH {
            let item = (i32::from(s.y), i32::from(s.x), bi);
            if blank_overflow.is_empty() && blank_len < 16 {
                blank_buf[blank_len] = item;
                blank_len += 1;
            } else {
                if blank_overflow.is_empty() {
                    blank_overflow.extend_from_slice(&blank_buf[..blank_len]);
                }
                blank_overflow.push(item);
            }
        }
    }
    let blank_heads: &mut [(i32, i32, usize)] = if blank_overflow.is_empty() {
        if blank_len == 0 {
            return;
        }
        &mut blank_buf[..blank_len]
    } else {
        &mut blank_overflow
    };
    blank_heads.sort_unstable();

    let mut promoted_stack = [Rewrite::Keep; STACK_CAP];
    let mut promoted_heap: Vec<Rewrite>;
    let promoted: &mut [Rewrite] = if n <= STACK_CAP {
        &mut promoted_stack[..n]
    } else {
        promoted_heap = vec![Rewrite::Keep; n];
        &mut promoted_heap
    };

    let mut pprov_stack = [ProvEntry::UNCHANGED; STACK_CAP];
    let mut pprov_heap: Vec<ProvEntry>;
    let promoted_prov: &mut [ProvEntry] = if n <= STACK_CAP {
        &mut pprov_stack[..n]
    } else {
        pprov_heap = vec![ProvEntry::UNCHANGED; n];
        &mut pprov_heap
    };

    let mut used_mask = 0u64;
    let mut used_vec: Vec<bool> = if n > 64 { vec![false; n] } else { Vec::new() };
    let mut any_promoted = false;

    for &(hy, hx, bi) in blank_heads.iter() {
        let mut best: Option<([u8; 6], i32, i32, usize, usize)> = None;
        for (j, s) in s_slice.iter().enumerate() {
            let used = if n <= 64 { (used_mask & (1u64 << j)) != 0 } else { used_vec[j] };
            if j == bi || used || s.cat() != 0 {
                continue;
            }
            let (bx, by) = (i32::from(s.x), i32::from(s.y));
            for &(head_sym, dx, dy) in bare_to_heads_by_glyph(usize::from(s.glyph)) {
                if ((hx + dx) - bx).abs() <= PROMOTE_TOLERANCE_PX && ((hy + dy) - by).abs() <= PROMOTE_TOLERANCE_PX {
                    if let Some(slot) = promotion_slot(g, s_slice, bi, j) {
                        let cand = (head_sym, by, bx, j, slot);
                        if best.is_none_or(|b| cand < b) {
                            best = Some(cand);
                        }
                    }
                    break;
                }
            }
        }
        if let Some((head_sym, _, _, j, slot)) = best {
            let other = if slot == bi { j } else { bi };
            let mut head = build_symbol_from_key(g, head_sym, 0, 0);
            let (hdx, hdy) = head_circle_offset_by_glyph(usize::from(head.glyph)).unwrap();
            head.x = (hx - hdx) as i16;
            head.y = (hy - hdy) as i16;
            head.grp_x = head.x;
            head.grp_y = head.y;
            promoted[slot] = Rewrite::Replace(head);
            promoted[other] = Rewrite::Delete;
            let orig_bi = if *has_prov && prov.as_slice()[bi].count > 0 {
                prov.as_slice()[bi].raw[0]
            } else {
                s_slice[bi]
            };
            let orig_j = if *has_prov && prov.as_slice()[j].count > 0 {
                prov.as_slice()[j].raw[0]
            } else {
                s_slice[j]
            };
            promoted_prov[slot] = ProvEntry::two(orig_bi, orig_j);
            if n <= 64 {
                used_mask |= 1u64 << j;
            } else {
                used_vec[j] = true;
            }
            any_promoted = true;
        }
    }

    if any_promoted {
        apply_rewrites_in_place(symbols, promoted, prov, has_prov, promoted_prov);
    }
}

#[derive(Clone, Copy)]
struct HeadNode {
    idx: usize,
    key: [u8; 6],
    base: u16,
    glyph: usize,
    x: i32,
    y: i32,
    hx: i32,
    hy: i32,
}

fn rewrite_head_group(g: &Glyphs, comp: &[HeadNode], rewritten: &mut [Rewrite], any_rewritten: &mut bool) {
    let mut non_blank_buf = [comp[0]; 16];
    let mut nb_vec: Vec<HeadNode>;
    let non_blank: &mut [HeadNode] = if comp.len() <= 16 {
        let mut nb_len = 0;
        for &h in comp {
            if h.glyph != BLANK_HEAD_GLYPH {
                non_blank_buf[nb_len] = h;
                nb_len += 1;
            }
        }
        &mut non_blank_buf[..nb_len]
    } else {
        nb_vec = comp.iter().copied().filter(|h| h.glyph != BLANK_HEAD_GLYPH).collect();
        &mut nb_vec
    };

    if non_blank.is_empty() {
        let keep_idx = comp.iter().min_by_key(|h| (h.y, h.x, h.idx)).unwrap().idx;
        for h in comp {
            if h.idx != keep_idx {
                rewritten[h.idx] = Rewrite::Delete;
                *any_rewritten = true;
            }
        }
        return;
    }

    for h in comp {
        if h.glyph == BLANK_HEAD_GLYPH {
            rewritten[h.idx] = Rewrite::Delete;
            *any_rewritten = true;
        }
    }
    if non_blank.len() == 1 {
        return;
    }

    let host = *non_blank.iter().min_by_key(|h| (host_priority(**h), h.y, h.x)).unwrap();
    non_blank.sort_by_key(|h| (h.glyph, h.y, h.x));
    let mut seen_buf = [0usize; 16];
    seen_buf[0] = host.glyph;
    let mut seen_len = 1usize;
    let mut seen_extra: Vec<usize> = Vec::new();
    for &h in non_blank.iter() {
        if h.idx == host.idx {
            continue;
        }
        if seen_buf[..seen_len].contains(&h.glyph) || seen_extra.contains(&h.glyph) {
            rewritten[h.idx] = Rewrite::Delete;
            *any_rewritten = true;
            continue;
        }
        if seen_len < 16 {
            seen_buf[seen_len] = h.glyph;
            seen_len += 1;
        } else {
            seen_extra.push(h.glyph);
        }
        if let Some((bare, dx, dy)) = decomposition_by_glyph(h.glyph) {
            rewritten[h.idx] = Rewrite::Replace(build_symbol_from_key(g, bare, host.hx + dx, host.hy + dy));
            *any_rewritten = true;
        }
    }
}

/// Only invoked when `head_count >= 2 || has_blank`.
#[inline(never)]
fn normalize_colocated_faces_slow(
    g: &Glyphs,
    symbols: &mut SmallBuf<Symbol>,
    prov: &mut SmallBuf<ProvEntry>,
    has_blank: bool,
) -> bool {
    let n = symbols.len();
    let mut heads_buf = [HeadNode { idx: 0, key: [0; 6], base: 0, glyph: 0, x: 0, y: 0, hx: 0, hy: 0 }; 16];
    let mut heads_len = 0usize;
    let mut heads_overflow: Vec<HeadNode> = Vec::new();

    for (idx, s) in symbols.as_slice().iter().enumerate() {
        if !s.is_head() {
            continue;
        }
        let glyph = usize::from(s.glyph);
        let (hdx, hdy) = head_circle_offset_by_glyph(glyph).unwrap();
        let (x, y) = (i32::from(s.x), i32::from(s.y));
        let node = HeadNode { idx, key: s.key, base: s.base, glyph, x, y, hx: x + hdx, hy: y + hdy };
        if heads_overflow.is_empty() && heads_len < 16 {
            heads_buf[heads_len] = node;
            heads_len += 1;
        } else {
            if heads_overflow.is_empty() {
                heads_overflow.extend_from_slice(&heads_buf[..heads_len]);
            }
            heads_overflow.push(node);
        }
    }

    let heads: &[HeadNode] = if heads_overflow.is_empty() { &heads_buf[..heads_len] } else { &heads_overflow };
    let mut has_prov = false;

    if heads.len() >= 2 {
        let mut any_close = false;
        'pair: for i in 0..heads.len() - 1 {
            let (ax, ay) = (heads[i].hx, heads[i].hy);
            for h in &heads[i + 1..] {
                if (ax - h.hx).abs() <= 1 && (ay - h.hy).abs() <= 1 {
                    any_close = true;
                    break 'pair;
                }
            }
        }
        if any_close {
            let mut rew_stack = [Rewrite::Keep; STACK_CAP];
            let mut rew_heap: Vec<Rewrite>;
            let rewritten: &mut [Rewrite] = if n <= STACK_CAP {
                &mut rew_stack[..n]
            } else {
                rew_heap = vec![Rewrite::Keep; n];
                &mut rew_heap
            };
            let mut any_rewritten = false;
            for_each_anchor_component(heads, |h| (h.hx, h.hy), 2, |comp| {
                rewrite_head_group(g, comp, rewritten, &mut any_rewritten);
            });
            if any_rewritten {
                let mut rp_stack = [ProvEntry::UNCHANGED; STACK_CAP];
                let mut rp_heap: Vec<ProvEntry>;
                let rewritten_prov: &mut [ProvEntry] = if n <= STACK_CAP {
                    &mut rp_stack[..n]
                } else {
                    rp_heap = vec![ProvEntry::UNCHANGED; n];
                    &mut rp_heap
                };
                let s_slice = symbols.as_slice();
                for idx in 0..n {
                    if matches!(rewritten[idx], Rewrite::Replace(_)) {
                        rewritten_prov[idx] = ProvEntry::one(s_slice[idx]);
                    }
                }
                apply_rewrites_in_place(symbols, rewritten, prov, &mut has_prov, rewritten_prov);
            }
        }
    }

    if has_blank {
        promote_blank_heads(g, symbols, prov, &mut has_prov);
    }
    has_prov
}

/// Assign `(grp_y, grp_x, sub)` in-place on face symbols. Returns `true` if face grouping is active.
fn assign_face_groups(symbols: &mut [Symbol]) -> bool {
    let mut face_count = 0usize;
    let mut head_count = 0usize;
    let mut first_head_idx = 0usize;
    for (idx, s) in symbols.iter().enumerate() {
        if s.cat() == 0 {
            face_count += 1;
            if s.is_head() || s.base == 0x2ff {
                if head_count == 0 {
                    first_head_idx = idx;
                }
                head_count += 1;
            }
        }
    }
    if face_count < 2 || head_count == 0 {
        return false;
    }

    // Fast path for the ~90% common face case: exactly 1 head anchor + bare markers.
    if head_count == 1 {
        let hs = symbols[first_head_idx];
        let (hdx, hdy) = if hs.is_head() {
            head_circle_offset_by_glyph(usize::from(hs.glyph)).unwrap()
        } else {
            (0, 0)
        };
        let gx = hs.x + hdx as i16;
        let gy = hs.y + hdy as i16;
        for (idx, s) in symbols.iter_mut().enumerate() {
            if s.cat() == 0 {
                s.grp_x = gx;
                s.grp_y = gy;
                s.sub = if idx == first_head_idx {
                    if u32::from(s.base) <= HEAD_SHAPE_MAX { 0 } else { 1 }
                } else {
                    2
                };
            }
        }
        return true;
    }

    assign_face_groups_multi(symbols)
}

#[inline(never)]
fn assign_face_groups_multi(symbols: &mut [Symbol]) -> bool {
    let mut raw_buf = [(0usize, 0i32, 0i32, 0i32, 0i32); 16];
    let mut raw_len = 0usize;
    let mut raw_overflow: Vec<(usize, i32, i32, i32, i32)> = Vec::new();

    for (idx, s) in symbols.iter().enumerate() {
        if s.cat() != 0 {
            continue;
        }
        let (sx, sy) = (i32::from(s.x), i32::from(s.y));
        let item = if s.is_head() {
            let (hdx, hdy) = head_circle_offset_by_glyph(usize::from(s.glyph)).unwrap();
            Some((idx, sy + hdy, sx + hdx, 2 * (sx + hdx) + 36, 2 * (sy + hdy) + 36))
        } else if s.base == 0x2ff {
            Some((idx, sy, sx, 2 * sx + i32::from(s.w), 2 * sy + i32::from(s.h)))
        } else {
            None
        };
        if let Some(it) = item {
            if raw_overflow.is_empty() && raw_len < 16 {
                raw_buf[raw_len] = it;
                raw_len += 1;
            } else {
                if raw_overflow.is_empty() {
                    raw_overflow.extend_from_slice(&raw_buf[..raw_len]);
                }
                raw_overflow.push(it);
            }
        }
    }

    let raw_heads: &[(usize, i32, i32, i32, i32)] =
        if raw_overflow.is_empty() { &raw_buf[..raw_len] } else { &raw_overflow };

    let mut anchors_buf = [(0i32, 0i32, 0i32, 0i32); 16];
    let mut anchors_len = 0usize;
    let mut anchors_overflow: Vec<(i32, i32, i32, i32)> = Vec::new();

    for s in symbols.iter_mut() {
        if s.cat() == 0 {
            s.sub = 2;
        }
    }

    for_each_anchor_component(raw_heads, |h| (h.2, h.1), 1, |comp| {
        let rep = *comp.iter().min_by_key(|h| (h.1, h.2)).unwrap();
        let a = (rep.1, rep.2, rep.3, rep.4);
        if anchors_overflow.is_empty() && anchors_len < 16 {
            anchors_buf[anchors_len] = a;
            anchors_len += 1;
        } else {
            if anchors_overflow.is_empty() {
                anchors_overflow.extend_from_slice(&anchors_buf[..anchors_len]);
            }
            anchors_overflow.push(a);
        }
        for &h in comp {
            let s = &mut symbols[h.0];
            s.grp_y = rep.1 as i16;
            s.grp_x = rep.2 as i16;
            s.sub = if u32::from(s.base) <= HEAD_SHAPE_MAX { 0 } else { 1 };
        }
    });

    let anchors: &[(i32, i32, i32, i32)] =
        if anchors_overflow.is_empty() { &anchors_buf[..anchors_len] } else { &anchors_overflow };

    for s in symbols.iter_mut() {
        if s.cat() == 0 && s.sub == 2 {
            if anchors.len() == 1 {
                s.grp_y = anchors[0].0 as i16;
                s.grp_x = anchors[0].1 as i16;
            } else {
                let b2x = 2 * i32::from(s.x) + i32::from(s.w);
                let b2y = 2 * i32::from(s.y) + i32::from(s.h);
                let best = anchors
                    .iter()
                    .min_by_key(|a| {
                        let dx = i64::from(b2x - a.2);
                        let dy = i64::from(b2y - a.3);
                        (dx * dx + dy * dy, a.0, a.1)
                    })
                    .unwrap();
                s.grp_y = best.0 as i16;
                s.grp_x = best.1 as i16;
            }
        }
    }
    true
}

#[inline]
fn raw_pair_order_matters(g: &Glyphs, si: &Symbol, pi: &ProvEntry, sj: &Symbol, pj: &ProvEntry) -> bool {
    if pi.count == 0 && pj.count == 0 {
        return true;
    }
    let def_i = [*si];
    let def_j = [*sj];
    let raw_i = if pi.count > 0 { &pi.raw[..usize::from(pi.count)] } else { &def_i[..] };
    let raw_j = if pj.count > 0 { &pj.raw[..usize::from(pj.count)] } else { &def_j[..] };
    for a in raw_i {
        for b in raw_j {
            if glyphs_order_matters(g, a, b) {
                return true;
            }
        }
    }
    false
}

/// Fast inline insertion sort for tiny slices (`n <= 16`, >98% of signs), precomputing the packed key once.
#[inline]
fn sort_slice_no_edges(symbols: &mut [Symbol], grouped: bool) {
    let n = symbols.len();
    if n <= 16 {
        if grouped {
            let mut keys = [0u128; 16];
            for i in 0..n {
                keys[i] = symbols[i].sort_key_grouped();
            }
            for i in 1..n {
                let k = keys[i];
                if k < keys[i - 1] {
                    let s = symbols[i];
                    let mut j = i;
                    while j > 0 && k < keys[j - 1] {
                        keys[j] = keys[j - 1];
                        symbols[j] = symbols[j - 1];
                        j -= 1;
                    }
                    keys[j] = k;
                    symbols[j] = s;
                }
            }
        } else {
            let mut keys = [0u64; 16];
            for i in 0..n {
                keys[i] = symbols[i].sort_key_simple();
            }
            for i in 1..n {
                let k = keys[i];
                if k < keys[i - 1] {
                    let s = symbols[i];
                    let mut j = i;
                    while j > 0 && k < keys[j - 1] {
                        keys[j] = keys[j - 1];
                        symbols[j] = symbols[j - 1];
                        j -= 1;
                    }
                    keys[j] = k;
                    symbols[j] = s;
                }
            }
        }
        return;
    }
    if grouped {
        symbols.sort_unstable_by_key(|s| s.sort_key_grouped());
    } else {
        symbols.sort_unstable_by_key(|s| s.sort_key_simple());
    }
}

#[inline(never)]
fn toposort_u64(symbols: &mut [Symbol], adj: &[u64; 64], indegree: &mut [u8; 64], grouped: bool) {
    let n = symbols.len();
    let mut ready = 0u64;
    for (i, &deg) in indegree.iter().enumerate().take(n) {
        if deg == 0 {
            ready |= 1u64 << i;
        }
    }
    let mut order = [Symbol::ZERO; 64];
    if grouped {
        let mut keys = [0u128; 64];
        for i in 0..n {
            keys[i] = symbols[i].sort_key_grouped();
        }
        for slot in &mut order[..n] {
            let mut rem = ready;
            let mut chosen = rem.trailing_zeros() as usize;
            let mut chosen_key = keys[chosen];
            rem &= rem - 1;
            while rem != 0 {
                let idx = rem.trailing_zeros() as usize;
                let k = keys[idx];
                if k < chosen_key {
                    chosen = idx;
                    chosen_key = k;
                }
                rem &= rem - 1;
            }
            ready &= !(1u64 << chosen);
            *slot = symbols[chosen];
            let mut succ = adj[chosen];
            while succ != 0 {
                let j = succ.trailing_zeros() as usize;
                indegree[j] -= 1;
                if indegree[j] == 0 {
                    ready |= 1u64 << j;
                }
                succ &= succ - 1;
            }
        }
    } else {
        let mut keys = [0u64; 64];
        for i in 0..n {
            keys[i] = symbols[i].sort_key_simple();
        }
        for slot in &mut order[..n] {
            let mut rem = ready;
            let mut chosen = rem.trailing_zeros() as usize;
            let mut chosen_key = keys[chosen];
            rem &= rem - 1;
            while rem != 0 {
                let idx = rem.trailing_zeros() as usize;
                let k = keys[idx];
                if k < chosen_key {
                    chosen = idx;
                    chosen_key = k;
                }
                rem &= rem - 1;
            }
            ready &= !(1u64 << chosen);
            *slot = symbols[chosen];
            let mut succ = adj[chosen];
            while succ != 0 {
                let j = succ.trailing_zeros() as usize;
                indegree[j] -= 1;
                if indegree[j] == 0 {
                    ready |= 1u64 << j;
                }
                succ &= succ - 1;
            }
        }
    }
    symbols.copy_from_slice(&order[..n]);
}

fn sort_canonical_in_place(g: &Glyphs, symbols: &mut [Symbol], prov: Option<&[ProvEntry]>) {
    let n = symbols.len();
    if n <= 1 {
        return;
    }

    let grouped = assign_face_groups(symbols);

    let any_white = symbols.iter().any(|s| s.has_white());
    if !any_white {
        sort_slice_no_edges(symbols, grouped);
        return;
    }

    if n <= 64 {
        let mut first_edge: Option<(usize, usize)> = None;
        'scan: for i in 0..n - 1 {
            let si = &symbols[i];
            let si_w = si.has_white();
            let (ax, ay, ar, ab) = (
                i32::from(si.x),
                i32::from(si.y),
                i32::from(si.x) + i32::from(si.w),
                i32::from(si.y) + i32::from(si.h),
            );
            for j in i + 1..n {
                let sj = &symbols[j];
                if (si_w || sj.has_white())
                    && ax < i32::from(sj.x) + i32::from(sj.w)
                    && i32::from(sj.x) < ar
                    && ay < i32::from(sj.y) + i32::from(sj.h)
                    && i32::from(sj.y) < ab
                    && glyphs_order_matters(g, si, sj)
                {
                    let keep = match prov {
                        None => true,
                        Some(p) => raw_pair_order_matters(g, si, &p[i], sj, &p[j]),
                    };
                    if keep {
                        first_edge = Some((i, j));
                        break 'scan;
                    }
                }
            }
        }
        let Some((fi, fj)) = first_edge else {
            sort_slice_no_edges(symbols, grouped);
            return;
        };

        let mut adj = [0u64; 64];
        let mut indegree = [0u8; 64];
        adj[fi] |= 1u64 << fj;
        indegree[fj] += 1;
        for i in fi..n - 1 {
            let si = &symbols[i];
            let si_w = si.has_white();
            let j_start = if i == fi { fj + 1 } else { i + 1 };
            for j in j_start..n {
                let sj = &symbols[j];
                if (si_w || sj.has_white()) && glyphs_order_matters(g, si, sj) {
                    let keep = match prov {
                        None => true,
                        Some(p) => raw_pair_order_matters(g, si, &p[i], sj, &p[j]),
                    };
                    if keep {
                        adj[i] |= 1u64 << j;
                        indegree[j] += 1;
                    }
                }
            }
        }
        toposort_u64(symbols, &adj, &mut indegree, grouped);
        return;
    }

    let mut successors: Option<Vec<Vec<usize>>> = None;
    let mut indegree: Vec<u32> = Vec::new();
    for i in 0..n - 1 {
        let si = &symbols[i];
        for j in i + 1..n {
            let sj = &symbols[j];
            if (si.has_white() || sj.has_white()) && glyphs_order_matters(g, si, sj) {
                let keep = match prov {
                    None => true,
                    Some(p) => raw_pair_order_matters(g, si, &p[i], sj, &p[j]),
                };
                if keep {
                    let succ = successors.get_or_insert_with(|| {
                        indegree = vec![0u32; n];
                        vec![Vec::new(); n]
                    });
                    succ[i].push(j);
                    indegree[j] += 1;
                }
            }
        }
    }
    let Some(successors) = successors else {
        sort_slice_no_edges(symbols, grouped);
        return;
    };
    let mut placed = vec![false; n];
    let mut ordered = Vec::with_capacity(n);
    for _ in 0..n {
        let chosen = (0..n)
            .filter(|&i| !placed[i] && indegree[i] == 0)
            .min_by_key(|&i| (symbols[i].sort_key_grouped(), i))
            .unwrap();
        placed[chosen] = true;
        ordered.push(symbols[chosen]);
        for &j in &successors[chosen] {
            indegree[j] -= 1;
        }
    }
    symbols.copy_from_slice(&ordered);
}

#[inline]
fn parse_and_normalize_into(
    g: &Glyphs,
    fsw: &str,
    symbols: &mut SmallBuf<Symbol>,
    prov: &mut SmallBuf<ProvEntry>,
) -> Result<(u8, bool), CanonicalizeError> {
    let mut head_count = 0usize;
    let mut has_blank = false;
    let mut err: Option<CanonicalizeError> = None;

    let box_letter = scan_fsw_sign(fsw, |key, base, glyph, x, y| {
        if err.is_some() {
            return;
        }
        match build_symbol(g, key, base, glyph, x, y) {
            Ok(sym) => {
                if sym.is_head() {
                    head_count += 1;
                    if glyph == BLANK_HEAD_GLYPH {
                        has_blank = true;
                    }
                }
                symbols.push(sym);
            }
            Err(e) => err = Some(e),
        }
    });
    if let Some(e) = err {
        return Err(e);
    }

    let has_prov = if symbols.len() >= 2 && (head_count >= 2 || has_blank) {
        normalize_colocated_faces_slow(g, symbols, prov, has_blank)
    } else {
        false
    };
    Ok((box_letter, has_prov))
}

/// Return `(box_letter, canonically_ordered_symbols)` WITHOUT bbox re-centering or clamping.
pub fn canonical_order_raw(fsw: &str) -> Result<(u8, Vec<Placed>), CanonicalizeError> {
    if !fsw.is_ascii() {
        return Err(CanonicalizeError::NonAscii);
    }
    let g = glyphs();
    let mut symbols = SmallBuf::new();
    let mut prov = SmallBuf::new();
    let (box_letter, has_prov) = parse_and_normalize_into(g, fsw, &mut symbols, &mut prov)?;
    sort_canonical_in_place(g, symbols.as_mut_slice(), has_prov.then(|| prov.as_slice()));
    let ordered = symbols
        .as_slice()
        .iter()
        .map(|s| (s.key, i32::from(s.x), i32::from(s.y)))
        .collect();
    Ok((box_letter, ordered))
}

fn canonicalize_sign_into(g: &Glyphs, fsw: &str, out: &mut Vec<u8>) -> Result<(), CanonicalizeError> {
    let mut symbols = SmallBuf::new();
    let mut prov = SmallBuf::new();
    let (box_letter, has_prov) = parse_and_normalize_into(g, fsw, &mut symbols, &mut prov)?;
    if symbols.is_empty() {
        out.extend_from_slice(fsw.as_bytes());
        return Ok(());
    }

    let syms = symbols.as_mut_slice();
    let (mut left_all, mut top_all, mut right_all, mut bottom_all) = (i32::MAX, i32::MAX, i32::MIN, i32::MIN);
    let (mut face_left, mut face_right) = (i32::MAX, i32::MIN);
    let (mut body_top, mut body_bottom) = (i32::MAX, i32::MIN);
    for s in syms.iter() {
        let sx = i32::from(s.x);
        let sy = i32::from(s.y);
        let r = sx + i32::from(s.w);
        let b = sy + i32::from(s.h);
        if sx < left_all { left_all = sx; }
        if sy < top_all { top_all = sy; }
        if r > right_all { right_all = r; }
        if b > bottom_all { bottom_all = b; }
        if s.cat() == 0 {
            if sx < face_left { face_left = sx; }
            if r > face_right { face_right = r; }
            if sy < body_top { body_top = sy; }
            if b > body_bottom { body_bottom = b; }
        } else if (0x2ff..=0x375).contains(&u32::from(s.base)) {
            if sy < body_top { body_top = sy; }
            if b > body_bottom { body_bottom = b; }
        }
    }
    let (cx_left, cx_right) = if face_right >= face_left { (face_left, face_right) } else { (left_all, right_all) };
    let (cy_top, cy_bottom) = if body_bottom >= body_top { (body_top, body_bottom) } else { (top_all, bottom_all) };
    let (off_x, off_y) = (((cx_left + cx_right) >> 1) - 500, ((cy_top + cy_bottom) >> 1) - 500);

    let box_x = right_all - off_x;
    let box_y = bottom_all - off_y;
    let min_x = left_all - off_x;
    let min_y = top_all - off_y;
    let clamp = min_x < 250 || min_y < 250 || box_x > 750 || box_y > 750;
    let fix = |v: i32| if clamp { v.clamp(250, 749) } else { v };

    sort_canonical_in_place(g, syms, has_prov.then(|| prov.as_slice()));

    out.reserve(8 + syms.len() * 13);
    out.push(box_letter);
    push_bytes_3digits(out, fix(box_x));
    out.push(b'x');
    push_bytes_3digits(out, fix(box_y));
    for sym in syms.iter() {
        out.extend_from_slice(&sym.key);
        push_bytes_3digits(out, fix(i32::from(sym.x) - off_x));
        out.push(b'x');
        push_bytes_3digits(out, fix(i32::from(sym.y) - off_y));
    }
    Ok(())
}

/// Canonicalize one or more whitespace-separated ASCII FSW signs.
pub fn canonicalize(fsw: &str) -> Result<String, CanonicalizeError> {
    if !fsw.is_ascii() {
        return Err(CanonicalizeError::NonAscii);
    }
    let g = glyphs();
    let mut parts = fsw.split(py_space).filter(|s| !s.is_empty());
    let Some(first) = parts.next() else {
        return Ok(String::new());
    };
    let mut out = Vec::with_capacity(fsw.len() + 8);
    canonicalize_sign_into(g, first, &mut out)?;
    for part in parts {
        out.push(b' ');
        canonicalize_sign_into(g, part, &mut out)?;
    }
    // SAFETY: `fsw.is_ascii()` was checked above and every emitted byte is ASCII (`0x20..=0x7a`).
    Ok(unsafe { String::from_utf8_unchecked(out) })
}
