"""ML pipeline v1 — dependency-light (numpy only).

Flow:
1. dataset from engineered features + triple-barrier labels
2. walk-forward training of a logistic model per fold (strictly causal)
3. probability calibration (10-bin isotonic-style on OOS data)
4. champion/challenger promotion gates -> ModelVersion registry
5. feature drift monitor (Population Stability Index)

The trained gate is used upstream: trade only if calibrated p >= threshold.
"""

from __future__ import annotations

import json
import logging
import math
import re

import numpy as np
import pandas as pd
from sqlalchemy import select

from trading.features import make_labels
from trading.models import ModelVersion

log = logging.getLogger(__name__)

FEATURES = [
    "ret_1",
    "ret_8",
    "ret_32",
    "ema_sep",
    "rsi",
    "atr_pct",
    "rvol",
    "vol_z",
    "trend_strength",
    "body_pct",
    "range_pos",
]


# --------------------------------------------------------------------- model


def _sigmoid(z: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.clip(z, -30, 30)))


def balanced_accuracy(y_true: np.ndarray, preds: np.ndarray) -> float:
    """0.5*(TPR+TNR) — an all-majority predictor scores 0.50, not its accuracy.

    A class absent from y_true contributes 0.0, so a degenerate window can
    never look better than chance here.
    """
    pos = y_true > 0.5
    hit = preds > 0.5
    tpr = float(hit[pos].mean()) if pos.any() else 0.0
    tnr = float((~hit[~pos]).mean()) if (~pos).any() else 0.0
    return 0.5 * (tpr + tnr)


class LogitModel:
    """Plain logistic regression, full-batch Adam, deterministic."""

    def __init__(self, l2: float = 1e-3, lr: float = 0.05, epochs: int = 400):
        self.l2, self.lr, self.epochs = l2, lr, epochs
        self.w: np.ndarray | None = None
        self.mean = np.zeros(0)
        self.std = np.ones(0)
        self.calib_edges = np.linspace(0, 1, 11)
        self.calib_map = np.linspace(0, 1, 11)

    def _prep(self, X: np.ndarray, fit: bool) -> np.ndarray:
        Xf = np.where(np.isfinite(X), X, np.nan)
        if fit:
            # an all-NaN column has no mean to learn: impute 0, scale 1, and
            # zero-fill it before nanmean/nanstd so they never warn per fold
            valid = ~np.isnan(Xf).all(axis=0)
            filled = np.where(valid, Xf, 0.0)
            mean = np.where(valid, np.nanmean(filled, axis=0), 0.0)
            std = np.where(valid, np.nanstd(filled, axis=0), 1.0)
            self.mean = np.where(np.isfinite(mean), mean, 0.0)
            self.std = np.where(np.isfinite(std), std, 1.0) + 1e-9
        return (np.where(np.isnan(Xf), self.mean, Xf) - self.mean) / self.std

    def fit(self, X: np.ndarray, y: np.ndarray):
        Xs = self._prep(X, fit=True)
        n, d = Xs.shape
        Xb = np.hstack([Xs, np.ones((n, 1))])
        rng = np.random.default_rng(7)
        self.w = rng.normal(0, 0.01, d + 1)
        m = v = np.zeros_like(self.w)
        for t in range(1, self.epochs + 1):
            p = _sigmoid(Xb @ self.w)
            grad = Xb.T @ (p - y) / n + self.l2 * self.w
            m = 0.9 * m + 0.1 * grad
            v = 0.999 * v + 0.001 * grad**2
            self.w -= self.lr * m / (np.sqrt(v / (1 - 0.999**t)) + 1e-8)
        return self

    def predict_proba_raw(self, X: np.ndarray) -> np.ndarray:
        assert self.w is not None
        Xs = self._prep(X, fit=False)
        return _sigmoid(np.hstack([Xs, np.ones((len(Xs), 1))]) @ self.w)

    # ---------------------------------------------------------- calibration
    def fit_calibration(self, probs: np.ndarray, y: np.ndarray, bins: int = 10):
        edges = np.quantile(probs, np.linspace(0, 1, bins + 1))
        edges[0], edges[-1] = 0.0, 1.0
        idx = np.clip(np.digitize(probs, edges[1:-1]), 0, bins - 1)
        mapping = np.zeros(bins)
        for b in range(bins):
            mask = idx == b
            mapping[b] = (
                y[mask].mean() if mask.sum() >= 5 else probs[mask].mean() if mask.sum() else 0.5
            )
        self.calib_edges = edges
        self.calib_map = np.clip(mapping, 0.01, 0.99)

    def predict_proba(self, X: np.ndarray) -> np.ndarray:
        raw = self.predict_proba_raw(X)
        idx = np.clip(np.digitize(raw, self.calib_edges[1:-1]), 0, len(self.calib_map) - 1)
        return self.calib_map[idx]


