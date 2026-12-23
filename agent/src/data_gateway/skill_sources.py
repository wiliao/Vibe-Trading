"""Managed SDK readers for bundled skill examples; US/CA sources only.

Each helper runs inside the gateway's ``managed_reader`` boundary so a research
script cannot open an unbounded vendor client or leak a lazy object past the
source slot. Only surviving US/CA sources are exposed here.
"""

from __future__ import annotations

from .reads import managed_reader
from src.utils.yfinance_quiet import quiet_yfinance_diagnostics


@managed_reader
def yahoo_download(*args, **kwargs):
    """Read Yahoo's DataFrame schema without an independent SDK thread pool."""
    import yfinance

    with quiet_yfinance_diagnostics():
        return yfinance.download(*args, **{**kwargs, "threads": False})


class _YahooReader:
    # These are materialized data fields used in bundled research examples.
    # Do not return lazy SDK objects (e.g. funds_data) that fetch after the slot
    # is released. For additional fields, use a managed_reader that materializes
    # its complete result inside the callback.
    _fields = frozenset(
        {
            "info",
            "fast_info",
            "financials",
            "quarterly_financials",
            "balance_sheet",
            "cashflow",
            "earnings",
            "dividends",
            "splits",
            "actions",
            "institutional_holders",
            "major_holders",
            "insider_transactions",
            "earnings_dates",
            "earnings_history",
        }
    )

    def __init__(self, symbol):
        self._symbol = symbol

    def __getattr__(self, field):
        if field not in self._fields:
            raise AttributeError(f"{field}: use a managed_reader to materialize additional Yahoo data")

        @managed_reader
        def fetch():
            import yfinance

            with quiet_yfinance_diagnostics():
                value = getattr(yfinance.Ticker(self._symbol), field)
            return dict(value) if field == "fast_info" else value

        return fetch()


def yahoo_ticker(symbol):
    """Return a research reader whose lazy property reads also enter the gateway."""
    return _YahooReader(symbol)
