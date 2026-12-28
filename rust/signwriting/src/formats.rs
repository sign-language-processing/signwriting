//! FSW <-> SWU conversion and FSW sign parsing.

/// Python's `str.isspace()`: what `split()`, `strip()` and `\s` treat as whitespace.
#[inline]
pub fn py_space(c: char) -> bool {
    c.is_whitespace() || ('\x1c'..='\x1f').contains(&c)
}

/// A 6-byte ASCII FSW symbol key (`Sxxxfr`) with its `(x, y)` position.
pub type Placed = ([u8; 6], i32, i32);

/// Parsed FSW sign matching `signwriting.formats.fsw_to_sign.fsw_to_sign`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Sign {
    pub box_symbol: u8,
    pub box_position: (i32, i32),
    pub symbols: Vec<Placed>,
}

#[inline]
fn num3(s: &[u8]) -> Option<i32> {
    let d = s.get(..3)?;
    if d[0].is_ascii_digit() && d[1].is_ascii_digit() && d[2].is_ascii_digit() {
        Some(i32::from(d[0] - b'0') * 100 + i32::from(d[1] - b'0') * 10 + i32::from(d[2] - b'0'))
    } else {
        None
    }
}

#[inline]
fn position(s: &[u8]) -> Option<(i32, i32)> {
    let x = num3(s)?;
    if *s.get(3)? != b'x' {
        return None;
    }
    Some((x, num3(&s[4..])?))
}

#[inline]
pub(crate) fn hex_digit(b: u8) -> Option<u32> {
    match b {
        b'0'..=b'9' => Some(u32::from(b - b'0')),
        b'a'..=b'f' => Some(u32::from(b - b'a' + 10)),
        _ => None,
    }
}

const HEX_LOWER: &[u8; 16] = b"0123456789abcdef";

const fn make_digits3() -> [[u8; 3]; 1000] {
    let mut table = [[0u8; 3]; 1000];
    let mut v = 0usize;
    while v < 1000 {
        table[v] = [(v / 100) as u8 + b'0', ((v / 10) % 10) as u8 + b'0', (v % 10) as u8 + b'0'];
        v += 1;
    }
    table
}

pub(crate) static DIGITS3: [[u8; 3]; 1000] = make_digits3();

#[inline(always)]
pub(crate) fn push_bytes_3digits(out: &mut Vec<u8>, v: i32) {
    if (0..1000).contains(&v) {
        out.extend_from_slice(&DIGITS3[v as usize]);
    } else {
        use std::io::Write;
        let _ = write!(out, "{v}");
    }
}

#[inline(always)]
pub(crate) fn push_u32_3digits(out: &mut String, v: i32) {
    if (0..1000).contains(&v) {
        let b = DIGITS3[v as usize];
        out.push(b[0] as char);
        out.push(b[1] as char);
        out.push(b[2] as char);
    } else {
        use std::fmt::Write;
        let _ = write!(out, "{v}");
    }
}

/// Fast direct ASCII FSW scanner that emits `(box_symbol)` and calls `on_sym(key, base, glyph, x, y)`
/// for every symbol without allocating an intermediate `Vec`.
#[inline]
pub(crate) fn scan_fsw_sign(fsw: &str, mut on_sym: impl FnMut([u8; 6], u32, usize, i32, i32)) -> u8 {
    let s = fsw.as_bytes();
    let len = s.len();
    let mut box_symbol = b'M';
    let mut i = 0;
    if len >= 8
        && matches!(s[0], b'B' | b'L' | b'M' | b'R')
        && s[4] == b'x'
        && s[1].is_ascii_digit()
        && s[2].is_ascii_digit()
        && s[3].is_ascii_digit()
        && s[5].is_ascii_digit()
        && s[6].is_ascii_digit()
        && s[7].is_ascii_digit()
    {
        box_symbol = s[0];
        i = 8; // Box header is 8 bytes; no symbol can start inside it.
    } else {
        for j in 0..len {
            if matches!(s[j], b'B' | b'L' | b'M' | b'R') && position(&s[j + 1..]).is_some() {
                box_symbol = s[j];
                break;
            }
        }
    }

    while i + 13 <= len {
        if s[i] == b'S' && matches!(s[i + 1], b'1'..=b'3') && matches!(s[i + 4], b'0'..=b'5') {
            if let (Some(h2), Some(h3), Some(h5)) = (hex_digit(s[i + 2]), hex_digit(s[i + 3]), hex_digit(s[i + 5])) {
                if let Some((x, y)) = position(&s[i + 6..]) {
                    let h1 = u32::from(s[i + 1] - b'0');
                    let h4 = u32::from(s[i + 4] - b'0');
                    let base = (h1 << 8) | (h2 << 4) | h3;
                    let glyph = ((base - 0x100) * 96 + h4 * 16 + h5) as usize;
                    let key = [s[i], s[i + 1], s[i + 2], s[i + 3], s[i + 4], s[i + 5]];
                    on_sym(key, base, glyph, x, y);
                    i += 13;
                    continue;
                }
            }
        }
        i += 1;
    }
    box_symbol
}

