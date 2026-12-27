import random
import re
import unittest
from itertools import permutations

import numpy as np
from PIL import Image, ImageFilter

from signwriting.formats.fsw_to_sign import fsw_to_sign
from signwriting.utils.canonicalize import canonicalize
from signwriting.utils.canonicalize.canonicalize import (
    _FACE_DECOMPOSITIONS,
    _is_full_head_symbol,
    _order_matters,
    _symbols_share_ink,
)
from signwriting.visualizer.visualize import get_symbol_size, signwriting_to_image

# Real signs from the single_signs corpus, spanning a range of symbol counts
# and categories. Canonicalization must never change the rendered image.
CORPUS_SIGNS = [
    "M534x515S14420491x484S10020519x485S14420465x484",
    "M518x574S34400482x483S20300494x526S26c06496x547",
    "M517x539S15d2a483x460S19c50483x500S2f900492x534S26a14490x483S2f700498x473",
    "M566x520S36d00479x480S20500477x486S20500489x486S27100526x502S14c56492x496",
    "M524x520S15a11501x497S15a19476x497S20600487x479",
    "M535x530S30004482x483S15d10495x464S26504521x495S15d10494x503S20500509x507",
    "M538x523S1ea50514x478S1ea58462x479S26904522x503S26914462x505",
    "M511x527S1f902492x474S2e309488x504",
    "M530x514S15d48469x487S11552500x497S20600492x487",
    "M538x531S36500482x483S20500495x495S1ea10515x510S26507523x493",
    "M598x558S2f800490x441S2f801431x450S2f800454x441S2f800526x441S2f801410x473"
    "S2f802402x491S2f803412x527S2f804437x547S2f804473x547S2f804510x547S2f805547x522"
    "S2f805566x497S2f806587x461S2f800549x450",
    # Overlapping pairs: the first two reorder (harmless overlap), the last
    # keeps order (the right hand's fill covers the left hand's lines).
    "M544x527S11511503x500S33100482x482S20600522x495",
    "M518x529S10000469x499S30a00482x482",
    "M515x516S10010500x486S15d59485x484",
    # Symbols stacked on one anchor point, ordered by their symbol key.
    "M518x517S31400482x482S33e00482x482",
    "M518x582S36a00482x477S20e00494x517S10a00493x531S22e04493x564S30a00482x477S35000482x477",
]


class CanonicalizeOverlapCase(unittest.TestCase):
    """A face glyph (S331) overlapping a hand glyph (S203). When they overlap,
    relative order is preserved; when they don't, the canonical category order
    (faces before hands) applies."""

    def test_overlapping_hand_then_face_preserved(self):
        self.assertEqual(
            "M521x518S20310506x499S33100482x482",
            canonicalize("M521x547S20310506x500S33100482x483"),
        )

    def test_overlapping_face_then_hand_preserved(self):
        self.assertEqual(
            "M521x518S33100482x482S20310506x499",
            canonicalize("M521x547S33100482x483S20310506x500"),
        )

    def test_non_overlapping_reorders_to_category_order(self):
        # Moving the face up (y 483 -> 443) breaks the overlap, so the canonical
        # order kicks in and the face is written before the hand.
        self.assertEqual(
            "M521x554S33100482x482S20310506x539",
            canonicalize("M521x547S20310506x500S33100482x443"),
        )

    def test_overlap_detection_is_glyph_not_box(self):
        face = {"symbol": "S33100", "position": (482, 483)}
        hand_touching = {"symbol": "S20310", "position": (506, 500)}
        hand_clear = {"symbol": "S20310", "position": (506, 460)}
        self.assertTrue(_symbols_share_ink(face, hand_touching))
        self.assertFalse(_symbols_share_ink(face, hand_clear))

    def test_order_matters_only_when_render_differs(self):
        face = {"symbol": "S33100", "position": (482, 482)}
        # S20310's white fill covers part of the face line, so order is visible.
        hand_opaque = {"symbol": "S20310", "position": (506, 500)}
        self.assertTrue(_order_matters(face, hand_opaque))
        # S11511 overlaps the face but renders identically either way.
        hand_transparent = {"symbol": "S11511", "position": (503, 500)}
        self.assertTrue(_symbols_share_ink(face, hand_transparent))
        self.assertFalse(_order_matters(face, hand_transparent))

    def test_overlap_reordered_when_render_unaffected(self):
        # S11511 (hand) overlaps S33100 (face) but order doesn't change the
        # image, so the face is moved ahead of the hand into canonical order.
        self.assertEqual(
            "M544x527S33100482x482S11511503x500S20600522x495",
            canonicalize("M544x527S11511503x500S33100482x482S20600522x495"),
        )


