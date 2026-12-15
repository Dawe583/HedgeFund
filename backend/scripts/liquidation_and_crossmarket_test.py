"""Two predeclared microstructure hypotheses on the certified archive.

H1 — liquidation-sweep response: minutes in which liquidation-evidenced prints
dominate the signed flow (liquidation signed volume >= 50% of total signed
volume magnitude AND total intensity z >= 1.0) are followed by REVERSION over
the next 1-15 minutes, because forced flow is price-insensitive and ends when
the position is closed. Tested as forward signed return AGAINST the sweep
direction.

H2 — cross-market minute lead-lag: extreme signed-flow bursts in one market
(|delta_z| >= 2.0, intensity z >= 1.0) predict the SAME-direction forward
return of the other two markets over 1-15 minutes (shared risk-factor
contagion or cross-venue information transmission).

Causal execution identical to bounded_minute_flow_test.py: decision at burst
minute close, entry at the first print strictly after the burst minute, exit
at the first print of the first active minute at or after the clock-time
horizon. 30-minute dedupe. Costs layered honestly: gross, net of 8bps roundtrip
taker fee, spread as a labeled scenario subtraction (never measured).

Exploratory: the archive has already been inspected, so nothing here is
confirmatory — the output decides only whether a properly validated candidate
on future data is worth designing. No promotion, no tuning.
"""
import bisect
import sys
import numpy as np
import pandas as pd
from pathlib import Path

SRC = Path(sys.argv[1]) if len(sys.argv) > 1 else Path('/home/ubuntu/hf-historical')
SYMS = ['xyz:GOLD', 'xyz:SILVER', 'xyz:XYZ100']
HORIZONS_MIN = [1, 5, 15]
TAKER_BPS = 4.0
DZ, IMIN, DEDUPE_MIN = 2.0, 1.0, 30


def load_tape(sym):
    frames = []
    for f in sorted(SRC.glob('filt_2026-*.parquet')):
        df = pd.read_parquet(f)
        sub = df[df['coin'] == sym]
        cols = ['timestamp', 'price', 'size', 'side']
        if 'is_liquidation' in sub.columns:
            cols.append('is_liquidation')
        frames.append(sub[sub['crossed']][cols])
    t = pd.concat(frames).sort_values('timestamp').reset_index(drop=True)
    t['price'] = t['price'].astype(float)
    t['size'] = t['size'].astype(float)
    if 'is_liquidation' not in t.columns:
        t['is_liquidation'] = False
    t['is_liquidation'] = t['is_liquidation'].fillna(False).astype(bool)
    return t


def build_minute_state(t):
    """Per-minute print index + z-scored flow/intensity features."""
    ts_min = t['timestamp'].dt.floor('1min').to_numpy()
    px = t['price'].to_numpy()
    first_of_minute = {}
    for i, m in enumerate(ts_min):
        if m not in first_of_minute:
            first_of_minute[m] = i
    minute_index = sorted(first_of_minute)
    mpos = {m: k for k, m in enumerate(minute_index)}

    t['minute'] = t['timestamp'].dt.floor('1min')
    t['signed_size'] = np.where(t['side'] == 'buy', t['size'], -t['size'])
    t['liq_signed'] = np.where(t['is_liquidation'], t['signed_size'], 0.0)
    g = t.groupby('minute')
    bars = pd.DataFrame({
        'signed_vol': g['signed_size'].sum(),
        'liq_signed': g['liq_signed'].sum(),
        'count': g['size'].count(),
    })
    full_idx = pd.date_range(bars.index.min(), bars.index.max(), freq='1min', tz='UTC')
    bars = bars.reindex(full_idx).fillna(0.0)

    roll = 1440
    def zscore(s):
        mu = s.shift(1).rolling(roll, min_periods=240).mean()
        sd = s.shift(1).rolling(roll, min_periods=240).std().replace(0, np.nan)
        return (s - mu) / sd
    return {
        'bars': bars, 'minute_index': minute_index, 'mpos': mpos,
        'first_of_minute': first_of_minute, 'px': px,
        'dz': zscore(bars['signed_vol']), 'inten': zscore(bars['count']),
    }


