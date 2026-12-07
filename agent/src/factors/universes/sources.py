"""Column sources a universe can carry: SEC fundamentals, CN valuation, CN sector.

Each source attaches its columns to a copy of the price panel after the
panel cache, so enrichment never enters the pickled price data. A universe
lists the sources it carries in its :class:`BenchUniverse` entry; a universe
with its own fundamentals adds its own ``fund:`` :class:`ColumnSource` here
rather than a new flag or branch.
"""

from __future__ import annotations

import logging

from src.factors.universes.spec import ColumnSource

logger = logging.getLogger(__name__)


def attach_sec_fundamentals(
    enriched: dict, panel: dict, columns: list[str], start: str, end: str
) -> dict:
    """Attach point-in-time SEC ``fund:*`` columns, lagged one bar, for a US universe.

    Args:
        enriched: Panel copy being extended.
        panel: Observed price panel (source of the index and columns).
        columns: Declared ``fund:*`` columns to attach.
        start: Period start (YYYY-MM-DD).
        end: Period end (YYYY-MM-DD).

    Returns:
        The enriched panel.

    Raises:
        RuntimeError: If fewer than two stocks have data for a field.
    """
    from backtest.loaders.fundamentals_loader import load_fundamental_panel

    close = panel["close"]
    fields = [column.removeprefix("fund:") for column in columns]
    loaded = load_fundamental_panel(symbols=list(close.columns), fields=fields, start=start, end=end, pit=True, index=close.index)
    for column, field in zip(columns, fields):
        frame = loaded.get(field)
        if frame is None or frame.notna().any().sum() < 2:
            raise RuntimeError(f"SEC field {field!r} has data for fewer than two stocks. Check SEC connectivity and filing coverage for this period.")
        # Date-only SEC filings can arrive after close(t). IC uses them
        # on t+1; the engine's separate next-bar execution is unchanged.
        enriched[column] = frame.reindex(index=close.index, columns=close.columns).shift(1)
    enriched["_meta"] = {**enriched.get("_meta", {}), "fundamental_source": "sec", "fundamental_pit": True, "fundamental_pit_lag_bars": 1}
    return enriched


# Same gate as sp500.MIN_SECTOR_COVERAGE, same reasoning: a mostly-unlabelled
# panel would z-score one big bucket, which is the global cross-section wearing
# an industry-neutral label. Below the gate the tag stays off and the
# requires_sector alphas SkipAlpha cleanly.
SEC_FUNDAMENTALS = ColumnSource(prefix="fund:", provider="SEC US filings", attach=attach_sec_fundamentals)