class CanonicalizeCategoryOrderCase(unittest.TestCase):
    """Non-overlapping symbols sort by category (faces, other, hands, contact,
    movement), then top-to-bottom, left-to-right, then by symbol key."""

    def test_category_order(self):
        # One symbol per category, placed far apart so none overlap. Input is
        # in reverse-canonical order; output must be face, other, hand,
        # contact, movement.
        fsw = "M750x750S26500250x250S20500300x300S10000350x350S37000400x400S33000450x450"
        self.assertEqual(
            "M525x544S33000476x507S37000426x457S10000376x407S20500326x357S26500276x307",
            canonicalize(fsw),
        )

    def test_stacked_symbols_ordered_by_symbol_key(self):
        # Three full-head symbols stacked on one anchor point: all 6 input
        # orders canonicalize to one deterministic form where the non-decomposable
        # host head (S36a00) keeps fill=0 and the others become bare overlays.
        stacked = ["S36a00482x477", "S30a00482x477", "S35000482x477"]
        outputs = {canonicalize("M518x582" + "".join(order)) for order in permutations(stacked)}
        self.assertEqual(1, len(outputs))
        out = next(iter(outputs))
        syms = [s["symbol"] for s in fsw_to_sign(out)["symbols"]]
        self.assertEqual(["S36a00", "S30a30", "S35010"], syms)

    def test_top_to_bottom_then_left_to_right_within_category(self):
        # Three non-overlapping hands; canonical order is by y, then x.
        fsw = "M540x540S10000510x510S10000260x510S10000510x260"
        positions = [s["position"] for s in fsw_to_sign(canonicalize(fsw))["symbols"]]
        self.assertEqual(sorted(positions, key=lambda p: (p[1], p[0])), positions)


