use numpy::{PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::exceptions::{PyOverflowError, PyValueError};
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

/// Per-bucket signed volume over one ordered batch of prints.
///
/// The stage 3B candidate: Python keeps I/O, symbol mapping, tick conversion
/// and persistence, so no float crosses this boundary and every sum is exact.
/// `size_ticks` is the print size already scaled to integer ticks, `side` is
/// 1 buyer-initiated, -1 seller-initiated, 0 unknown, and `valid` marks the
/// prints the producer can vouch for — a masked-out print is skipped whole,
/// side and size included, because the mask means "unusable", not "zero".
///
/// Unknown is not zero: an unknown-side print counts in `trade_count` but in
/// neither side sum, and a bucket with no known side reports `has_signed`
/// false instead of a signed value of 0. Only buckets present in the input are
/// returned, so a silent hour yields no row rather than an invented zero.
///
/// Timestamps must be non-decreasing — Python sorts before the call — and
/// accumulation is checked, so an overflowing bucket raises instead of
/// wrapping. Bucket keys floor (`div_euclid`), matching Python's `//`.
#[pyfunction]
fn signed_flow_buckets<'py>(
    py: Python<'py>,
    ts_ns: PyReadonlyArray1<'py, i64>,
    size_ticks: PyReadonlyArray1<'py, i64>,
    side: PyReadonlyArray1<'py, i8>,
    valid: PyReadonlyArray1<'py, bool>,
    bucket_ns: i64,
) -> PyResult<(
    Bound<'py, PyArray1<i64>>,
    Bound<'py, PyArray1<i64>>,
    Bound<'py, PyArray1<i64>>,
    Bound<'py, PyArray1<i64>>,
    Bound<'py, PyArray1<bool>>,
)> {
    let ts = ts_ns.as_array();
    let size = size_ticks.as_array();
    let direction = side.as_array();
    let ok = valid.as_array();
    let n = ts.len();
    if size.len() != n || direction.len() != n || ok.len() != n {
        return Err(PyValueError::new_err(
            "signed flow inputs must have the same length",
        ));
    }
    if bucket_ns <= 0 {
        return Err(PyValueError::new_err("bucket_ns must be positive"));
    }

    let mut starts: Vec<i64> = Vec::new();
    let mut buy: Vec<i64> = Vec::new();
    let mut sell: Vec<i64> = Vec::new();
    let mut count: Vec<i64> = Vec::new();
    let mut previous: Option<i64> = None;

    for i in 0..n {
        let t = ts[i];
        if let Some(before) = previous {
            if t < before {
                return Err(PyValueError::new_err(format!(
                    "timestamps must be non-decreasing: index {i} goes back from {before} to {t}"
                )));
            }
        }
        previous = Some(t);
        if !ok[i] {
            continue;
        }
        let signed_side = direction[i];
        if !(-1..=1).contains(&signed_side) {
            return Err(PyValueError::new_err(format!(
                "side codes must be -1, 0 or 1: index {i} is {signed_side}"
            )));
        }
        let ticks = size[i];
        if ticks < 0 {
            return Err(PyValueError::new_err(format!(
                "sizes must be non-negative ticks: index {i} is {ticks}"
            )));
        }
        let start = t
            .div_euclid(bucket_ns)
            .checked_mul(bucket_ns)
            .ok_or_else(|| {
                PyOverflowError::new_err(format!("bucket start overflows i64 at index {i}"))
            })?;
        if starts.last().copied() != Some(start) {
            starts.push(start);
            buy.push(0);
            sell.push(0);
            count.push(0);
        }
        let bucket = starts.len() - 1;
        count[bucket] = count[bucket]
            .checked_add(1)
            .ok_or_else(|| PyOverflowError::new_err("trade count overflows i64"))?;
        let sums = if signed_side > 0 {
            &mut buy
        } else if signed_side < 0 {
            &mut sell
        } else {
            continue;
        };
        sums[bucket] = sums[bucket].checked_add(ticks).ok_or_else(|| {
            PyOverflowError::new_err(format!("side volume overflows i64 at index {i}"))
        })?;
    }

    // `buy + sell > 0` in the desk; written as two comparisons so the check
    // itself cannot overflow.
    let has_signed: Vec<bool> = buy
        .iter()
        .zip(&sell)
        .map(|(b, s)| *b > 0 || *s > 0)
        .collect();

    Ok((
        PyArray1::from_vec(py, starts),
        PyArray1::from_vec(py, buy),
        PyArray1::from_vec(py, sell),
        PyArray1::from_vec(py, count),
        PyArray1::from_vec(py, has_signed),
    ))
}

