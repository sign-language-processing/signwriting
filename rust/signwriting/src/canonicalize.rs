//! Canonical FSW rewriting: co-located face normalization, per-head face grouping,
//! z-order-preserving topological sort, face/trunk centering, and tight sign box.

use std::fmt;

use crate::face_data::{bare_to_heads, decomposition, head_circle_offset};
use crate::formats::{fsw_to_sign, hex_digit, push_u32_3digits, py_space, Placed};
use crate::glyphs::{any_order_conflict, any_pixel, glyphs, parse_key, Glyphs};

const HEAD_SHAPE_MAX: u32 = 0x309;
const PROMOTE_TOLERANCE_PX: i32 = 1;
const BLANK_HEAD: [u8; 6] = *b"S2ff00";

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

#[derive(Clone, Copy)]
struct Symbol {
    key: [u8; 6],
    base: u32,
    glyph: usize,
    x: i32,
    y: i32,
    w: i32,
    h: i32,
    has_white: bool,
    cat: u8,
    grp_y: i32,
    grp_x: i32,
    sub: u8,
}

impl Symbol {
    #[inline]
    fn sort_key(&self) -> (u8, i32, i32, u8, i32, i32, [u8; 6]) {
        (self.cat, self.grp_y, self.grp_x, self.sub, self.y, self.x, self.key)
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

#[inline]
fn category_rank(base: u32) -> u8 {
    match base {
        0x2ff..=0x36c => 0,
        0x36d.. => 1,
        ..=0x204 => 2,
        0x205..=0x220 => 3,
        _ => 4,
    }
}

#[inline]
fn key_base(key: &[u8; 6]) -> u32 {
    let digit = |i: usize| hex_digit(key[i]).unwrap();
    (digit(1) << 8) | (digit(2) << 4) | digit(3)
}

#[inline]
fn make_symbol(g: &Glyphs, (key, x, y): Placed) -> Result<Symbol, CanonicalizeError> {
    let digit = |i: usize| hex_digit(key[i]).unwrap();
    let base = (digit(1) << 8) | (digit(2) << 4) | digit(3);
    let glyph = ((base - 0x100) * 96 + digit(4) * 16 + digit(5)) as usize;
    if glyph + 1 >= 0x10000 {
        return Err(CanonicalizeError::GlyphOutOfRange);
    }
    let (w, h, has_white) = g.size_and_white(glyph);
    let cat = category_rank(base);
    Ok(Symbol { key, base, glyph, x, y, w, h, has_white, cat, grp_y: y, grp_x: x, sub: 0 })
}

#[inline]
fn symbol_from_str(g: &Glyphs, sym: &str, x: i32, y: i32) -> Result<Symbol, CanonicalizeError> {
    let bytes = sym.as_bytes();
    let (base, glyph) = parse_key(bytes).ok_or(CanonicalizeError::InvalidSymbol)?;
    if glyph + 1 >= 0x10000 {
        return Err(CanonicalizeError::GlyphOutOfRange);
    }
    let key: [u8; 6] = bytes.try_into().unwrap();
    let (w, h, has_white) = g.size_and_white(glyph);
    let cat = category_rank(base);
    Ok(Symbol { key, base, glyph, x, y, w, h, has_white, cat, grp_y: y, grp_x: x, sub: 0 })
}

#[inline]
fn glyphs_share_ink(g: &Glyphs, a: &Symbol, b: &Symbol) -> bool {
    if a.x >= b.x + b.w || b.x >= a.x + a.w || a.y >= b.y + b.h || b.y >= a.y + a.h {
        return false;
    }
    let (ia, ib) = (g.ink(a.glyph, a.x, a.y), g.ink(b.glyph, b.x, b.y));
    let both = (a.x.max(b.x), a.y.max(b.y), (a.x + a.w).min(b.x + b.w), (a.y + a.h).min(b.y + b.h));
    any_pixel(&ia, &ib, both, |la, wa, lb, wb| (la | wa) & (lb | wb))
}

#[inline]
fn glyphs_order_matters(g: &Glyphs, a: &Symbol, b: &Symbol) -> bool {
    if !(a.has_white || b.has_white) {
        return false;
    }
    if a.x >= b.x + b.w || b.x >= a.x + a.w || a.y >= b.y + b.h || b.y >= a.y + a.h {
        return false;
    }
    let (ia, ib) = (g.ink(a.glyph, a.x, a.y), g.ink(b.glyph, b.x, b.y));
    let both = (a.x.max(b.x), a.y.max(b.y), (a.x + a.w).min(b.x + b.w), (a.y + a.h).min(b.y + b.h));
    any_order_conflict(&ia, a.has_white, &ib, b.has_white, both)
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
fn placed_order_matters(g: &Glyphs, a: Placed, b: Placed) -> Result<bool, CanonicalizeError> {
    Ok(glyphs_order_matters(g, &make_symbol(g, a)?, &make_symbol(g, b)?))
}

fn host_priority(key: &[u8; 6]) -> (u8, [u8; 6]) {
    if decomposition(key).is_none() {
        return (0, *key);
    }
    if key_base(key) <= HEAD_SHAPE_MAX {
        return (1, *key);
    }
    (2, *key)
}

/// Visit each connected component under `±1 px` Chebyshev distance without per-component Vec allocations
/// in the common `m <= 32` case.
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
            for v in 0..m {
                if !visited[v] {
                    let (vx, vy) = coords(&nodes[v]);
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

type Provenance = Vec<Option<Vec<Placed>>>;

#[derive(Clone, Copy)]
enum Rewrite {
    Keep,
    Delete,
    Replace(Placed),
}

fn apply_rewrites(
    matches: &[Placed],
    rewritten: &[Rewrite],
    provenance: Provenance,
    mut rewritten_prov: Vec<Option<Vec<Placed>>>,
) -> (Vec<Placed>, Provenance) {
    let mut out = Vec::with_capacity(matches.len());
    let mut out_prov = Vec::with_capacity(matches.len());
    for (idx, (&item, prov)) in matches.iter().zip(provenance).enumerate() {
        match rewritten[idx] {
            Rewrite::Keep => {
                out.push(item);
                out_prov.push(prov);
            }
            Rewrite::Delete => {}
            Rewrite::Replace(rep) => {
                out.push(rep);
                out_prov.push(rewritten_prov[idx].take());
            }
        }
    }
    (out, out_prov)
}

fn promotion_slot(g: &Glyphs, matches: &[Placed], bi: usize, j: usize) -> Result<Option<usize>, CanonicalizeError> {
    let (lo, hi) = if bi < j { (bi, j) } else { (j, bi) };
    if hi - lo <= 1 {
        return Ok(Some(bi));
    }
    let blank = make_symbol(g, matches[bi])?;
    let bare = make_symbol(g, matches[j])?;
    let mut blank_blocked = false;
    let mut bare_blocked = false;
    for &k in &matches[lo + 1..hi] {
        let ks = make_symbol(g, k)?;
        blank_blocked = blank_blocked || glyphs_order_matters(g, &blank, &ks);
        bare_blocked = bare_blocked || glyphs_order_matters(g, &bare, &ks);
        if blank_blocked && bare_blocked {
            return Ok(None);
        }
    }
    Ok(Some(if bare_blocked { j } else { bi }))
}

fn promote_blank_heads(
    g: &Glyphs,
    matches: Vec<Placed>,
    provenance: Option<Provenance>,
) -> Result<(Vec<Placed>, Option<Provenance>), CanonicalizeError> {
    let mut blank_heads: Vec<(i32, i32, usize)> = matches
        .iter()
        .enumerate()
        .filter_map(|(bi, &(key, hx, hy))| (key == BLANK_HEAD).then_some((hy, hx, bi)))
        .collect();
    if blank_heads.is_empty() {
        return Ok((matches, provenance));
    }
    blank_heads.sort_unstable();

    let n = matches.len();
    let mut promoted = vec![Rewrite::Keep; n];
    let mut promoted_prov: Vec<Option<Vec<Placed>>> = vec![None; n];
    let mut used_bare = vec![false; n];
    let mut any_promoted = false;

    for (hy, hx, bi) in blank_heads {
        let mut best: Option<([u8; 6], i32, i32, usize, usize)> = None;
        for (j, &(bsym, bx, by)) in matches.iter().enumerate() {
            if j == bi || used_bare[j] {
                continue;
            }
            for &(head_sym, dx, dy) in bare_to_heads(&bsym) {
                if ((hx + dx) - bx).abs() <= PROMOTE_TOLERANCE_PX && ((hy + dy) - by).abs() <= PROMOTE_TOLERANCE_PX {
                    if let Some(slot) = promotion_slot(g, &matches, bi, j)? {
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
            let (hdx, hdy) = head_circle_offset(&head_sym).unwrap();
            promoted[slot] = Rewrite::Replace((head_sym, hx - hdx, hy - hdy));
            promoted[other] = Rewrite::Delete;
            let mut merged = match provenance.as_ref().and_then(|p| p[bi].as_ref()) {
                Some(v) => v.clone(),
                None => vec![matches[bi]],
            };
            match provenance.as_ref().and_then(|p| p[j].as_ref()) {
                Some(v) => merged.extend_from_slice(v),
                None => merged.push(matches[j]),
            }
            promoted_prov[slot] = Some(merged);
            used_bare[j] = true;
            any_promoted = true;
        }
    }

    if !any_promoted {
        return Ok((matches, provenance));
    }
    let base_prov = provenance.unwrap_or_else(|| vec![None; n]);
    let (out, out_prov) = apply_rewrites(&matches, &promoted, base_prov, promoted_prov);
    Ok((out, Some(out_prov)))
}

#[derive(Clone, Copy)]
struct HeadNode {
    idx: usize,
    key: [u8; 6],
    x: i32,
    y: i32,
    hx: i32,
    hy: i32,
}

fn rewrite_head_group(comp: &[HeadNode], rewritten: &mut [Rewrite], any_rewritten: &mut bool) {
    let mut non_blank_buf = [comp[0]; 16];
    let mut nb_vec: Vec<HeadNode>;
    let non_blank: &mut [HeadNode] = if comp.len() <= 16 {
        let mut nb_len = 0;
        for &h in comp {
            if h.key != BLANK_HEAD {
                non_blank_buf[nb_len] = h;
                nb_len += 1;
            }
        }
        &mut non_blank_buf[..nb_len]
    } else {
        nb_vec = comp.iter().copied().filter(|h| h.key != BLANK_HEAD).collect();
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
        if h.key == BLANK_HEAD {
            rewritten[h.idx] = Rewrite::Delete;
            *any_rewritten = true;
        }
    }
    if non_blank.len() == 1 {
        return;
    }

    let host = *non_blank.iter().min_by_key(|h| (host_priority(&h.key), h.y, h.x)).unwrap();
    non_blank.sort_by_key(|h| (h.key, h.y, h.x));
    let mut seen_buf = [[0u8; 6]; 16];
    seen_buf[0] = host.key;
    let mut seen_len = 1usize;
    let mut seen_extra: Vec<[u8; 6]> = Vec::new();
    for &h in non_blank.iter() {
        if h.idx == host.idx {
            continue;
        }
        let already = seen_buf[..seen_len].contains(&h.key) || seen_extra.contains(&h.key);
        if already {
            rewritten[h.idx] = Rewrite::Delete;
            *any_rewritten = true;
            continue;
        }
        if seen_len < 16 {
            seen_buf[seen_len] = h.key;
            seen_len += 1;
        } else {
            seen_extra.push(h.key);
        }
        if let Some((bare, dx, dy)) = decomposition(&h.key) {
            rewritten[h.idx] = Rewrite::Replace((bare, host.hx + dx, host.hy + dy));
            *any_rewritten = true;
        }
    }
}

fn normalize_colocated_faces(
    g: &Glyphs,
    mut matches: Vec<Placed>,
) -> Result<(Vec<Placed>, Option<Provenance>), CanonicalizeError> {
    if matches.len() < 2 {
        return Ok((matches, None));
    }

    // Stack-allocated head buffer for the 99.99% case (<= 16 head symbols in one sign).
    let mut heads_buf = [HeadNode { idx: 0, key: [0; 6], x: 0, y: 0, hx: 0, hy: 0 }; 16];
    let mut heads_len = 0usize;
    let mut heads_overflow: Vec<HeadNode> = Vec::new();
    let mut has_blank = false;

    for (idx, &(key, x, y)) in matches.iter().enumerate() {
        if let Some((hdx, hdy)) = head_circle_offset(&key) {
            let node = HeadNode { idx, key, x, y, hx: x + hdx, hy: y + hdy };
            if heads_overflow.is_empty() && heads_len < 16 {
                heads_buf[heads_len] = node;
                heads_len += 1;
            } else {
                if heads_overflow.is_empty() {
                    heads_overflow.extend_from_slice(&heads_buf[..heads_len]);
                }
                heads_overflow.push(node);
            }
            if key == BLANK_HEAD {
                has_blank = true;
            }
        }
    }

    let heads: &[HeadNode] = if heads_overflow.is_empty() { &heads_buf[..heads_len] } else { &heads_overflow };
    if heads.len() < 2 && !has_blank {
        return Ok((matches, None));
    }

    let mut provenance: Option<Provenance> = None;
    if heads.len() >= 2 {
        // Fast check: do any two heads actually sit within ±1 px? If not, skip allocating `rewritten`.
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
            let mut rewritten = vec![Rewrite::Keep; matches.len()];
            let mut any_rewritten = false;
            for_each_anchor_component(heads, |h| (h.hx, h.hy), 2, |comp| {
                rewrite_head_group(comp, &mut rewritten, &mut any_rewritten);
            });
            if any_rewritten {
                let rewritten_prov: Vec<Option<Vec<Placed>>> = rewritten
                    .iter()
                    .enumerate()
                    .map(|(idx, r)| matches!(r, Rewrite::Replace(_)).then(|| vec![matches[idx]]))
                    .collect();
                let base_prov = vec![None; matches.len()];
                let (next, prov) = apply_rewrites(&matches, &rewritten, base_prov, rewritten_prov);
                matches = next;
                provenance = Some(prov);
            }
        }
    }

    if has_blank {
        promote_blank_heads(g, matches, provenance)
    } else {
        Ok((matches, provenance))
    }
}

/// Assign `(grp_y, grp_x, sub)` in-place on face symbols so each head finishes completely
/// (circle first, then its bare markers) before the next head begins.
fn assign_face_groups(symbols: &mut [Symbol]) {
    let mut face_count = 0usize;
    for s in symbols.iter() {
        if s.cat == 0 {
            face_count += 1;
        }
    }
    if face_count < 2 {
        return;
    }

    // (idx, cy, cx, c2x, c2y)
    let mut raw_buf = [(0usize, 0i32, 0i32, 0i32, 0i32); 16];
    let mut raw_len = 0usize;
    let mut raw_overflow: Vec<(usize, i32, i32, i32, i32)> = Vec::new();

    for (idx, s) in symbols.iter().enumerate() {
        if s.cat != 0 {
            continue;
        }
        let item = if let Some((hdx, hdy)) = head_circle_offset(&s.key) {
            Some((idx, s.y + hdy, s.x + hdx, 2 * (s.x + hdx) + 36, 2 * (s.y + hdy) + 36))
        } else if s.key.starts_with(b"S2ff") {
            Some((idx, s.y, s.x, 2 * s.x + s.w, 2 * s.y + s.h))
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
    if raw_heads.is_empty() {
        return;
    }

    let mut anchors_buf = [(0i32, 0i32, 0i32, 0i32); 16];
    let mut anchors_len = 0usize;
    let mut anchors_overflow: Vec<(i32, i32, i32, i32)> = Vec::new();

    // Mark all face symbols initially as bare (`sub = 2`); heads get overwritten with `sub = 0 | 1`.
    for s in symbols.iter_mut() {
        if s.cat == 0 {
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
            s.grp_y = rep.1;
            s.grp_x = rep.2;
            s.sub = if s.base <= HEAD_SHAPE_MAX { 0 } else { 1 };
        }
    });

    let anchors: &[(i32, i32, i32, i32)] =
        if anchors_overflow.is_empty() { &anchors_buf[..anchors_len] } else { &anchors_overflow };

    for s in symbols.iter_mut() {
        if s.cat == 0 && s.sub == 2 {
            if anchors.len() == 1 {
                s.grp_y = anchors[0].0;
                s.grp_x = anchors[0].1;
            } else {
                let (b2x, b2y) = (2 * s.x + s.w, 2 * s.y + s.h);
                let best = anchors
                    .iter()
                    .min_by_key(|a| {
                        let dx = i64::from(b2x - a.2);
                        let dy = i64::from(b2y - a.3);
                        (dx * dx + dy * dy, a.0, a.1)
                    })
                    .unwrap();
                s.grp_y = best.0;
                s.grp_x = best.1;
            }
        }
    }
}

fn raw_pair_order_matters(
    g: &Glyphs,
    si: &Symbol,
    prov_i: Option<&[Placed]>,
    sj: &Symbol,
    prov_j: Option<&[Placed]>,
) -> Result<bool, CanonicalizeError> {
    if prov_i.is_none() && prov_j.is_none() {
        return Ok(true);
    }
    let default_i = [(si.key, si.x, si.y)];
    let default_j = [(sj.key, sj.x, sj.y)];
    let raw_i = prov_i.unwrap_or(&default_i);
    let raw_j = prov_j.unwrap_or(&default_j);
    for &a in raw_i {
        for &b in raw_j {
            if placed_order_matters(g, a, b)? {
                return Ok(true);
            }
        }
    }
    Ok(false)
}

fn sort_canonical_in_place(
    g: &Glyphs,
    symbols: &mut Vec<Symbol>,
    provenance: Option<&Provenance>,
) -> Result<(), CanonicalizeError> {
    let n = symbols.len();
    if n <= 1 {
        return Ok(());
    }

    assign_face_groups(symbols);

    let any_white = symbols.iter().any(|s| s.has_white);
    if !any_white {
        symbols.sort_unstable_by_key(Symbol::sort_key);
        return Ok(());
    }

    if n <= 64 {
        let mut adj = [0u64; 64];
        let mut indegree = [0u8; 64];
        let mut has_edge = false;
        for i in 0..n - 1 {
            let si = symbols[i];
            for j in i + 1..n {
                let sj = symbols[j];
                if (si.has_white || sj.has_white) && glyphs_order_matters(g, &si, &sj) {
                    let keep = match provenance {
                        None => true,
                        Some(prov) => raw_pair_order_matters(g, &si, prov[i].as_deref(), &sj, prov[j].as_deref())?,
                    };
                    if keep {
                        adj[i] |= 1u64 << j;
                        indegree[j] += 1;
                        has_edge = true;
                    }
                }
            }
        }
        if !has_edge {
            symbols.sort_unstable_by_key(Symbol::sort_key);
            return Ok(());
        }

        let mut ready = 0u64;
        for (i, &deg) in indegree.iter().enumerate().take(n) {
            if deg == 0 {
                ready |= 1u64 << i;
            }
        }
        let mut order = [symbols[0]; 64];
        for slot in &mut order[..n] {
            let mut rem = ready;
            let mut chosen = rem.trailing_zeros() as usize;
            let mut chosen_key = symbols[chosen].sort_key();
            rem &= rem - 1;
            while rem != 0 {
                let idx = rem.trailing_zeros() as usize;
                let k = symbols[idx].sort_key();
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
        symbols.copy_from_slice(&order[..n]);
        return Ok(());
    }

    // Fallback for unusually large signs (> 64 symbols)
    let mut successors: Option<Vec<Vec<usize>>> = None;
    let mut indegree: Vec<u32> = Vec::new();
    for i in 0..n - 1 {
        let si = symbols[i];
        for j in i + 1..n {
            let sj = symbols[j];
            if (si.has_white || sj.has_white) && glyphs_order_matters(g, &si, &sj) {
                let keep = match provenance {
                    None => true,
                    Some(prov) => raw_pair_order_matters(g, &si, prov[i].as_deref(), &sj, prov[j].as_deref())?,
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
        symbols.sort_unstable_by_key(Symbol::sort_key);
        return Ok(());
    };
    let mut placed = vec![false; n];
    let mut ordered = Vec::with_capacity(n);
    for _ in 0..n {
        let chosen = (0..n)
            .filter(|&i| !placed[i] && indegree[i] == 0)
            .min_by_key(|&i| (symbols[i].sort_key(), i))
            .unwrap();
        placed[chosen] = true;
        ordered.push(symbols[chosen]);
        for &j in &successors[chosen] {
            indegree[j] -= 1;
        }
    }
    *symbols = ordered;
    Ok(())
}

fn parse_and_normalize(g: &Glyphs, fsw: &str) -> Result<(u8, Vec<Symbol>, Option<Provenance>), CanonicalizeError> {
    let parsed = fsw_to_sign(fsw);
    let (normalized, provenance) = normalize_colocated_faces(g, parsed.symbols)?;
    let mut symbols = Vec::with_capacity(normalized.len());
    for p in normalized {
        symbols.push(make_symbol(g, p)?);
    }
    Ok((parsed.box_symbol, symbols, provenance))
}

/// Return `(box_letter, canonically_ordered_symbols)` WITHOUT bbox re-centering or clamping.
pub fn canonical_order_raw(fsw: &str) -> Result<(u8, Vec<Placed>), CanonicalizeError> {
    if !fsw.is_ascii() {
        return Err(CanonicalizeError::NonAscii);
    }
    let g = glyphs();
    let (box_letter, mut symbols, provenance) = parse_and_normalize(g, fsw)?;
    sort_canonical_in_place(g, &mut symbols, provenance.as_ref())?;
    let ordered = symbols.into_iter().map(|s| (s.key, s.x, s.y)).collect();
    Ok((box_letter, ordered))
}

fn canonicalize_sign(fsw: &str) -> Result<String, CanonicalizeError> {
    let g = glyphs();
    let (box_letter, mut symbols, provenance) = parse_and_normalize(g, fsw)?;
    if symbols.is_empty() {
        return Ok(fsw.to_owned());
    }

    // Single pass for full + face/trunk bounding boxes.
    let (mut left_all, mut top_all, mut right_all, mut bottom_all) = (i32::MAX, i32::MAX, i32::MIN, i32::MIN);
    let (mut face_left, mut face_right) = (i32::MAX, i32::MIN);
    let (mut body_top, mut body_bottom) = (i32::MAX, i32::MIN);
    for s in &symbols {
        let r = s.x + s.w;
        let b = s.y + s.h;
        if s.x < left_all { left_all = s.x; }
        if s.y < top_all { top_all = s.y; }
        if r > right_all { right_all = r; }
        if b > bottom_all { bottom_all = b; }
        if s.cat == 0 {
            if s.x < face_left { face_left = s.x; }
            if r > face_right { face_right = r; }
            if s.y < body_top { body_top = s.y; }
            if b > body_bottom { body_bottom = b; }
        } else if (0x2ff..=0x375).contains(&s.base) {
            if s.y < body_top { body_top = s.y; }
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

    sort_canonical_in_place(g, &mut symbols, provenance.as_ref())?;
    let mut text = String::with_capacity(8 + symbols.len() * 13);
    text.push(box_letter as char);
    push_u32_3digits(&mut text, fix(box_x));
    text.push('x');
    push_u32_3digits(&mut text, fix(box_y));
    for sym in &symbols {
        text.push_str(std::str::from_utf8(&sym.key).unwrap());
        push_u32_3digits(&mut text, fix(sym.x - off_x));
        text.push('x');
        push_u32_3digits(&mut text, fix(sym.y - off_y));
    }
    Ok(text)
}

/// Canonicalize one or more whitespace-separated ASCII FSW signs.
pub fn canonicalize(fsw: &str) -> Result<String, CanonicalizeError> {
    if !fsw.is_ascii() {
        return Err(CanonicalizeError::NonAscii);
    }
    let mut parts = fsw.split(py_space).filter(|s| !s.is_empty());
    let Some(first) = parts.next() else {
        return Ok(String::new());
    };
    let first_out = canonicalize_sign(first)?;
    let Some(second) = parts.next() else {
        return Ok(first_out);
    };
    let mut out = String::with_capacity(fsw.len() + 16);
    out.push_str(&first_out);
    out.push(' ');
    out.push_str(&canonicalize_sign(second)?);
    for part in parts {
        out.push(' ');
        out.push_str(&canonicalize_sign(part)?);
    }
    Ok(out)
}
