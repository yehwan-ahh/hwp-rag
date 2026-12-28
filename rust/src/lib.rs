//! hwp-rag의 무거운 부분. 없으면 파이썬 코드가 같은 일을 한다.
//!
//! 본 제품은 한글과컴퓨터의 한글 문서 파일(.hwp) 공개 문서를 참고하여 개발하였습니다.
mod search;
mod source;
mod text;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

type Units = Vec<(u32, &'static str, Vec<u32>, Vec<String>)>;

fn failed(error: source::Error) -> PyErr {
    PyValueError::new_err(error.to_string())
}

#[pyfunction]
fn hwpx_units(py: Python, path: &str) -> PyResult<Units> {
    py.detach(|| source::hwpx(path)).map_err(failed)
}

#[pyfunction]
fn hwp_section(py: Python, section: u32, data: &[u8], compressed: bool) -> PyResult<Units> {
    py.detach(|| source::hwp_section(section, data, compressed)).map_err(failed)
}

#[pyfunction]
fn norm(text: &str) -> String {
    text::norm(text)
}

#[pyfunction]
fn reference(py: Python, parts: Vec<String>) -> Vec<String> {
    py.detach(|| text::reference(&parts))
}

#[pyfunction]
fn coverage(py: Python, reference: Vec<String>, markdown: &str) -> Option<f64> {
    py.detach(|| text::coverage(&reference, markdown))
}

#[pyfunction]
fn split_row(line: &str) -> Vec<&str> {
    text::split_row(line)
}

#[pyfunction]
fn is_number(text: &str) -> bool {
    text::is_number(text)
}

#[pyfunction]
fn cell_text(cell: &str) -> String {
    text::cell_text(cell)
}

#[pyfunction]
fn mark_merged(py: Python, plain: &str, repeated: &str) -> String {
    py.detach(|| text::mark_merged(plain, repeated))
}

#[pyfunction]
fn restore_symbols(py: Python, marked: &str, parts: Vec<String>, bullets: &str) -> String {
    py.detach(|| text::restore_symbols(marked, &parts, bullets))
}

#[pyclass(frozen)]
struct Index(search::Index);

#[pymethods]
impl Index {
    /// parts: (청크 번호, 머리 부분, 본문이나 행 하나)
    #[new]
    fn new(py: Python, chunks: Vec<String>, parts: Vec<(u32, String, String)>) -> Self {
        let parts = parts.into_iter().map(|(chunk, head, body)| search::Part { chunk, head, body }).collect();
        Self(py.detach(|| search::Index::new(chunks, parts)))
    }

    fn chunks(&self, py: Python, query: &str, top: usize) -> Vec<u32> {
        py.detach(|| self.0.chunks(query, top))
    }

    fn rows(&self, py: Python, query: &str, max_chars: usize) -> Vec<(u32, Vec<u32>)> {
        py.detach(|| self.0.rows(query, max_chars))
    }
}

#[pymodule]
fn _native(m: &Bound<PyModule>) -> PyResult<()> {
    m.add_class::<Index>()?;
    m.add_function(wrap_pyfunction!(hwpx_units, m)?)?;
    m.add_function(wrap_pyfunction!(hwp_section, m)?)?;
    m.add_function(wrap_pyfunction!(norm, m)?)?;
    m.add_function(wrap_pyfunction!(reference, m)?)?;
    m.add_function(wrap_pyfunction!(coverage, m)?)?;
    m.add_function(wrap_pyfunction!(split_row, m)?)?;
    m.add_function(wrap_pyfunction!(cell_text, m)?)?;
    m.add_function(wrap_pyfunction!(is_number, m)?)?;
    m.add_function(wrap_pyfunction!(mark_merged, m)?)?;
    m.add_function(wrap_pyfunction!(restore_symbols, m)?)?;
    Ok(())
}