/// Fixed-quantity long-spot / short-perp carry book economics.
///
/// Inputs are aligned hourly bars. `funding_rate[i]` and `funding_mark[i]`
/// belong to the settlement at bar i's open; because the pair enters at the
/// first bar open, index 0 never accrues to it. Quantity is normalized to one
/// base unit. Committed capital is the fully paid spot leg, isolated perp
/// margin, and entry fees. The returned series are raw quote-currency amounts
/// for that one-unit book; Python divides by committed capital and owns data
/// alignment, cash benchmarks, and reporting.
///
/// Margin headroom uses the adverse intra-bar high for the short leg after
/// crediting the settlement at that bar's open. It is an isolated-margin
/// estimate, not venue-certified liquidation logic. A ratio at or below one
/// is reported as a liquidation; the economics still continue so the caller
/// can measure the counterfactual, but validation must reject liquidation.
#[pyfunction]
#[allow(clippy::too_many_arguments, clippy::type_complexity)]
fn carry_book_replay<'py>(
    py: Python<'py>,
    spot_open: PyReadonlyArray1<'py, f64>,
    spot_close: PyReadonlyArray1<'py, f64>,
    perp_open: PyReadonlyArray1<'py, f64>,
    perp_high: PyReadonlyArray1<'py, f64>,
    perp_close: PyReadonlyArray1<'py, f64>,
    funding_rate: PyReadonlyArray1<'py, f64>,
    funding_mark: PyReadonlyArray1<'py, f64>,
    leverage: f64,
    spot_fee_bps: f64,
    perp_fee_bps: f64,
    maintenance_margin_rate: f64,
) -> PyResult<(
    Bound<'py, PyArray1<f64>>,
    Bound<'py, PyArray1<f64>>,
    Bound<'py, PyArray1<f64>>,
    f64,
    i64,
)> {
    let so = spot_open.as_array();
    let sc = spot_close.as_array();
    let po = perp_open.as_array();
    let ph = perp_high.as_array();
    let pc = perp_close.as_array();
    let fr = funding_rate.as_array();
    let fm = funding_mark.as_array();
    let n = sc.len();
    if so.len() != n
        || po.len() != n
        || ph.len() != n
        || pc.len() != n
        || fr.len() != n
        || fm.len() != n
    {
        return Err(PyValueError::new_err(
            "carry replay inputs must have the same length",
        ));
    }
    if n < 2 {
        return Err(PyValueError::new_err(
            "carry replay needs at least two bars",
        ));
    }
    if !(1.0..=8.0).contains(&leverage) {
        return Err(PyValueError::new_err("leverage must lie in [1, 8]"));
    }
    if !(0.0..1.0).contains(&maintenance_margin_rate) || maintenance_margin_rate >= 1.0 / leverage {
        return Err(PyValueError::new_err(
            "maintenance margin must be in [0, 1/leverage)",
        ));
    }
    for i in 0..n {
        let values = [so[i], sc[i], po[i], ph[i], pc[i], fr[i], fm[i]];
        if values.iter().any(|x| !x.is_finite())
            || so[i] <= 0.0
            || sc[i] <= 0.0
            || po[i] <= 0.0
            || ph[i] <= 0.0
            || pc[i] <= 0.0
            || fm[i] <= 0.0
            || ph[i] < pc[i].max(po[i])
        {
            return Err(PyValueError::new_err(format!(
                "invalid carry input at index {i}"
            )));
        }
    }

    let entry_fee = so[0] * spot_fee_bps / 10_000.0 + po[0] * perp_fee_bps / 10_000.0;
    let exit_fee = sc[n - 1] * spot_fee_bps / 10_000.0 + pc[n - 1] * perp_fee_bps / 10_000.0;
    let initial_margin = po[0] / leverage;
    let committed = so[0] + initial_margin + entry_fee;

    let mut equity = vec![0.0; n];
    let mut funding_curve = vec![0.0; n];
    let mut basis_curve = vec![0.0; n];
    let mut funding = 0.0;
    let mut worst_headroom = f64::INFINITY;
    let mut liquidation = -1i64;

    for i in 0..n {
        if i > 0 {
            // Positive funding is paid by longs to shorts; the book is short.
            funding += fr[i] * fm[i];
        }
        let adverse_margin = initial_margin + funding + (po[0] - ph[i]);
        if maintenance_margin_rate > 0.0 {
            let headroom = adverse_margin / (maintenance_margin_rate * ph[i]);
            worst_headroom = worst_headroom.min(headroom);
            if liquidation < 0 && headroom <= 1.0 {
                liquidation = i as i64;
            }
        }
        let basis = (sc[i] - so[0]) + (po[0] - pc[i]);
        let exit_cost = if i == n - 1 { exit_fee } else { 0.0 };
        equity[i] = committed + basis + funding - entry_fee - exit_cost;
        funding_curve[i] = funding;
        basis_curve[i] = basis;
    }

    if !worst_headroom.is_finite() {
        worst_headroom = f64::INFINITY;
    }
    Ok((
        PyArray1::from_vec(py, equity),
        PyArray1::from_vec(py, funding_curve),
        PyArray1::from_vec(py, basis_curve),
        worst_headroom,
        liquidation,
    ))
}

