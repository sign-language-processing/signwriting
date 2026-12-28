//! Pure-Rust core for Formal SignWriting (FSW/SWU parsing, tokenization, and canonicalization).

pub mod canonicalize;
pub mod face_data;
pub mod formats;
pub mod glyphs;
pub mod tokenizer;

pub use canonicalize::{
    canonical_order_raw, canonicalize, is_full_head_symbol, order_matters, symbols_share_ink, CanonicalizeError,
};
pub use formats::{fsw_to_sign, fsw_to_swu, py_space, swu_to_fsw, Placed, Sign};
pub use glyphs::get_symbol_size;
pub use tokenizer::{for_each_token, text_to_signs, text_to_tokens, tokens_to_text};
