"""Strategy contract shared by backtest + paper engines."""

from trading.backtest.engine import Signal


class BaseStrategy:
    """Subclasses implement `signal(i, df)` using ONLY rows <= i.

    `signal_columns` may name every feature column the strategy reads; the
    kernel can then truncate a narrow frame without changing row visibility.
    `optional_signal_columns` are kept when an injection provides them.
    Funding-dependent injectors set `inject_after_funding`: validation then
    invokes `inject_frame` again after attaching the settlement tape.
    """

    name: str = "base"
    timeframe: str = "1h"
    signal_columns: tuple[str, ...] | None = None
    optional_signal_columns: tuple[str, ...] = ()
    inject_after_funding: bool = False

    def signal(self, i: int, df) -> Signal | None:
        raise NotImplementedError
