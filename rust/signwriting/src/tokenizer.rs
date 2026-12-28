//! FSW <-> SignWritingTokenizer token stream conversions.

use std::sync::OnceLock;

use crate::formats::{fsw_to_sign, hex_digit, py_space, DIGITS3};

const C_TOKS: [&str; 6] = ["c0", "c1", "c2", "c3", "c4", "c5"];
const R_TOKS: [&str; 16] = [
    "r0", "r1", "r2", "r3", "r4", "r5", "r6", "r7", "r8", "r9", "ra", "rb", "rc", "rd", "re", "rf",
];

fn p_tok_table() -> &'static Vec<String> {
    static P: OnceLock<Vec<String>> = OnceLock::new();
    P.get_or_init(|| {
        (0..1000)
            .map(|v| {
                let d = DIGITS3[v];
                String::from_utf8(vec![b'p', d[0], d[1], d[2]]).unwrap()
            })
            .collect()
    })
}

#[inline]
fn box_str(b: u8) -> &'static str {
    match b {
        b'B' => "B",
        b'L' => "L",
        b'R' => "R",
        _ => "M",
    }
}

/// The head of `SignWritingTokenizer.text_to_tokens`: inserts a space before every box letter,
/// strips `\bA\w*\b` sorting prefixes, and collapses runs of ASCII spaces.
pub fn text_to_signs(fsw: &str) -> String {
    let mut spaced = String::with_capacity(fsw.len() + 8);
    for c in fsw.chars() {
        if matches!(c, 'M' | 'L' | 'B' | 'R') {
            spaced.push(' ');
        }
        spaced.push(c);
    }
    let word = |c: char| c.is_alphanumeric() || c == '_';
    let mut out = String::with_capacity(spaced.len());
    let (mut prev_word, mut skipping) = (false, false);
    for c in spaced.trim_matches(py_space).chars() {
        skipping = word(c) && (skipping || (c == 'A' && !prev_word));
        prev_word = word(c);
        if !skipping && !(c == ' ' && out.ends_with(' ')) {
            out.push(c);
        }
    }
    out.trim_matches(py_space).to_owned()
}

/// Zero-allocation streaming tokenizer: invokes `on_tok` for every token `SignWritingTokenizer.text_to_tokens`
/// would yield, without allocating `String`s per token.
pub fn for_each_token(text: &str, box_position: bool, mut on_tok: impl FnMut(&str)) {
    let p_tbl = p_tok_table();
    let emit_piece = |piece: &str, on_tok: &mut dyn FnMut(&str)| {
        let sign = fsw_to_sign(piece);
        on_tok(box_str(sign.box_symbol));
        if box_position {
            let (bx, by) = sign.box_position;
            if (0..1000).contains(&bx) {
                on_tok(&p_tbl[bx as usize]);
            } else {
                on_tok(&format!("p{bx}"));
            }
            if (0..1000).contains(&by) {
                on_tok(&p_tbl[by as usize]);
            } else {
                on_tok(&format!("p{by}"));
            }
        } else {
            on_tok("p500");
            on_tok("p500");
        }
        for (key, x, y) in sign.symbols {
            on_tok(std::str::from_utf8(&key[..4]).unwrap());
            on_tok(C_TOKS[hex_digit(key[4]).unwrap() as usize]);
            on_tok(R_TOKS[hex_digit(key[5]).unwrap() as usize]);
            if (0..1000).contains(&x) {
                on_tok(&p_tbl[x as usize]);
            } else {
                on_tok(&format!("p{x}"));
            }
            if (0..1000).contains(&y) {
                on_tok(&p_tbl[y as usize]);
            } else {
                on_tok(&format!("p{y}"));
            }
        }
    };

    // Fast path for clean ASCII FSW with no 'A' sorting prefix and no consecutive/leading/trailing spaces
    // and no glued box letters inside a piece: scan directly without allocating `text_to_signs`.
    let bytes = text.as_bytes();
    if text.is_ascii()
        && !bytes.is_empty()
        && !bytes[0].is_ascii_whitespace()
        && !bytes[bytes.len() - 1].is_ascii_whitespace()
        && !bytes.contains(&b'A')
        && !bytes.windows(2).any(|w| w[0] == b' ' && w[1] == b' ')
        && !bytes.iter().skip(1).enumerate().any(|(i, &b)| {
            matches!(b, b'M' | b'L' | b'B' | b'R') && bytes[i] != b' '
        })
    {
        for piece in text.split(' ') {
            emit_piece(piece, &mut on_tok);
        }
        return;
    }

    let normalized = text_to_signs(text);
    for piece in normalized.split(' ') {
        emit_piece(piece, &mut on_tok);
    }
}

/// Tokenize an FSW string into `SignWritingTokenizer` tokens.
/// Matches `SignWritingTokenizer.text_to_tokens(text, box_position=box_position)`.
pub fn text_to_tokens(text: &str, box_position: bool) -> Vec<String> {
    let mut out = Vec::with_capacity(text.len() / 2 + 4);
    for_each_token(text, box_position, |tok| out.push(tok.to_owned()));
    out
}

