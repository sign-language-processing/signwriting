use signwriting::{
    canonical_order_raw, canonicalize, fsw_to_sign, fsw_to_swu, get_symbol_size, is_full_head_symbol,
    order_matters, swu_to_fsw, symbols_share_ink, text_to_signs, text_to_tokens, tokens_to_text, CanonicalizeError,
};

#[test]
fn formats_roundtrip_and_edge_cases() {
    let fsw = "AS10011S10019S2e704S2e748M525x535S2e748483x510S10011501x466S2e704510x500S10019476x475";
    let swu = fsw_to_swu(fsw).unwrap();
    assert_eq!(swu, "𝠀񀀒񀀚񋚥񋛩𝠃𝤟𝤩񋛩𝣵𝤐񀀒𝤇𝣤񋚥𝤐𝤆񀀚𝣮𝣭");
    assert_eq!(swu_to_fsw(&swu), fsw);
    assert_eq!(fsw_to_swu("").unwrap(), "");
    assert_eq!(fsw_to_swu("no sign, 12x34").unwrap(), "no sign, 12x34");
    // Triple coordinate run matches Python re.findall + str.replace behavior.
    assert_eq!(swu_to_fsw("𝤛𝤛𝤛"), "521x521𝤛");
    assert_eq!(swu_to_fsw("𝤛𝤵𝤛𝤛𝤵𝤛"), "521x547𝤛521x547𝤛");

    let sign = fsw_to_sign("M123x456S1f720487x492");
    assert_eq!(sign.box_symbol, b'M');
    assert_eq!(sign.box_position, (123, 456));
    assert_eq!(sign.symbols, vec![(*b"S1f720", 487, 492)]);
}

#[test]
fn tokenizer_roundtrip_and_prefixes() {
    let fsw = "AS1f720M123x456S1f720487x492M124x456S1f210488x493";
    assert_eq!(text_to_signs(fsw), "M123x456S1f720487x492 M124x456S1f210488x493");
    let toks = text_to_tokens(fsw, true);
    assert_eq!(
        toks,
        vec![
            "M", "p123", "p456", "S1f7", "c2", "r0", "p487", "p492",
            "M", "p124", "p456", "S1f2", "c1", "r0", "p488", "p493",
        ]
    );
    assert_eq!(tokens_to_text(&toks.join(" ")), "M123x456S1f720487x492 M124x456S1f210488x493");

    // Malformed token streams: exact 4-pass regex parity when earlier passes glue onto later ones.
    for (input, expected) in [
        ("M p500 p500 S100 c0 p500 p500", "M500x500S1000000x500"),
        ("M p500 p500 S100 c0 c1 r2", "M500x500S100002"),
        ("M p500 p500 S100 c0 r c1", "M500x500S100010"),
        ("M p500 p500 S100 r p500 p500", "M500x500S1000500x500"),
        ("M p500 p500 S100 c0 r p500 p500", "M500x500S1000500x500"),
        ("M p500 p500 S100 r1 p500 p500", "M500x500S10001500x500"),
        ("M p500 p500 S100 c01 p500 p500", "M500x500S10000500x500"),
    ] {
        assert_eq!(tokens_to_text(input), expected, "{input}");
    }
}

#[test]
fn glyph_sizes_and_overlap_predicates() {
    for (key, size) in [
        ("S10000", (15, 30)),
        ("S20500", (10, 11)),
        ("S1ce02", (30, 22)),
        ("S2ff00", (36, 36)),
        ("S30004", (36, 36)),
        ("S36d00", (42, 4)),
        ("S38b00", (60, 15)),
        ("S14d00", (30, 0)),
    ] {
        assert_eq!(get_symbol_size(key), Some(size), "{key}");
    }
    assert!(symbols_share_ink("S33100", 482, 483, "S20310", 506, 500).unwrap());
    assert!(!symbols_share_ink("S33100", 482, 483, "S20310", 506, 460).unwrap());
    assert!(order_matters("S33100", 482, 482, "S20310", 506, 500).unwrap());
    assert!(symbols_share_ink("S33100", 482, 482, "S11511", 503, 500).unwrap());
    assert!(!order_matters("S33100", 482, 482, "S11511", 503, 500).unwrap());
    assert!(is_full_head_symbol("S30a00"));
    assert!(is_full_head_symbol("S36b00"));
    assert!(!is_full_head_symbol("S36b10"));
}