def build_dataset(feats: pd.DataFrame, horizon: int = 6, rr: float = 1.5):
    labels = make_labels(feats, horizon=horizon, rr=rr)
    X = feats[FEATURES].to_numpy(dtype=float)
    y_long = (labels == 1).to_numpy(dtype=float)[96:]
    X = X[96:]
    # learn "long wins" as primary target; short setups are the mirrored case
    return X[:-horizon], y_long[:-horizon]


def walk_forward_train(
    X: np.ndarray,
    y: np.ndarray,
    n_folds: int = 4,
    embargo: int = 24,
    threshold: float | None = None,
) -> dict:
    """Causal WF: train on [0, k), test on [k+embargo, k+embargo+step).

    Each fold's gate threshold is the OOF calibration-probability quantile that
    matches the training label base rate (a ~0.385 base rate yields a reachable
    gate, unlike a hardcoded 0.55). ``threshold`` caps it at the timeframe's
    declared gate — the data may lower it, never raise it past the declared one.
    """
    size = len(X) // (n_folds + 1)
    fold_metrics = []
    models = []
    for k in range(1, n_folds + 1):
        cut = size * k
        test_lo, test_hi = cut + embargo, min(cut + embargo + size, len(X))
        if test_hi - test_lo < 50:
            continue
        m = LogitModel()
        m.fit(X[:cut], y[:cut])
        # calibration on the last 20% of the train window (still causal)
        cal_lo = max(0, cut - size // 5)
        raw = m.predict_proba_raw(X[cal_lo:cut])
        m.fit_calibration(raw, y[cal_lo:cut])
        base_rate = float(y[:cut].mean())
        thr = (
            float(np.quantile(m.predict_proba(X[cal_lo:cut]), 1 - base_rate))
            if 0.0 < base_rate < 1.0
            else 0.5
        )
        if threshold is not None:
            thr = min(thr, threshold)
        y_test = y[test_lo:test_hi]
        preds = (m.predict_proba(X[test_lo:test_hi]) >= thr).astype(float)
        acc = float((preds == y_test).mean())
        long_mask = preds == 1
        prec = float(y_test[long_mask].mean()) if long_mask.any() else 0.0
        fold_metrics.append(
            {
                "fold": k - 1,
                "accuracy": round(acc, 4),
                "precision_long": round(prec, 4),
                "balanced_accuracy": round(balanced_accuracy(y_test, preds), 4),
                "long_rate": round(float(long_mask.mean()), 4),
                "oof_threshold": round(thr, 4),
            }
        )
        models.append(m)
    oof_threshold = (
        round(float(np.mean([f["oof_threshold"] for f in fold_metrics])), 4)
        if fold_metrics
        else None
    )
    return {"folds": fold_metrics, "models": models, "oof_threshold": oof_threshold}


def psi(expected: np.ndarray, actual: np.ndarray, bins: int = 10) -> float:
    """Population Stability Index — >0.25 signals material drift."""
    edges = np.quantile(expected, np.linspace(0, 1, bins + 1))
    edges[0], edges[-1] = -np.inf, np.inf
    e = np.histogram(expected, bins=edges)[0] / max(len(expected), 1)
    a = np.histogram(actual, bins=edges)[0] / max(len(actual), 1)
    e, a = np.clip(e, 1e-6, None), np.clip(a, 1e-6, None)
    return float(((a - e) * np.log(a / e)).sum())


# ------------------------------------------------------------------ registry


def _note_metric(notes: str | None, key: str) -> float | None:
    """Read a metric the gate wrote into ModelVersion.notes — no schema change.

    The gate appends its metrics last, so the last match wins over any
    free-text prefix an operator put in the notes.
    """
    vals = re.findall(rf"\b{re.escape(key)}=([0-9]*\.?[0-9]+)", notes or "")
    return float(vals[-1]) if vals else None


def promote(
    session_factory,
    name: str,
    wf: dict,
    train_window_days: int,
    notes: str = "",
    *,
    psi_val: float | None = None,
) -> bool:
    """Champion/challenger gate: challenger must beat the champion's score.

    The score is balanced accuracy when the folds carry it (an all-majority
    model cannot win by accuracy inflation), compared against the champion's
    own balanced accuracy parsed from its notes, or its oos_accuracy for
    champions trained before balanced accuracy existed. A degenerate long_rate
    (<5% or >95% of test bars predicted long) is rejected outright.

    The final fold's model weights are serialized into the ModelVersion row so
    a restarted worker can load the champion without retraining.
    """
    folds = wf["folds"]
    acc = float(np.mean([f["accuracy"] for f in folds]))
    prec = float(np.mean([f["precision_long"] for f in folds]))
    bal_vals = [f["balanced_accuracy"] for f in folds if "balanced_accuracy" in f]
    bal = float(np.mean(bal_vals)) if bal_vals else None
    lr_vals = [f["long_rate"] for f in folds if "long_rate" in f]
    long_rate = float(np.mean(lr_vals)) if lr_vals else None
    thr = wf.get("oof_threshold")
    if thr is None:
        thr_vals = [f["oof_threshold"] for f in folds if "oof_threshold" in f]
        thr = float(np.mean(thr_vals)) if thr_vals else None
    metrics = ""
    if bal is not None:
        metrics += f" bal_acc={bal:.4f}"
    if long_rate is not None:
        metrics += f" long_rate={long_rate:.4f}"
    if thr is not None:
        metrics += f" oof_thr={float(thr):.4f}"

    weights_blob = serialize(wf["models"][-1]) if wf.get("models") else None
    degenerate = long_rate is not None and not 0.05 <= long_rate <= 0.95
    drifted = psi_val is not None and math.isfinite(psi_val) and psi_val > 0.25

    session = session_factory()
    try:
        champ = (
            session.execute(
                select(ModelVersion)
                .where(ModelVersion.is_champion.is_(True))
                .order_by(ModelVersion.version.desc())
            )
            .scalars()
            .first()
        )

        champ_bal = _note_metric(champ.notes, "bal_acc") if champ is not None else None
        if bal is not None:
            champ_score = champ_bal if champ_bal is not None else (
                champ.oos_accuracy if champ is not None else None
            )
            beaten = champ_score is None or bal > champ_score
        else:
            champ_score = champ.oos_accuracy if champ is not None else None
            beaten = champ_score is None or acc > champ_score

        if drifted or degenerate or not beaten:
            version = (champ.version + 1) if champ is not None else 1
            if drifted:
                reason = f"drift PSI {psi_val:.4f} > 0.25"
            elif degenerate:
                reason = f"degenerate long_rate {long_rate:.4f} outside [0.05, 0.95]"
            else:
                reason = f"below champion {champ_score:.4f}"
            session.add(
                ModelVersion(
                    name=champ.name if champ is not None else name,
                    version=version,
                    train_window_days=train_window_days,
                    oos_accuracy=acc,
                    oos_precision_long=prec,
                    is_champion=False,
                    notes=f"rejected {notes} — {reason}{metrics}",
                    weights_blob=weights_blob,
                )
            )
            session.commit()
            log.info("challenger v%d rejected (%s)", version, reason)
            return False

        version = (champ.version + 1) if champ else 1
        if champ:
            champ.is_champion = False
        session.add(
            ModelVersion(
                name=name,
                version=version,
                train_window_days=train_window_days,
                oos_accuracy=acc,
                oos_precision_long=prec,
                is_champion=True,
                notes=f"promoted {notes}{metrics}",
                weights_blob=weights_blob,
            )
        )
        session.commit()
        log.info(
            "model %s v%d PROMOTED acc=%.4f prec=%.4f bal=%s long_rate=%s",
            name,
            version,
            acc,
            prec,
            f"{bal:.4f}" if bal is not None else "n/a",
            f"{long_rate:.4f}" if long_rate is not None else "n/a",
        )
        return True
    finally:
        session.close()


def serialize(m: LogitModel) -> str:
    return json.dumps(
        {
            "w": m.w.tolist(),
            "mean": m.mean.tolist(),
            "std": m.std.tolist(),
            "calib_edges": m.calib_edges.tolist(),
            "calib_map": m.calib_map.tolist(),
            "features": FEATURES,
        }
    )


def deserialize(blob: str) -> LogitModel:
    """Rebuild a LogitModel from a ModelVersion.weights_blob payload."""
    data = json.loads(blob)
    m = LogitModel()
    m.w = np.asarray(data["w"], dtype=float)
    m.mean = np.asarray(data["mean"], dtype=float)
    m.std = np.asarray(data["std"], dtype=float)
    m.calib_edges = np.asarray(data["calib_edges"], dtype=float)
    m.calib_map = np.asarray(data["calib_map"], dtype=float)
    return m