/// Convert a space-joined `SignWritingTokenizer` token stream back to FSW.
/// Matches `SignWritingTokenizer.tokens_to_text`.
pub fn tokens_to_text(text: &str) -> String {
    let s = text.as_bytes();
    let len = s.len();
    let digit = |i: usize| i < len && s[i].is_ascii_digit();
    let any = |i: usize| i < len && s[i] != b'\n';

    let mut out = Vec::with_capacity(len);
    let mut prev = 0u8;
    let mut push_byte = |out: &mut Vec<u8>, b: u8| {
        if b == b' ' {
            return;
        }
        if prev.is_ascii_digit() && matches!(b, b'M' | b'B' | b'L' | b'R') {
            out.push(b' ');
        }
        out.push(b);
        prev = b;
    };

    let mut i = 0;
    while i < len {
        if s[i] == b' ' {
            if i + 1 < len {
                match s[i + 1] {
                    b'p' => {
                        let mut a = i + 2;
                        while a < len && s[a].is_ascii_digit() {
                            a += 1;
                        }
                        if a + 1 < len && s[a] == b' ' && s[a + 1] == b'p' {
                            let mut b = a + 2;
                            while b < len && s[b].is_ascii_digit() {
                                b += 1;
                            }
                            for &ch in &s[i + 2..a] {
                                push_byte(&mut out, ch);
                            }
                            push_byte(&mut out, b'x');
                            for &ch in &s[a + 2..b] {
                                push_byte(&mut out, ch);
                            }
                            i = b;
                            continue;
                        }
                    }
                    b'c' if digit(i + 2) => {
                        let r = if digit(i + 3) && i + 5 < len && s[i + 4] == b' ' && s[i + 5] == b'r' && any(i + 6) {
                            Some(i + 4)
                        } else if i + 4 < len && s[i + 3] == b' ' && s[i + 4] == b'r' && any(i + 5) {
                            Some(i + 3)
                        } else {
                            None
                        };
                        if let Some(r_pos) = r {
                            // Edge case: if `r(.)` matched `r ` before ` p\d* p\d*`, Pass 1 would have
                            // already consumed ` p\d* p\d*` before Pass 2 ran; fall back to exact multi-pass.
                            if s[r_pos + 2] == b' ' && r_pos + 3 < len && s[r_pos + 3] == b'p' {
                                return tokens_to_text_multipass(text);
                            }
                            push_byte(&mut out, s[i + 2]);
                            push_byte(&mut out, s[r_pos + 2]);
                            i = r_pos + 3;
                            continue;
                        }
                        // Pass 3: " c(\d)\d?" -> "\1 0" (space dropped in step 5)
                        push_byte(&mut out, s[i + 2]);
                        push_byte(&mut out, b'0');
                        i += 3 + usize::from(digit(i + 3));
                        continue;
                    }
                    b'r' if any(i + 2) => {
                        if s[i + 2] == b' ' && i + 3 < len && matches!(s[i + 3], b'p' | b'c' | b'r') {
                            return tokens_to_text_multipass(text);
                        }
                        push_byte(&mut out, b'0');
                        push_byte(&mut out, s[i + 2]);
                        i += 3;
                        continue;
                    }
                    _ => {}
                }
            }
            // Drop plain space (step 5)
            i += 1;
            continue;
        }
        push_byte(&mut out, s[i]);
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

fn tokens_to_text_multipass(text: &str) -> String {
    let digit = |s: &[u8], i: usize| s.get(i).is_some_and(u8::is_ascii_digit);
    let digits = |s: &[u8], mut i: usize| {
        while digit(s, i) {
            i += 1;
        }
        i
    };
    let any = |s: &[u8], i: usize| s.get(i).is_some_and(|&b| b != b'\n');

    let s = sub(text.as_bytes(), |s, i, out| {
        if !s[i..].starts_with(b" p") { return None; }
        let a = digits(s, i + 2);
        if !s[a..].starts_with(b" p") { return None; }
        let b = digits(s, a + 2);
        out.extend_from_slice(&s[i + 2..a]);
        out.push(b'x');
        out.extend_from_slice(&s[a + 2..b]);
        Some(b)
    });
    let s = sub(&s, |s, i, out| {
        if !(s[i..].starts_with(b" c") && digit(s, i + 2)) { return None; }
        let r = [i + 4, i + 3].into_iter().find(|&r| {
            (r == i + 3 || digit(s, i + 3)) && s[r..].starts_with(b" r") && any(s, r + 2)
        })?;
        out.extend_from_slice(&[s[i + 2], s[r + 2]]);
        Some(r + 3)
    });
    let s = sub(&s, |s, i, out| {
        if !(s[i..].starts_with(b" c") && digit(s, i + 2)) { return None; }
        out.extend_from_slice(&[s[i + 2], b' ', b'0']);
        Some(i + 3 + usize::from(digit(s, i + 3)))
    });
    let s = sub(&s, |s, i, out| {
        if !(s[i..].starts_with(b" r") && any(s, i + 2)) { return None; }
        out.extend_from_slice(&[b'0', s[i + 2]]);
        Some(i + 3)
    });
    let mut out = Vec::with_capacity(s.len());
    let mut prev = 0u8;
    for b in s.into_iter().filter(|&b| b != b' ') {
        if prev.is_ascii_digit() && matches!(b, b'M' | b'B' | b'L' | b'R') {
            out.push(b' ');
        }
        out.push(b);
        prev = b;
    }
    String::from_utf8_lossy(&out).into_owned()
}

fn sub(s: &[u8], m: impl Fn(&[u8], usize, &mut Vec<u8>) -> Option<usize>) -> Vec<u8> {
    let mut out = Vec::with_capacity(s.len());
    let mut i = 0;
    while i < s.len() {
        match m(s, i, &mut out) {
            Some(end) => i = end,
            None => {
                out.push(s[i]);
                i += 1;
            }
        }
    }
    out
}