#[test]
fn canonicalize_faces_zorder_and_errors() {
    assert_eq!(canonicalize("𝠃𝤛𝤵񍉡𝣴𝣵"), Err(CanonicalizeError::NonAscii));
    assert_eq!(canonicalize("M500x500S3aa3f500x500"), Err(CanonicalizeError::GlyphOutOfRange));
    assert_eq!(canonicalize("M500x500").unwrap(), "M500x500");
    assert_eq!(canonicalize("   ").unwrap(), "");

    // Stacked heads normalize into one host circle + bare overlays.
    assert_eq!(
        canonicalize("M518x582S36a00482x477S20e00494x517S10a00493x531S22e04493x564S30a00482x477S35000482x477").unwrap(),
        "M518x583S30a00482x478S35010495x503S36a10490x510S10a00493x532S20e00494x518S22e04493x565"
    );
    // Per-head grouping finishes one head before starting the next.
    assert_eq!(
        canonicalize("M518x550S30a00482x458S34700482x458S34d00482x507").unwrap(),
        "M518x543S30a00482x458S34710493x480S34d00482x507"
    );
    // Z-order-safe blank-head promotion & sandwich skip.
    let before = canonicalize("M550x550S2ff00482x483S33110499x494S20e00494x497").unwrap();
    let moved = canonicalize("M550x550S33110499x494S20e00494x497S2ff00482x483").unwrap();
    assert_eq!(before, "M518x518S33100482x482S20e00494x496");
    assert_eq!(before, moved);
    assert_eq!(
        canonicalize("M550x550S2ff00482x483S20e00494x497S33110499x494").unwrap(),
        "M518x518S20e00494x496S33100482x482"
    );
    let sandwiched = canonicalize("M550x550S2ff00482x483S14c02483x507S20e00494x497S33110499x494").unwrap();
    assert!(sandwiched.contains("S2ff00") && sandwiched.contains("S33110"));

    // Pre-rewrite provenance avoids spurious 1-px outline constraints.
    assert_eq!(
        canonicalize("M550x550S30f00482x477S36a00482x477S20e00496x514").unwrap(),
        canonicalize("M550x550S20e00496x514S30f00482x477S36a00482x477").unwrap()
    );

    // canonical_order_raw preserves unshifted relative coordinates while applying face normalization.
    let (box_letter, raw_syms) = canonical_order_raw("M500x500S10000000x500S10000490x500").unwrap();
    assert_eq!(box_letter, b'M');
    assert_eq!(raw_syms, vec![(*b"S10000", 0, 500), (*b"S10000", 490, 500)]);
}

#[test]
fn staggered_hands_use_center_distance_and_base_symbol() {
    // All three glyphs are 30 units tall. A variant of the same base can
    // trail by 27 units, while a different base can trail by 19.5 units.
    for (left, gap, left_first) in [
        ("S10028", 27, true),
        ("S10028", 28, false),
        ("S11520", 19, true),
        ("S11520", 20, false),
    ] {
        let fsw = format!("M560x560S10020520x480{left}460x{}", 480 + gap);
        let (_, symbols) = canonical_order_raw(&fsw).unwrap();
        assert_eq!(symbols[0].1 == 460, left_first, "{fsw}");
    }
}

#[test]
fn scan_ties_favor_the_left_center() {
    // The left hand is 10 units farther left and 20 units lower.
    // Both centers have the same scan score, regardless of input order.
    let left = "S10020480x510";
    let right = "S10020490x490";
    for pair in [format!("{left}{right}"), format!("{right}{left}")] {
        let (_, symbols) = canonical_order_raw(&format!("M540x540{pair}")).unwrap();
        assert_eq!(symbols[0].1, 480);
    }
}

#[test]
fn scan_reconsiders_availability_after_each_symbol() {
    // The right hand is clearly above the left, so the left must wait.
    // The middle hand is eligible and has a lower scan score than the right.
    let fsw = "M600x550S10020460x480S10028510x465S10020560x450";
    let (_, symbols) = canonical_order_raw(fsw).unwrap();
    assert_eq!(symbols.iter().map(|s| s.1).collect::<Vec<_>>(), [510, 560, 460]);
}

#[test]
fn spatial_priority_respects_visible_overlaps_on_both_sort_paths() {
    // The first two hands must retain their drawing order. The last two
    // are free to follow the scan, starting with the slightly lower left hand.
    for count in [4, 16, 17, 64, 65] {
        let padding = "S20500600x600".repeat(count - 4);
        let fsw = format!("M650x650S10010500x486S15d59485x484S10020400x380S10028350x381{padding}");
        let (_, symbols) = canonical_order_raw(&fsw).unwrap();
        assert_eq!(symbols.len(), count);
        assert_eq!(
            &symbols[..4],
            &[(*b"S10028", 350, 381), (*b"S10020", 400, 380), (*b"S10010", 500, 486), (*b"S15d59", 485, 484)]
        );
        let once = canonicalize(&fsw).unwrap();
        assert_eq!(canonicalize(&once).unwrap(), once);
    }
}
