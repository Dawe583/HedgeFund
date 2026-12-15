"""Exploratory measurement: does certified signed flow predict forward returns?

Hypothesis-generating, not validation. For each market we measure forward
returns conditional on flow-burst direction and price agreement, in bps,
against the unconditional mean. A real edge must exceed the roundtrip cost
barrier (~10 bps) after the fact, on fresh data — this only decides whether
the hypothesis family deserves that test.
"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import numpy as np
import pandas as pd
from trading.models import make_engine, make_session_factory
from trading.storage import load_candles_df, attach_orderflow
from trading.research import build_features

DB = sys.argv[1] if len(sys.argv) > 1 else 'sqlite:////home/ubuntu/hf-historical/research-archive-90d.db'
if not DB.startswith('sqlite'):
    DB = f'sqlite:///{DB}'
HORIZONS = [1, 4, 24]

for sym in ['xyz:GOLD', 'xyz:SILVER', 'xyz:XYZ100']:
    engine = make_engine(DB)
    sf = make_session_factory(engine)
    with sf() as session:
        raw = load_candles_df(session, sym, '1h')
        raw = attach_orderflow(raw, session, sym, '1h')
    engine.dispose()
    df = build_features(raw)
    close = df['close'].astype(float)
    ret1 = close.pct_change()
    fwd = {h: close.shift(-h) / close - 1.0 for h in HORIZONS}
    dz = df['flow_delta_z'].astype(float)
    inten = df['trade_intensity_z'].astype(float)
    body = df['body_pct'].astype(float) if 'body_pct' in df else (df['close'] - df['open']) / df['open']
    print(f'\n== {sym}: {len(df)} bars')
    print(f'unconditional mean forward bps: ' + ', '.join(
        f'{h}h={fwd[h].mean()*1e4:.2f}' for h in HORIZONS))
    for thresh in [1.0, 1.5]:
        for label, mask in [
            ('buy burst (dz>=t)', dz >= thresh),
            ('sell burst (dz<=-t)', dz <= -thresh),
            ('buy burst + high intensity', (dz >= thresh) & (inten >= 1.0)),
            ('sell burst + high intensity', (dz <= -thresh) & (inten >= 1.0)),
            # absorption: strong burst but price nearly flat (|body| tiny)
            ('sell burst absorbed (flat body)', (dz <= -thresh) & (body.abs() < 0.0005)),
            ('buy burst absorbed (flat body)', (dz >= thresh) & (body.abs() < 0.0005)),
        ]:
            mask = mask.fillna(False)
            n = int(mask.sum())
            if n < 20:
                print(f'  t={thresh} {label}: n={n} (too few)')
                continue
            parts = []
            for h in HORIZONS:
                r = fwd[h][mask].dropna() * 1e4
                if len(r) < 20:
                    parts.append(f'{h}h: n/a')
                    continue
                tstat = r.mean() / (r.std() / np.sqrt(len(r))) if r.std() > 0 else 0
                parts.append(f'{h}h {r.mean():+.1f}bps (t={tstat:+.1f})')
            print(f'  t={thresh} {label}: n={n} | ' + ' | '.join(parts))