class CanonicalizeFaceMarkersCase(unittest.TestCase):
    """Co-located facial markers normalize to one full-head ``fill=0`` symbol
    plus bare feature markers at their exact head-relative placements."""

    def test_stacked_fill0_heads_decompose_to_one_head_plus_bare(self):
        # Stacked brows + mouth heads at the same anchor:
        # all permutations converge to one canonical form (first head fill=0, rest bare).
        a = canonicalize("M518x518S30a00482x482S35000482x482")
        b = canonicalize("M518x518S35000482x482S30a00482x482")
        self.assertEqual(a, b)
        syms = [s["symbol"] for s in fsw_to_sign(a)["symbols"]]
        self.assertEqual(["S30a00", "S35010"], syms)
        self.assertEqual(a, canonicalize(a))

    def test_blank_head_plus_canonical_bare_markers_matches_stacked_form(self):
        # S2ff00 + bare brows + bare mouth at standard placement converges to the
        # exact same canonical string as stacked S30a00 + S35000.
        stacked = canonicalize("M518x518S30a00482x482S35000482x482")
        bare = canonicalize("M518x518S2ff00482x482S30a30488x488S35010494x506")
        with_redundant_blank = canonicalize("M518x518S2ff00482x482S30a00482x482S35000482x482")
        self.assertEqual(stacked, bare)
        self.assertEqual(stacked, with_redundant_blank)

    def test_single_eye_bare_marker_promotes_by_side_offset(self):
        # S31440 is shared by right-eye S31410 (dx=20) and left-eye S31420 (dx=8).
        right_eye = canonicalize("M518x518S2ff00482x482S31440502x492")
        left_eye = canonicalize("M518x518S2ff00482x482S31440490x492")
        self.assertEqual(["S31410"], [s["symbol"] for s in fsw_to_sign(right_eye)["symbols"]])
        self.assertEqual(["S31420"], [s["symbol"] for s in fsw_to_sign(left_eye)["symbols"]])

    def test_custom_shifted_bare_marker_is_not_promoted(self):
        # Bare mouth deliberately shifted far from its standard placement inside
        # S2ff00 keeps S2ff00 + bare marker because placement would not be the same.
        out = canonicalize("M518x518S2ff00482x482S35010494x492")
        syms = [s["symbol"] for s in fsw_to_sign(out)["symbols"]]
        self.assertEqual(["S2ff00", "S35010"], syms)

    def test_multi_head_snowman_preserves_every_head(self):
        # Sequential mouthing heads at distinct (x, y) stay separate fill=0 heads.
        snowman = "M518x590S34900482x413S36400482x448S34700482x483"
        out = canonicalize(snowman)
        syms = [s["symbol"] for s in fsw_to_sign(out)["symbols"]]
        self.assertEqual(["S34900", "S36400", "S34700"], syms)

    def test_rotated_head_kept_as_host(self):
        # S2ff03 (non-blank head rotation) stacked with S34000 keeps S2ff03 as host.
        out = canonicalize("M518x518S2ff03482x465S34000482x465")
        syms = [s["symbol"] for s in fsw_to_sign(out)["symbols"]]
        self.assertEqual(["S2ff03", "S34010"], syms)

    def test_face_direction_and_rim_take_precedence_and_appear_first(self):
        # A facing / directional head symbol (e.g. head rim S30007 or face direction
        # S30701 / S30800) takes precedence over co-located feature heads and appears first.
        rim_cases = [
            (["S30a00482x487", "S34c00482x487", "S30007482x487"], ["S30007", "S30a30", "S34c10"]),
            (["S35000482x482", "S30a00482x482", "S30701482x482"], ["S30701", "S30a30", "S35010"]),
            # Oversized S30800 (top arrow shifts glyph y up by 9 px from its 36x36 circle):
            (["S35000482x482", "S30a00482x482", "S30800482x473"], ["S30800", "S30a30", "S35010"]),
        ]
        for parts, expected in rim_cases:
            outputs = {canonicalize("M550x550" + "".join(p)) for p in permutations(parts)}
            self.assertEqual(1, len(outputs))
            out = next(iter(outputs))
            syms = [s["symbol"] for s in fsw_to_sign(out)["symbols"]]
            self.assertEqual(expected, syms)
            self.assertEqual(out, canonicalize(out))

    def test_randomized_order_keeps_face_circle_before_bare_facial_markers(self):
        # Across randomized input symbol orders, every symbol with a face circle
        # must appear before facial symbols without a face circle (even when a
        # bare marker sits higher on the canvas than the face circle).
        cases = [
            ["S30a30488x488", "S35010495x507", "S30007482x482", "S30740490x470", "S10000515x525"],
            ["S35010495x507", "S31310490x476", "S30a00482x482", "S20500505x520", "S14c20515x525"],
            ["S34c00482x482", "S30a00482x482", "S30701482x482", "S30740490x472"],
        ]
        rng = random.Random(42)
        for tokens in cases:
            expected = canonicalize("M560x560" + "".join(tokens))
            syms = [s["symbol"] for s in fsw_to_sign(expected)["symbols"]]
            face_syms = [s for s in syms if 0x2ff <= int(s[1:4], 16) <= 0x36c]
            circle_flags = [_is_full_head_symbol(s) for s in face_syms]
            # All True (has face circle) must strictly precede all False (bare facial markers).
            self.assertTrue(any(circle_flags))
            self.assertFalse(all(circle_flags))
            self.assertEqual(sorted(circle_flags, reverse=True), circle_flags)
            for _ in range(30):
                shuffled = tokens[:]
                rng.shuffle(shuffled)
                self.assertEqual(expected, canonicalize("M560x560" + "".join(shuffled)))


class CanonicalizeBoxCase(unittest.TestCase):

    def test_box_is_tightened(self):
        # The input box (547) is looser than the symbols require; it is
        # recomputed to the tight bottom-right corner (and the sign centered).
        out = canonicalize("M521x547S20310506x500S33100482x483")
        self.assertTrue(out.startswith("M521x518"))

    def test_box_marker_preserved(self):
        self.assertTrue(canonicalize("L521x547S20310506x500S33100482x483").startswith("L"))
        self.assertTrue(canonicalize("R521x547S20310506x500S33100482x483").startswith("R"))