/// Parse an FSW string into its box (`symbol`, `(x, y)`) and positioned symbols.
/// Matches `signwriting.formats.fsw_to_sign.fsw_to_sign`.
pub fn fsw_to_sign(fsw: &str) -> Sign {
    let s = fsw.as_bytes();
    let mut box_symbol = b'M';
    let mut box_position = (500, 500);
    for i in 0..s.len() {
        if matches!(s[i], b'B' | b'L' | b'M' | b'R') {
            if let Some(pos) = position(&s[i + 1..]) {
                box_symbol = s[i];
                box_position = pos;
                break;
            }
        }
    }

    let mut symbols = Vec::with_capacity(s.len() / 13);
    let mut i = 0;
    while i + 13 <= s.len() {
        if s[i] == b'S'
            && matches!(s[i + 1], b'1'..=b'3')
            && matches!(s[i + 4], b'0'..=b'5')
            && hex_digit(s[i + 2]).is_some()
            && hex_digit(s[i + 3]).is_some()
            && hex_digit(s[i + 5]).is_some()
        {
            if let Some((x, y)) = position(&s[i + 6..]) {
                let key: [u8; 6] = [s[i], s[i + 1], s[i + 2], s[i + 3], s[i + 4], s[i + 5]];
                symbols.push((key, x, y));
                i += 13;
                continue;
            }
        }
        i += 1;
    }

    Sign { box_symbol, box_position, symbols }
}

/// Convert SignWriting in Unicode (SWU) to Formal SignWriting in ASCII (FSW).
/// Matches `signwriting.formats.swu_to_fsw.swu2fsw`.
pub fn swu_to_fsw(swu: &str) -> String {
    if swu.is_empty() {
        return String::new();
    }
    let is_coord = |c: char| ('\u{1D80C}'..='\u{1DFFF}').contains(&c);

    // Check if there is a malformed run of >= 3 consecutive coordinate codepoints;
    // Python's `re.findall` + `str.replace` order only differs from a linear pass on such runs.
    let mut run = 0u32;
    let mut has_triple_coord = false;
    for c in swu.chars() {
        if is_coord(c) {
            run += 1;
            if run >= 3 {
                has_triple_coord = true;
                break;
            }
        } else {
            run = 0;
        }
    }
    if has_triple_coord {
        return swu_to_fsw_replace_compat(swu);
    }

    let mut out = String::with_capacity(swu.len() * 2);
    let mut chars = swu.chars().peekable();
    while let Some(c) = chars.next() {
        match c as u32 {
            n @ 0x1D800..=0x1D804 => out.push(b"ABLMR"[(n - 0x1D800) as usize] as char),
            n @ 0x40001..=0x4FFFF => {
                let code = n - 0x40001;
                let base = code / 96 + 0x100;
                let rem = code % 96;
                let fill = rem / 16;
                let rot = rem % 16;
                out.push('S');
                out.push(HEX_LOWER[((base >> 8) & 0xf) as usize] as char);
                out.push(HEX_LOWER[((base >> 4) & 0xf) as usize] as char);
                out.push(HEX_LOWER[(base & 0xf) as usize] as char);
                out.push(HEX_LOWER[fill as usize] as char);
                out.push(HEX_LOWER[rot as usize] as char);
            }
            n @ 0x1D80C..=0x1DFFF => {
                if let Some(&next) = chars.peek() {
                    if is_coord(next) {
                        chars.next();
                        let x = (n - 0x1D80C + 250) as i32;
                        let y = (next as u32 - 0x1D80C + 250) as i32;
                        push_u32_3digits(&mut out, x);
                        out.push('x');
                        push_u32_3digits(&mut out, y);
                        continue;
                    }
                }
                out.push(c);
            }
            _ => out.push(c),
        }
    }
    out
}