def forward_returns(st, burst_minutes, direction):
    """Causal forward signed returns (in `direction`) from each burst minute."""
    minute_index, mpos = st['minute_index'], st['mpos']
    first_of_minute, px = st['first_of_minute'], st['px']
    results = {h: [] for h in HORIZONS_MIN}
    used = 0
    for burst_minute in burst_minutes:
        pos = mpos.get(burst_minute)
        if pos is None or pos + 1 >= len(minute_index):
            continue
        entry_minute_pos = pos + 1
        entry_minute = minute_index[entry_minute_pos]
        entry_px = px[first_of_minute[entry_minute]]
        used += 1
        for h in HORIZONS_MIN:
            target_time = entry_minute + pd.Timedelta(minutes=h)
            target_pos = bisect.bisect_left(minute_index, target_time)
            if target_pos >= len(minute_index):
                continue
            exit_px = px[first_of_minute[minute_index[target_pos]]]
            gross = (exit_px / entry_px - 1.0) * 1e4 * direction
            results[h].append(gross)
    return results, used


def fmt(results, n):
    line = f' n={n}'
    for h in HORIZONS_MIN:
        r = pd.Series(results[h]).dropna()
        if len(r) < 20:
            line += f' | {h}m n={len(r)}(few)'
            continue
        tstat = r.mean() / (r.std() / np.sqrt(len(r))) if r.std() > 0 else 0
        line += f' | {h}m gross {r.mean():+.2f}bps t={tstat:+.2f} net-fees {r.mean() - 2 * TAKER_BPS:+.2f}'
    return line


def dedupe(sel_idx, keys):
    keep, last = [], None
    for i in sel_idx:
        k = keys[i]
        if last is None or (k - last) >= pd.Timedelta(minutes=DEDUPE_MIN):
            keep.append(k)
            last = k
    return keep


def main():
    print('loading tapes...')
    states = {sym: build_minute_state(load_tape(sym)) for sym in SYMS}

    print('\n=== H1: liquidation-sweep response (expectation: reversion) ===')
    for sym in SYMS:
        st = states[sym]
        bars, dz, inten = st['bars'], st['dz'], st['inten']
        signed, liq = bars['signed_vol'].to_numpy(), bars['liq_signed'].to_numpy()
        iv = inten.to_numpy()
        keys = bars.index
        total = 0
        for direction, dlabel in [(1, 'buy-sweep'), (-1, 'sell-sweep')]:
            # liquidation prints dominate the signed flow of the minute
            dom = (liq * direction > 0) & (np.abs(liq) >= 0.5 * np.abs(signed)) & (signed * direction > 0)
            cond = dom & (iv >= IMIN)
            sel = np.where(np.nan_to_num(cond, nan=False))[0]
            bursts = dedupe(sel, keys)
            # reversion test: forward return AGAINST the sweep direction
            res, used = forward_returns(st, bursts, -direction)
            print(f'{sym} {dlabel}:{fmt(res, used)}')
            total += used
        if total == 0:
            print(f'{sym}: no liquidation-dominated burst minutes in sample')

    print('\n=== H2: cross-market minute lead-lag (expectation: continuation) ===')
    for src_sym in SYMS:
        src = states[src_sym]
        dzv, iv = src['dz'].to_numpy(), src['inten'].to_numpy()
        keys = src['bars'].index
        for direction, dlabel in [(1, 'buy'), (-1, 'sell')]:
            cond = (dzv * direction >= DZ) & (iv >= IMIN)
            sel = np.where(np.nan_to_num(cond, nan=False))[0]
            bursts = dedupe(sel, keys)
            for tgt_sym in SYMS:
                if tgt_sym == src_sym:
                    continue
                tgt = states[tgt_sym]
                # burst minutes are source-clock minutes; the target must have
                # an active minute at the same clock time for causal alignment
                aligned = [b for b in bursts if b in tgt['mpos']]
                res, used = forward_returns(tgt, aligned, direction)
                print(f'{src_sym}->{tgt_sym} {dlabel}:{fmt(res, used)}')

    print('\ncost framing: gross minus 8bps roundtrip taker fee shown as net-fees;')
    print('each 1bps of half-spread per side subtracts a further 2bps roundtrip.')


if __name__ == '__main__':
    main()