class CanonicalizeCenterCase(unittest.TestCase):
    """Centering ported from @sutton-signwriting/font-ttf signNormalize: a sign
    is moved so its center sits on (500, 500), pivoting on the face/trunk when
    present and the full bounding box otherwise."""

    def test_centers_horizontally_on_face(self):
        # Face plus a hand far to the right. Horizontal centering pivots on the
        # face (S2ff-S36c), so the face's midpoint lands on 500 - independent of
        # where the hand sits.
        out = canonicalize("M620x540S33000482x460S10000600x500")
        face = next(s for s in fsw_to_sign(out)["symbols"] if s["symbol"] == "S33000")
        left = face["position"][0]
        right = left + get_symbol_size("S33000")[0]
        self.assertEqual(500, int((left + right) / 2))

    def test_normalizes_translation(self):
        # The same sign shifted by a constant offset normalizes to one form.
        base = "M544x527S11511503x500S33100482x482S20600522x495"
        shifted = "M564x547S11511523x520S33100502x502S20600542x515"
        self.assertEqual(canonicalize(base), canonicalize(shifted))


class CanonicalizeContractCase(unittest.TestCase):

    def test_empty_sign_passes_through(self):
        self.assertEqual("M500x500", canonicalize("M500x500"))

    def test_rejects_non_ascii(self):
        with self.assertRaises(ValueError):
            canonicalize("𝠃𝤛𝤵񍉡𝣴𝣵")

    def test_is_idempotent(self):
        for fsw in CORPUS_SIGNS:
            with self.subTest(fsw=fsw):
                once = canonicalize(fsw)
                self.assertEqual(once, canonicalize(once))


class CanonicalizeMultiSignCase(unittest.TestCase):
    """``fsw_to_sign`` absorbs every symbol into the first box, so a whitespace-
    separated multi-sign string must be canonicalized one sign at a time rather
    than merged into a single box."""

    def test_each_sign_canonicalized_independently(self):
        first = "M532x585S30004482x483S1ce02487x518S1ce0a477x533S20500522x508S2eb34512x543S2eb10472x553"
        second = "M522x527S20300497x512S20320507x507S21400479x514S28a02484x474S20e00494x494"
        out = canonicalize(f"{first} {second}")
        self.assertEqual(f"{canonicalize(first)} {canonicalize(second)}", out)

    def test_signs_are_not_merged(self):
        first = "M532x585S30004482x483S1ce02487x518S1ce0a477x533S20500522x508S2eb34512x543S2eb10472x553"
        second = "M522x527S20300497x512S20320507x507S21400479x514S28a02484x474S20e00494x494"
        out = canonicalize(f"{first} {second}")
        self.assertEqual(2, len(out.split()))
        self.assertEqual(2, len(re.findall(r"[MLRB]\d{3}x\d{3}", out)))

    def test_whitespace_only_is_empty(self):
        self.assertEqual("", canonicalize("   "))


