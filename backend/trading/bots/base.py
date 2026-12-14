"""Strategy contract shared by backtest + paper engines."""

import numpy as np

from trading.backtest.engine import Signal


def frame_scalar(df, column: str, pos: int):
    """Read one positional scalar without materializing a pandas Series.

    `df[column]` pays for Series construction on every bar; the block-manager
    path is an order of magnitude cheaper on the kernel's narrow frames. It
    is a pandas implementation detail, so any surprise falls back to the
    public indexing contract rather than becoming a correctness dependency.
    """
    try:
        loc = df.columns.get_loc(column)
        if type(loc) is not int:
            raise TypeError("non-unique column label")
        return df._mgr.iget_values(loc)[pos]
    except (AttributeError, TypeError, KeyError, IndexError):
        return df[column].iloc[pos]


def frame_column_values(df, column: str) -> np.ndarray:
    """Return one column's positional ndarray without Series construction.

    The caller receives the same dtype and values as `df[column].values`;
    non-ndarray extension storage deliberately falls back to that public
    contract instead of changing window arithmetic underneath a strategy.
    """
    try:
        loc = df.columns.get_loc(column)
        if type(loc) is not int:
            raise TypeError("non-unique column label")
        values = df._mgr.iget_values(loc)
        if not isinstance(values, np.ndarray):
            raise TypeError("extension-array column")
        return values
    except (AttributeError, TypeError, KeyError, IndexError):
        return df[column].values


class FrameRowView:
    """Mapping-shaped view of one positional frame row.

    Strategies written against pandas rows can keep their logic without
    paying for row materialization on every bar. The view exposes only the
    current positional row, so it narrows access rather than weakening the
    harness's no-future contract.
    """

    __slots__ = ("_df", "_pos")

    def __init__(self, df, pos: int):
        self._df = df
        self._pos = pos

    def __getitem__(self, column: str):
        return frame_scalar(self._df, column, self._pos)

    def get(self, column: str, default=None):
        try:
            return self[column]
        except KeyError:
            return default

    def __contains__(self, column: str) -> bool:
        return column in self._df.columns

    @property
    def index(self):
        return self._df.columns


def frame_row(df, pos: int) -> FrameRowView:
    return FrameRowView(df, pos)


class BaseStrategy:
    """Subclasses implement `signal(i, df)` using ONLY rows <= i.

    `signal_columns` may name every feature column the strategy reads; the
    kernel can then truncate a narrow frame without changing row visibility.
    `optional_signal_columns` are kept when an injection provides them.
    Funding-dependent injectors set `inject_after_funding`: validation then
    invokes `inject_frame` again after attaching the settlement tape.
    `mandatory_input_columns` names measured inputs whose complete absence
    makes a run untestable rather than merely unattractive.
    """

    name: str = "base"
    timeframe: str = "1h"
    signal_columns: tuple[str, ...] | None = None
    optional_signal_columns: tuple[str, ...] = ()
    mandatory_input_columns: tuple[str, ...] = ()
    inject_after_funding: bool = False

    def signal(self, i: int, df) -> Signal | None:
        raise NotImplementedError
