use numpy::{PyArray1, PyReadonlyArray1};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

#[pyfunction]
fn barrier_labels<'py>(
    py: Python<'py>,
    close: PyReadonlyArray1<'py, f64>,
    high: PyReadonlyArray1<'py, f64>,
    low: PyReadonlyArray1<'py, f64>,
    atr: PyReadonlyArray1<'py, f64>,
    horizon: usize,
    rr: f64,
) -> PyResult<Bound<'py, PyArray1<i8>>> {
    let close = close.as_array();
    let high = high.as_array();
    let low = low.as_array();
    let atr = atr.as_array();
    let n = close.len();
    if high.len() != n || low.len() != n || atr.len() != n {
        return Err(PyValueError::new_err(
            "label inputs must have the same length",
        ));
    }

    let mut labels = vec![0; n];
    for i in 0..n.saturating_sub(horizon) {
        let offset = rr * atr[i];
        let up = close[i] + offset;
        let down = close[i] - offset;
        let mut hit_down = false;
        for j in i + 1..=i + horizon {
            // The existing label gives the upper barrier priority across the window.
            if high[j] >= up {
                labels[i] = 1;
                break;
            }
            hit_down |= low[j] <= down;
        }
        if labels[i] == 0 && hit_down {
            labels[i] = -1;
        }
    }
    Ok(PyArray1::from_vec(py, labels))
}

#[pymodule]
fn hedgefund_native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(barrier_labels, module)?)
}