class CanonicalizeRenderEquivalenceCase(unittest.TestCase):
    """Canonicalization must preserve the visual appearance of every sign:
    reordering and centering are pixel-identical, and co-located face
    decomposition must keep the same dimensions, low antialiased pixel error,
    and near-100% 1-px-tolerant bidirectional ink coverage."""

    @staticmethod
    def _render(fsw: str, antialiasing: bool = False) -> np.ndarray:
        return np.array(signwriting_to_image(fsw, antialiasing=antialiasing, trust_box=False))

    @staticmethod
    def _render_rgb(fsw: str) -> np.ndarray:
        img = signwriting_to_image(fsw, antialiasing=True, trust_box=False)
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, (0, 0), img)
        return np.array(bg, dtype=np.int16)

    @staticmethod
    def _ink_coverage(orig_rgb: np.ndarray, canon_rgb: np.ndarray):
        ink1 = orig_rgb.mean(axis=-1) < 200
        ink2 = canon_rgb.mean(axis=-1) < 200
        dil1 = np.array(Image.fromarray((ink1 * 255).astype(np.uint8)).filter(ImageFilter.MaxFilter(3))) > 0
        dil2 = np.array(Image.fromarray((ink2 * 255).astype(np.uint8)).filter(ImageFilter.MaxFilter(3))) > 0
        return (
            float((ink1 & dil2).sum()) / max(1, int(ink1.sum())),
            float((ink2 & dil1).sum()) / max(1, int(ink2.sum())),
        )

    def _assert_visually_same(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        orig_fsw: str,
        canon_fsw: str,
        max_mae: float = 20.0,
        min_cov: float = 0.98,
        max_dim_diff: int = 1,
    ):
        orig_rgb = self._render_rgb(orig_fsw)
        canon_rgb = self._render_rgb(canon_fsw)
        self.assertLessEqual(abs(orig_rgb.shape[0] - canon_rgb.shape[0]), max_dim_diff)
        self.assertLessEqual(abs(orig_rgb.shape[1] - canon_rgb.shape[1]), max_dim_diff)
        h = min(orig_rgb.shape[0], canon_rgb.shape[0])
        w = min(orig_rgb.shape[1], canon_rgb.shape[1])
        mae = float(np.abs(orig_rgb[:h, :w] - canon_rgb[:h, :w]).mean())
        self.assertLessEqual(mae, max_mae, f"MAE={mae:.2f} too high for {orig_fsw} -> {canon_fsw}")
        cov12, cov21 = self._ink_coverage(orig_rgb[:h, :w], canon_rgb[:h, :w])
        self.assertGreaterEqual(cov12, min_cov, f"Original ink lost ({cov12:.3f}) for {orig_fsw} -> {canon_fsw}")
        self.assertGreaterEqual(cov21, min_cov, f"Extra canonical ink ({cov21:.3f}) for {orig_fsw} -> {canon_fsw}")

    def test_render_unchanged(self):
        for fsw in CORPUS_SIGNS:
            with self.subTest(fsw=fsw):
                canon = canonicalize(fsw)
                orig_syms = sorted(s["symbol"] for s in fsw_to_sign(fsw)["symbols"])
                canon_syms = sorted(s["symbol"] for s in fsw_to_sign(canon)["symbols"])
                if orig_syms == canon_syms:
                    original = self._render(fsw, antialiasing=False)
                    canonical = self._render(canon, antialiasing=False)
                    self.assertEqual(original.shape, canonical.shape)
                    self.assertTrue(np.array_equal(original, canonical))
                else:
                    self._assert_visually_same(fsw, canon)

    def test_colocated_face_canonicalization_preserves_visual(self):
        face_cases = [
            "M518x518S30a00482x482S35000482x482",
            "M518x518S35000482x482S30a00482x482",
            "M518x518S2ff00482x482S30a30488x488S35010495x507",
            "M518x518S2ff00482x482S30a00482x482S35000482x482",
            "M518x518S2ff00482x482S35010494x492",
            "M518x518S2ff03482x465S34000482x465",
            "M518x518S30007482x482S30a00482x482S34c00482x482",
            "M518x518S30701482x482S30a00482x482S35000482x482",
            "M518x590S34900482x413S36400482x448S34700482x483",
            "M518x550S30a00482x458S34700482x458S34d00482x507",
        ]
        for fsw in face_cases:
            with self.subTest(fsw=fsw):
                self._assert_visually_same(fsw, canonicalize(fsw))

    def test_every_decomposable_face_matches_visual(self):
        # Every entry in face_decompositions.json must render visually close to
        # S2ff00 + bare marker at (dx, dy) with >= 94% 1-px-tolerant ink coverage.
        self.assertGreaterEqual(len(_FACE_DECOMPOSITIONS), 180)
        for sym, (bare_sym, dx, dy) in sorted(_FACE_DECOMPOSITIONS.items()):
            with self.subTest(sym=sym, bare=bare_sym, dx=dx, dy=dy):
                self._assert_visually_same(
                    f"M518x518{sym}482x482",
                    f"M518x518S2ff00482x482{bare_sym}{482 + dx}x{482 + dy}",
                    max_mae=25.0,
                    min_cov=0.94,
                    max_dim_diff=2,
                )


if __name__ == "__main__":
    unittest.main()
