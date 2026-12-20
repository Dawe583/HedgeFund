# ScaleDown integration — handoff

Branches: all ten `scaledown-*` branches (`scaledown-integration`, `-p0`,
`-p1`, `-p1-core`, `-p1-research`, `-p1-ui`, `-p2-backend`, `-p2-ui`,
`-p3-backend`, `-p3-ui`) are 0 commits ahead of `main` — every one of them is
merged, and no work is left on a branch.
Date: 2026-12-02, status refreshed 2026-12-20. Owner: Dawe.
Status: merged into `main` and live. The P1 automation's rows are exposed
read-only through `/api/scaledown/digest`, `/api/scaledown/events`,
`/api/scaledown/postmortems` and `/api/scaledown/eval`; the P3 briefs and
scenarios read back through `/api/scaledown/briefs` and
`/api/scaledown/scenarios`.

## What this branch adds

ScaleDown task models are wired into HedgeFund's AI planes. The key is read
from `SCALEDOWN_API_KEY`; without it every path falls back to its previous
behaviour.

| model | where it is used |
|---|---|
| `classify` | `backend/trading/agents/forecaster.py` — opt-in `SCALEDOWN_FORECAST=1`; fallback when the frontier returns an invalid direction |
| `compress` | `backend/trading/researcher_agent.py` — evidence block before the frontier proposal |
| `summarize` | `backend/app/websearch.py` — page summary; `backend/trading/agents/forecaster.py` — lessons |
| `extract` | `backend/app/websearch.py` — structured facts from page excerpts |
| `toolcall` | `backend/app/chain.py` — opt-in `SCALEDOWN_TOOLCALL=1` advisor pre-router |

Client: `backend/scaledown_client.py` (sync + async classify/summarize, retries
on 429/5xx). Env template: `backend/.env.example`.

## Test evidence

- `backend/tests/test_the_web_is_a_tool_of_the_app.py`: 29 passed.
- `backend/tests/test_a_step_that_looks_things_up.py` and
  `tests/test_every_request_names_its_ceiling.py`: 20 passed.
- All five client calls returned HTTP 200 against the real API.
- Engine backtest, 20 samples per engine, realized 4-bar direction:

| engine | heuristic | ScaleDown classify |
|---|---|---|
| HFT 1h | 0.40 | 0.35 |
| SCALP 4h | 0.40 | 0.35 |

Conclusion: do **not** enable `SCALEDOWN_FORECAST=1` for live trading on this
evidence. Direction stays on the frontier/heuristic path. The rest of the
ScaleDown integrations remain useful.

Artifacts: `scaledown-eval/` (`build_samples.py`, `eval.py`,
`backtest_engines.py`, `results_v1.json`, `results_v2.json`,
`engine_backtest.json`, `README.md`). Backtest predictions are in
`/tmp/hedgefund-scaledown-test.db` (`agent_predictions`, 80 rows); production
`data.db` still has zero because the running desk uses `randomctl-v1`, not the
forecaster.

## Running state

The paper desk is running as `python -m trading.desk.runner` (pid 21048 at the
time of writing), Binance live tape, `randomctl-v1` BTCUSDT 1h. It does not
produce forecaster predictions. Stop with `kill 21048`.

## Do not overwrite

Cloud agents must not reset, rebase, squash, or revert these files on this
branch without the owner's explicit request:

- `backend/scaledown_client.py`
- `backend/app/websearch.py`
- `backend/app/chain.py`
- `backend/trading/agents/forecaster.py`
- `backend/trading/researcher_agent.py`
- `backend/.env.example`
- `scaledown-eval/`
- `scaledown-report.md`

`main` stays the merge target. Do not merge this branch or push to `main`
without the owner's approval.

## Next steps

1. Add a forecaster-enabled strategy to the roster so production
   `agent_predictions` fills; then rerun `scaledown-eval/backtest_engines.py`.
2. Chatbot: `sd_summarize` over long chat history and `sd_classify` for intent
   routing, as a separate verified change (streaming/cache sensitive).
3. `optimize` prompts on real production predictions once they exist.
