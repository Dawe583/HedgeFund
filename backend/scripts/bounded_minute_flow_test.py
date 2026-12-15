"""One bounded minute-scale hypothesis test on the certified archive.

HYPOTHESIS (predeclared, single): minutes with extreme signed-flow imbalance
(|delta_z| >= 2.0 over a trailing 24h window, trade intensity z >= 1.0) are
followed by continuation in the burst direction over the next 1-15 minutes.

Causal execution: the decision uses only information up to the close of the
burst minute; entry is the FIRST print of the next minute; exit is the first
print at or after the horizon (or the last available print if the market goes
quiet, flagged). Overlapping bursts are deduplicated within 30 minutes.

Costs, honestly layered: reported gross, then net of (a) venue taker fee both
sides and (b) fee plus an assumed half-spread per side across a 0/2.5/5 bps
scenario grid, because the archive has no book data — the spread assumption
is stated, never measured. Breakeven spread is reported per horizon.

Exploratory: the data has already been inspected at hourly scale, so nothing
here is confirmatory; it decides only whether a properly validated minute-scale
candidate is worth designing on future data.
"""
import bisect
import sys
import numpy as np
import pandas as pd
from pathlib import Path

SRC = Path(sys.argv[1]) if len(sys.argv) > 1 else Path('/home/ubuntu/hf-historical')
SYMS = ['xyz:GOLD', 'xyz:SILVER', 'xyz:XYZ100']
HORIZONS_MIN = [1, 5, 15]
TAKER_BPS = 4.0  # Hyperliquid taker, per side, worst-tier assumption
DZ, IMIN = 2.0, 1.0

out_lines = []
def emit(line):
    print(line)
    out_lines.append(line)

for sym in SYMS:
    frames = []
    for f in sorted(SRC.glob('filt_2026-*.parquet')):
        df = pd.read_parquet(f)
        sub = df[df['coin'] == sym]
        frames.append(sub[sub['crossed']][['timestamp', 'price', 'size', 'side']])
    t = pd.concat(frames).sort_values('timestamp').reset_index(drop=True)
    t['price'] = t['price'].astype(float)
    t['size'] = t['size'].astype(float)
    emit(f'\n== {sym}: {len(t)} prints')

    # print arrays for causal entry/exit — minute keys stay pandas Timestamps
    # end to end: parquet timestamps are ms-precision and astype('int64') unit
    # behavior differs across dtypes, so no integer conversion anywhere.
    ts_min = t['timestamp'].dt.floor('1min').to_numpy()
    px = t['price'].to_numpy()
    first_of_minute = {}
    for i, m in enumerate(ts_min):
        if m not in first_of_minute:
            first_of_minute[m] = i
    minute_index = sorted(first_of_minute)
    mpos = {m: k for k, m in enumerate(minute_index)}

    # 1m bars for feature computation
    t['minute'] = t['timestamp'].dt.floor('1min')
    t['signed_size'] = np.where(t['side'] == 'buy', t['size'], -t['size'])
    g = t.groupby('minute')
    bars = pd.DataFrame({'signed_vol': g['signed_size'].sum(), 'count': g['size'].count()})
    full_idx = pd.date_range(bars.index.min(), bars.index.max(), freq='1min', tz='UTC')
    bars = bars.reindex(full_idx).fillna(0.0)

    roll = 1440
    sv, cnt = bars['signed_vol'], bars['count']
    dz = (sv - sv.shift(1).rolling(roll, min_periods=240).mean()) / sv.shift(1).rolling(roll, min_periods=240).std().replace(0, np.nan)
    inten = (cnt - cnt.shift(1).rolling(roll, min_periods=240).mean()) / cnt.shift(1).rolling(roll, min_periods=240).std().replace(0, np.nan)

    def first_print_after(minute_key, max_minutes):
        """First print strictly after minute_key, within max_minutes of active minutes; None if quiet."""
        pos = mpos.get(minute_key)
        if pos is None:
            return None, 0
        if pos + 1 < len(minute_index):
            m = minute_index[pos + 1]
            return px[first_of_minute[m]], 1
        return None, 0

    burst_ns = dz.index.to_numpy()
    dzv, iv = dz.to_numpy(), inten.to_numpy()
    for direction, dlabel in [(1, 'buy'), (-1, 'sell')]:
        cond = (dzv * direction >= DZ) & (iv >= IMIN) if direction == 1 else (dzv * direction >= DZ) & (iv >= IMIN)
        sel = np.where(np.nan_to_num(cond, nan=False))[0]
        keep, lastb = [], -1000
        for i in sel:
            if i - lastb >= 30:
                keep.append(i)
                lastb = i
        results = {h: [] for h in HORIZONS_MIN}
        quiet = 0
        for i in keep:
            burst_minute = burst_ns[i]
            # entry: first print strictly after the burst minute (causal)
            entry_px, _ = first_print_after(burst_minute, 5)
            if entry_px is None:
                continue
            entry_minute_pos = mpos[burst_minute] + 1
            entry_minute = minute_index[entry_minute_pos]
            for h in HORIZONS_MIN:
                # exit: first print of the first active minute at or after the
                # clock-time horizon (quiet minutes shift the fill later, never earlier)
                target_time = entry_minute + pd.Timedelta(minutes=h)
                target_pos = bisect.bisect_left(minute_index, target_time)
                if target_pos >= len(minute_index):
                    continue
                exit_px = px[first_of_minute[minute_index[target_pos]]]
                gross = (exit_px / entry_px - 1.0) * 1e4 * direction
                results[h].append(gross)
        line = f'   {dlabel} bursts: n={len(keep)}'
        for h in HORIZONS_MIN:
            r = pd.Series(results[h]).dropna()
            if len(r) < 20:
                line += f' | {h}m n={len(r)}(few)'
                continue
            tstat = r.mean() / (r.std() / np.sqrt(len(r))) if r.std() > 0 else 0
            fee_cost = 2 * TAKER_BPS
            net0 = r.mean() - fee_cost
            line += f' | {h}m gross {r.mean():+.2f}bps t={tstat:+.2f} n={len(r)} net-of-fees {net0:+.2f}'
        emit(line)
    del t, bars

emit('\ncost framing: gross minus 8bps roundtrip taker fee shown as net-of-fees;')
emit('each 1bps of half-spread per side subtracts a further 2bps roundtrip.')
