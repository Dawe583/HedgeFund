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

/// Q-family quant engine — causal ensemble momentum + continuation signals.
///
/// For each bar i the score combines ONLY rows <= i:
///   - multi-lookback momentum z: total return over each lookback normalized
///     by vol diffusion scaling (atr_pct * sqrt(L)), averaged across lookbacks
///     so no single horizon dominates;
///   - continuation deviation z: close's distance from its rolling mean in
///     ATR units, riding extensions rather than fading them (the sign the
///     F5/F7 ledger evidence supports at hourly cadence).
/// Output per bar: 1 = long, 2 = short, 3 = flat/exit, 0 = no opinion.
/// The computation is a pure function of the input prefix, so a series
/// computed on a full frame agrees at every index with one computed on any
/// truncation of the same frame — the harness's anti-lookahead discipline
/// is preserved by construction, not by promise.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn quant_ensemble_signals<'py>(
    py: Python<'py>,
    close: PyReadonlyArray1<'py, f64>,
    atr_pct: PyReadonlyArray1<'py, f64>,
    lookbacks: Vec<usize>,
    dev_lookback: usize,
    entry_z: f64,
    exit_z: f64,
    w_mom: f64,
    w_dev: f64,
    vol_floor_pct: f64,
    vol_ceiling_pct: f64,
) -> PyResult<Bound<'py, PyArray1<i8>>> {
    let close = close.as_array();
    let atr = atr_pct.as_array();
    let n = close.len();
    if atr.len() != n {
        return Err(PyValueError::new_err(
            "close and atr_pct must have the same length",
        ));
    }
    if lookbacks.is_empty() {
        return Err(PyValueError::new_err(
            "at least one momentum lookback is required",
        ));
    }
    let max_lb = lookbacks.iter().copied().max().unwrap_or(0);

    // Rolling sum of closes for the deviation mean, maintained incrementally
    // so the whole pass is O(n) after warm-up.
    let mut out = vec![0i8; n];
    let mut dev_sum = 0.0f64;
    let mut dev_count = 0usize;

    for i in 0..n {
        // maintain the rolling window over (i - dev_lookback, i]
        dev_sum += close[i];
        dev_count += 1;
        if dev_count > dev_lookback {
            dev_sum -= close[i - dev_lookback];
            dev_count -= 1;
        }

        let a = atr[i];
        if !a.is_finite() || a <= 0.0 || !close[i].is_finite() || close[i] <= 0.0 {
            continue;
        }
        let vol_pct = a * 100.0;
        if vol_pct < vol_floor_pct || vol_pct > vol_ceiling_pct {
            continue;
        }
        if i < max_lb + 1 || i < dev_lookback {
            continue;
        }

        // ensemble momentum z across lookbacks
        let mut zsum = 0.0;
        let mut used = 0usize;
        for &lb in &lookbacks {
            let then = close[i - lb];
            if then.is_finite() && then > 0.0 {
                let total_ret = close[i] / then - 1.0;
                let window_vol = a * (lb as f64).sqrt();
                if window_vol > 0.0 {
                    zsum += total_ret / window_vol;
                    used += 1;
                }
            }
        }
        if used == 0 {
            continue;
        }
        let mom_z = zsum / used as f64;

        let dev_mean = dev_sum / dev_count as f64;
        let atr_abs = a * close[i];
        if atr_abs <= 0.0 {
            continue;
        }
        let dev_z = (close[i] - dev_mean) / atr_abs;

        let score = w_mom * mom_z + w_dev * dev_z;

        if score >= entry_z {
            out[i] = 1;
        } else if score <= -entry_z {
            out[i] = 2;
        } else if score.abs() < exit_z {
            out[i] = 3;
        }
    }
    Ok(PyArray1::from_vec(py, out))
}

#[pymodule]
fn hedgefund_native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(barrier_labels, module)?)?;
    module.add_function(wrap_pyfunction!(quant_ensemble_signals, module)?)
}