fn leadlag_others(target: usize) -> [usize; 2] {
    match target {
        0 => [1, 2],
        1 => [0, 2],
        _ => [0, 1],
    }
}

fn solve5(mut a: [[f64; 5]; 5], mut b: [f64; 5]) -> Result<[f64; 5], String> {
    for col in 0..5 {
        let mut pivot = col;
        for row in col + 1..5 {
            if a[row][col].abs() > a[pivot][col].abs() {
                pivot = row;
            }
        }
        if !a[pivot][col].is_finite() || a[pivot][col].abs() < 1e-12 {
            return Err(format!(
                "singular lead-lag normal equations at column {col}"
            ));
        }
        if pivot != col {
            a.swap(pivot, col);
            b.swap(pivot, col);
        }
        for row in col + 1..5 {
            let factor = a[row][col] / a[col][col];
            a[row][col] = 0.0;
            for k in col + 1..5 {
                a[row][k] -= factor * a[col][k];
            }
            b[row] -= factor * b[col];
        }
    }
    let mut x = [0.0; 5];
    for row in (0..5).rev() {
        let mut acc = b[row];
        for k in row + 1..5 {
            acc -= a[row][k] * x[k];
        }
        x[row] = acc / a[row][row];
    }
    if x.iter().all(|v| v.is_finite()) {
        Ok(x)
    } else {
        Err("non-finite lead-lag regression coefficients".to_string())
    }
}