fn swu_to_fsw_replace_compat(swu: &str) -> String {
    let mut fsw = String::with_capacity(swu.len() * 2);
    for c in swu.chars() {
        match c as u32 {
            n @ 0x1D800..=0x1D804 => fsw.push(b"ABLMR"[(n - 0x1D800) as usize] as char),
            n @ 0x40001..=0x4FFFF => {
                let code = n - 0x40001;
                let base = code / 96 + 0x100;
                let rem = code % 96;
                fsw.push('S');
                fsw.push(HEX_LOWER[((base >> 8) & 0xf) as usize] as char);
                fsw.push(HEX_LOWER[((base >> 4) & 0xf) as usize] as char);
                fsw.push(HEX_LOWER[(base & 0xf) as usize] as char);
                fsw.push(HEX_LOWER[(rem / 16) as usize] as char);
                fsw.push(HEX_LOWER[(rem % 16) as usize] as char);
            }
            _ => fsw.push(c),
        }
    }
    let coord = |c: char| ('\u{1D80C}'..='\u{1DFFF}').contains(&c);
    let chars: Vec<char> = fsw.chars().collect();
    let mut i = 0;
    while i + 1 < chars.len() {
        if coord(chars[i]) && coord(chars[i + 1]) {
            let num = |c: char| c as u32 - 0x1D80C + 250;
            let pair: String = chars[i..i + 2].iter().collect();
            fsw = fsw.replace(&pair, &format!("{}x{}", num(chars[i]), num(chars[i + 1])));
            i += 2;
        } else {
            i += 1;
        }
    }
    fsw
}

/// Convert Formal SignWriting in ASCII (FSW) to SignWriting in Unicode (SWU).
/// Matches `signwriting.formats.fsw_to_swu.fsw2swu`.
pub fn fsw_to_swu(fsw: &str) -> Result<String, String> {
    if fsw.is_empty() {
        return Ok(String::new());
    }
    let bytes = fsw.as_bytes();
    let mut out = String::with_capacity(fsw.len());
    let mut i = 0;
    while i < bytes.len() {
        let b = bytes[i];
        if b == b'S' && i + 6 <= bytes.len() && !bytes[i + 1..i + 6].contains(&b'\n') {
            let h1 = hex_digit_any(bytes[i + 1]);
            let h2 = hex_digit_any(bytes[i + 2]);
            let h3 = hex_digit_any(bytes[i + 3]);
            let h4 = hex_digit_any(bytes[i + 4]);
            let h5 = hex_digit_any(bytes[i + 5]);
            let (Some(h1), Some(h2), Some(h3), Some(h4), Some(h5)) = (h1, h2, h3, h4, h5) else {
                return Err(format!("invalid FSW symbol key: {:?}", &fsw[i..i + 6]));
            };
            let base = (h1 << 8) | (h2 << 4) | h3;
            if base < 0x100 {
                return Err(format!("FSW symbol base out of range: {:?}", &fsw[i..i + 6]));
            }
            let sym_id = (base - 0x100) * 96 + h4 * 16 + h5 + 1;
            let cp = sym_id + 0x40000;
            let ch = char::from_u32(cp).ok_or_else(|| format!("invalid SWU codepoint: {cp:#x}"))?;
            out.push(ch);
            i += 6;
            continue;
        }
        if b.is_ascii_digit() {
            if let Some((x, y)) = position(&bytes[i..]) {
                let cx = char::from_u32((0x1D80Ci32 + (x - 250)) as u32)
                    .ok_or_else(|| format!("invalid SWU x coordinate: {x}"))?;
                let cy = char::from_u32((0x1D80Ci32 + (y - 250)) as u32)
                    .ok_or_else(|| format!("invalid SWU y coordinate: {y}"))?;
                out.push(cx);
                out.push(cy);
                i += 7;
                continue;
            }
        }
        match b {
            b'A' => { out.push('\u{1D800}'); i += 1; }
            b'B' => { out.push('\u{1D801}'); i += 1; }
            b'L' => { out.push('\u{1D802}'); i += 1; }
            b'M' => { out.push('\u{1D803}'); i += 1; }
            b'R' => { out.push('\u{1D804}'); i += 1; }
            _ => {
                let ch = fsw[i..].chars().next().unwrap();
                out.push(ch);
                i += ch.len_utf8();
            }
        }
    }
    Ok(out)
}

#[inline]
fn hex_digit_any(b: u8) -> Option<u32> {
    match b {
        b'0'..=b'9' => Some(u32::from(b - b'0')),
        b'a'..=b'f' => Some(u32::from(b - b'a' + 10)),
        b'A'..=b'F' => Some(u32::from(b - b'A' + 10)),
        _ => None,
    }
}
