//! Thin PyO3 bindings exposing the pure-Rust `signwriting` core to Python.

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

fn map_err(e: impl std::fmt::Display) -> PyErr {
    PyValueError::new_err(e.to_string())
}

#[pyfunction]
fn canonicalize(fsw: &str) -> PyResult<String> {
    signwriting::canonicalize(fsw).map_err(map_err)
}

type RawOrdered = (String, Vec<(String, i32, i32)>);

#[pyfunction]
fn canonical_order_raw(fsw: &str) -> PyResult<RawOrdered> {
    let (box_letter, syms) = signwriting::canonical_order_raw(fsw).map_err(map_err)?;
    let out = syms
        .into_iter()
        .map(|(k, x, y)| (std::str::from_utf8(&k).unwrap().to_owned(), x, y))
        .collect();
    Ok(((box_letter as char).to_string(), out))
}

#[pyfunction]
fn order_matters(a_sym: &str, ax: i32, ay: i32, b_sym: &str, bx: i32, by: i32) -> PyResult<bool> {
    signwriting::order_matters(a_sym, ax, ay, b_sym, bx, by).map_err(map_err)
}

#[pyfunction]
fn symbols_share_ink(a_sym: &str, ax: i32, ay: i32, b_sym: &str, bx: i32, by: i32) -> PyResult<bool> {
    signwriting::symbols_share_ink(a_sym, ax, ay, b_sym, bx, by).map_err(map_err)
}

#[pyfunction]
fn is_full_head_symbol(symbol: &str) -> bool {
    signwriting::is_full_head_symbol(symbol)
}

#[pyfunction]
fn get_symbol_size(symbol: &str) -> PyResult<(i32, i32)> {
    signwriting::get_symbol_size(symbol).ok_or_else(|| PyValueError::new_err(format!("invalid symbol: {symbol}")))
}

#[pyfunction]
fn fsw_to_sign<'py>(py: Python<'py>, fsw: &str) -> PyResult<Bound<'py, PyDict>> {
    let sign = signwriting::fsw_to_sign(fsw);
    let k_symbol = pyo3::intern!(py, "symbol");
    let k_position = pyo3::intern!(py, "position");
    let k_box = pyo3::intern!(py, "box");
    let k_symbols = pyo3::intern!(py, "symbols");

    let box_dict = PyDict::new(py);
    let box_str = [sign.box_symbol];
    box_dict.set_item(k_symbol, std::str::from_utf8(&box_str).unwrap())?;
    box_dict.set_item(k_position, PyTuple::new(py, [sign.box_position.0, sign.box_position.1])?)?;

    let syms = PyList::empty(py);
    for (key, x, y) in sign.symbols {
        let d = PyDict::new(py);
        d.set_item(k_symbol, std::str::from_utf8(&key).unwrap())?;
        d.set_item(k_position, PyTuple::new(py, [x, y])?)?;
        syms.append(d)?;
    }

    let root = PyDict::new(py);
    root.set_item(k_box, box_dict)?;
    root.set_item(k_symbols, syms)?;
    Ok(root)
}

#[pyfunction]
fn swu_to_fsw(swu: &str) -> String {
    signwriting::swu_to_fsw(swu)
}

#[pyfunction]
fn fsw_to_swu(fsw: &str) -> PyResult<String> {
    signwriting::fsw_to_swu(fsw).map_err(map_err)
}

#[pyfunction]
fn text_to_signs(fsw: &str) -> String {
    signwriting::text_to_signs(fsw)
}

#[pyfunction]
#[pyo3(signature = (text, box_position = false))]
fn text_to_tokens(text: &str, box_position: bool) -> Vec<String> {
    signwriting::text_to_tokens(text, box_position)
}

#[pyfunction]
fn tokens_to_text(tokenized: &str) -> String {
    signwriting::tokens_to_text(tokenized)
}

#[pymodule]
fn _rust(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(canonicalize, m)?)?;
    m.add_function(wrap_pyfunction!(canonical_order_raw, m)?)?;
    m.add_function(wrap_pyfunction!(order_matters, m)?)?;
    m.add_function(wrap_pyfunction!(symbols_share_ink, m)?)?;
    m.add_function(wrap_pyfunction!(is_full_head_symbol, m)?)?;
    m.add_function(wrap_pyfunction!(get_symbol_size, m)?)?;
    m.add_function(wrap_pyfunction!(fsw_to_sign, m)?)?;
    m.add_function(wrap_pyfunction!(swu_to_fsw, m)?)?;
    m.add_function(wrap_pyfunction!(fsw_to_swu, m)?)?;
    m.add_function(wrap_pyfunction!(text_to_signs, m)?)?;
    m.add_function(wrap_pyfunction!(text_to_tokens, m)?)?;
    m.add_function(wrap_pyfunction!(tokens_to_text, m)?)?;
    Ok(())
}