/// Fit the fixed cross-asset lead-lag ridge model on one training close matrix.
///
/// Rows are consecutive 4h bars and columns are exactly BTC, ETH, SOL. For a
/// target asset, features are only the other two assets' current and previous
/// close-close returns; the target's own returns are excluded so the model
/// measures cross-asset information transmission rather than momentum or a
/// cointegration reversion trade. Rows of the 3x5 output are
/// `[intercept, other0_now, other0_prev, other1_now, other1_prev]` converted
/// back to raw feature units after fitting standardized ridge regression with
/// an unpenalized intercept.
#[pyfunction]
fn leadlag_fit<'py>(
    py: Python<'py>,
    close: PyReadonlyArray2<'py, f64>,
    ridge: f64,
) -> PyResult<Bound<'py, PyArray2<f64>>> {
    let close = close.as_array();
    let shape = close.shape();
    let n = shape[0];
    if shape[1] != 3 {
        return Err(PyValueError::new_err(
            "lead-lag close matrix must have exactly three assets",
        ));
    }
    if n < 30 {
        return Err(PyValueError::new_err(
            "lead-lag fit needs at least thirty 4h bars",
        ));
    }
    if !(0.0..1e12).contains(&ridge) || !ridge.is_finite() {
        return Err(PyValueError::new_err(
            "ridge must be finite and nonnegative",
        ));
    }
    for value in close.iter() {
        if !value.is_finite() || *value <= 0.0 {
            return Err(PyValueError::new_err(
                "lead-lag closes must be positive and finite",
            ));
        }
    }

    let mut ret = vec![0.0; n * 3];
    for t in 1..n {
        for a in 0..3 {
            ret[t * 3 + a] = close[(t, a)] / close[(t - 1, a)] - 1.0;
        }
    }

    let mut coefficients = vec![vec![0.0; 5]; 3];
    for target in 0..3 {
        let others = leadlag_others(target);
        let samples: Vec<usize> = (2..=n - 2).collect();
        let m = samples.len() as f64;
        let mut mean = [0.0; 4];
        let mut var = [0.0; 4];
        for &t in &samples {
            let x = [
                ret[t * 3 + others[0]],
                ret[(t - 1) * 3 + others[0]],
                ret[t * 3 + others[1]],
                ret[(t - 1) * 3 + others[1]],
            ];
            for k in 0..4 {
                mean[k] += x[k] / m;
            }
        }
        for &t in &samples {
            let x = [
                ret[t * 3 + others[0]],
                ret[(t - 1) * 3 + others[0]],
                ret[t * 3 + others[1]],
                ret[(t - 1) * 3 + others[1]],
            ];
            for k in 0..4 {
                var[k] += (x[k] - mean[k]).powi(2) / m;
            }
        }
        let mut scale = [0.0; 4];
        for k in 0..4 {
            scale[k] = var[k].sqrt();
            if !scale[k].is_finite() || scale[k] < 1e-10 {
                return Err(PyValueError::new_err(
                    "lead-lag training feature is degenerate",
                ));
            }
        }

        let mut normal = [[0.0; 5]; 5];
        let mut rhs = [0.0; 5];
        for &t in &samples {
            let raw = [
                ret[t * 3 + others[0]],
                ret[(t - 1) * 3 + others[0]],
                ret[t * 3 + others[1]],
                ret[(t - 1) * 3 + others[1]],
            ];
            let mut x = [1.0; 5];
            for k in 0..4 {
                x[k + 1] = (raw[k] - mean[k]) / scale[k];
            }
            let y = ret[(t + 1) * 3 + target];
            for row in 0..5 {
                rhs[row] += x[row] * y;
                for col in 0..5 {
                    normal[row][col] += x[row] * x[col];
                }
            }
        }
        for k in 1..5 {
            normal[k][k] += ridge;
        }
        let beta = solve5(normal, rhs).map_err(PyValueError::new_err)?;
        let mut raw_intercept = beta[0];
        for k in 0..4 {
            let raw_beta = beta[k + 1] / scale[k];
            coefficients[target][k + 1] = raw_beta;
            raw_intercept -= raw_beta * mean[k];
        }
        coefficients[target][0] = raw_intercept;
    }

    PyArray2::from_vec2(py, &coefficients).map_err(|exc| PyValueError::new_err(exc.to_string()))
}

/// Replay the fixed lead-lag model with shared cash and hourly funding.
///
/// All matrices use rows as UTC bars/hours and columns as BTC, ETH, SOL. The
/// 4h open/close matrices have one row per bar; funding rate and mark matrices
/// have exactly four hourly rows per bar. Funding at a bar open is charged to
/// the position carried into that boundary before rebalancing; the following
/// three hourly settlements use the post-rebalance position. Positive funding
/// costs longs and pays shorts. Target weights come only from returns whose
/// close is complete before the bar open, are volatility scaled, capped per
/// asset, scaled to a gross ceiling, and include proportional stress costs.
/// The final close liquidates all positions and charges exit cost.
#[pyfunction]
#[allow(clippy::too_many_arguments, clippy::type_complexity)]
fn leadlag_replay<'py>(
    py: Python<'py>,
    open: PyReadonlyArray2<'py, f64>,
    close: PyReadonlyArray2<'py, f64>,
    hourly_open: PyReadonlyArray2<'py, f64>,
    funding_rate: PyReadonlyArray2<'py, f64>,
    coefficients: PyReadonlyArray2<'py, f64>,
    vol_window: usize,
    max_asset_weight: f64,
    max_gross_weight: f64,
    fee_bps: f64,
) -> PyResult<(
    Bound<'py, PyArray1<f64>>,
    Bound<'py, PyArray2<f64>>,
    Bound<'py, PyArray1<f64>>,
    Bound<'py, PyArray1<f64>>,
    f64,
)> {
    let open = open.as_array();
    let close = close.as_array();
    let hourly_open = hourly_open.as_array();
    let funding_rate = funding_rate.as_array();
    let coefficients = coefficients.as_array();
    let n = open.shape()[0];
    if open.shape()[1] != 3
        || close.shape() != open.shape()
        || coefficients.shape() != [3, 5]
        || hourly_open.shape() != [n * 4, 3]
        || funding_rate.shape() != [n * 4, 3]
    {
        return Err(PyValueError::new_err(
            "invalid lead-lag replay matrix shapes",
        ));
    }
    if n < 2 || vol_window < 2 || vol_window >= n {
        return Err(PyValueError::new_err(
            "lead-lag replay needs n > vol_window >= 2",
        ));
    }
    if !(0.0..=1.0).contains(&max_asset_weight)
        || !(0.0..=3.0).contains(&max_gross_weight)
        || !(0.0..1_000.0).contains(&fee_bps)
    {
        return Err(PyValueError::new_err(
            "invalid lead-lag weight or fee configuration",
        ));
    }
    for value in open.iter().chain(close.iter()).chain(hourly_open.iter()) {
        if !value.is_finite() || *value <= 0.0 {
            return Err(PyValueError::new_err(
                "lead-lag prices must be positive and finite",
            ));
        }
    }
    for value in funding_rate.iter().chain(coefficients.iter()) {
        if !value.is_finite() {
            return Err(PyValueError::new_err(
                "lead-lag rates and coefficients must be finite",
            ));
        }
    }

    let mut ret = vec![0.0; n * 3];
    for t in 1..n {
        for a in 0..3 {
            ret[t * 3 + a] = close[(t, a)] / close[(t - 1, a)] - 1.0;
        }
    }

    let fee_rate = fee_bps / 10_000.0;
    let mut cash = 1.0;
    let mut units = [0.0; 3];
    let mut equity = vec![0.0; n];
    let mut weights = vec![vec![0.0; 3]; n];
    let mut funding_curve = vec![0.0; n];
    let mut cost_curve = vec![0.0; n];
    let mut funding_cum = 0.0;
    let mut cost_cum = 0.0;
    let mut turnover = 0.0;

    for i in 0..n {
        let hour0 = i * 4;
        for a in 0..3 {
            let payment = units[a] * funding_rate[(hour0, a)] * hourly_open[(hour0, a)];
            cash -= payment;
            funding_cum -= payment;
        }

        let mut open_equity = cash;
        for a in 0..3 {
            open_equity += units[a] * open[(i, a)];
        }
        if !open_equity.is_finite() || open_equity <= 0.0 {
            return Err(PyValueError::new_err(format!(
                "lead-lag open equity became non-positive at bar {i}"
            )));
        }

        let mut target = [0.0; 3];
        let t = i.saturating_sub(1);
        if i > 0 && t >= vol_window && t >= 2 {
            let mut gross = 0.0;
            for asset in 0..3 {
                let others = leadlag_others(asset);
                let c0 = coefficients[(asset, 0)];
                let mut prediction = c0
                    + coefficients[(asset, 1)] * ret[t * 3 + others[0]]
                    + coefficients[(asset, 2)] * ret[(t - 1) * 3 + others[0]]
                    + coefficients[(asset, 3)] * ret[t * 3 + others[1]]
                    + coefficients[(asset, 4)] * ret[(t - 1) * 3 + others[1]];
                let first = t + 1 - vol_window;
                let count = vol_window as f64;
                let mut mean = 0.0;
                for u in first..=t {
                    mean += ret[u * 3 + asset] / count;
                }
                let mut var = 0.0;
                for u in first..=t {
                    var += (ret[u * 3 + asset] - mean).powi(2) / count;
                }
                let vol = var.sqrt();
                if prediction.is_finite() && vol.is_finite() && vol > 1e-10 {
                    prediction /= 2.0 * vol;
                    target[asset] = prediction.clamp(-max_asset_weight, max_asset_weight);
                    gross += target[asset].abs();
                }
            }
            if gross > max_gross_weight && gross > 0.0 {
                let scale = max_gross_weight / gross;
                for asset in 0..3 {
                    target[asset] *= scale;
                }
            }
        }

        for a in 0..3 {
            let desired_units = target[a] * open_equity / open[(i, a)];
            let delta_units = desired_units - units[a];
            let delta_notional = delta_units * open[(i, a)];
            let cost = delta_notional.abs() * fee_rate;
            cash -= delta_notional + cost;
            cost_cum += cost;
            turnover += delta_notional.abs();
            units[a] = desired_units;
            weights[i][a] = target[a];
        }

        for offset in 1..4 {
            let hour = hour0 + offset;
            for a in 0..3 {
                let payment = units[a] * funding_rate[(hour, a)] * hourly_open[(hour, a)];
                cash -= payment;
                funding_cum -= payment;
            }
        }

        let mut close_equity = cash;
        for a in 0..3 {
            close_equity += units[a] * close[(i, a)];
        }
        if i + 1 == n {
            let mut liquidation_cost = 0.0;
            for a in 0..3 {
                let notional = (units[a] * close[(i, a)]).abs();
                liquidation_cost += notional * fee_rate;
                turnover += notional;
            }
            close_equity -= liquidation_cost;
            cost_cum += liquidation_cost;
        }
        if !close_equity.is_finite() || close_equity <= 0.0 {
            return Err(PyValueError::new_err(format!(
                "lead-lag close equity became non-positive at bar {i}"
            )));
        }
        equity[i] = close_equity;
        funding_curve[i] = funding_cum;
        cost_curve[i] = cost_cum;
    }

    Ok((
        PyArray1::from_vec(py, equity),
        PyArray2::from_vec2(py, &weights).map_err(|exc| PyValueError::new_err(exc.to_string()))?,
        PyArray1::from_vec(py, funding_curve),
        PyArray1::from_vec(py, cost_curve),
        turnover,
    ))
}

#[pymodule]
fn hedgefund_native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(barrier_labels, module)?)?;
    module.add_function(wrap_pyfunction!(quant_ensemble_signals, module)?)?;
    module.add_function(wrap_pyfunction!(signed_flow_buckets, module)?)?;
    module.add_function(wrap_pyfunction!(carry_book_replay, module)?)?;
    module.add_function(wrap_pyfunction!(leadlag_fit, module)?)?;
    module.add_function(wrap_pyfunction!(leadlag_replay, module)?)
}
