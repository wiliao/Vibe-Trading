"""Eastmoney loader: free, no-auth OHLCV for US equities.

Eastmoney's ``push2his`` quote endpoints are free and require no token, but the
service rate-limits aggressively by source IP. All HTTP goes through the shared
:mod:`backtest.loaders.eastmoney_client`, which routes every call through the
per-host throttle in :mod:`backtest.loaders._http`. This loader only maps our
symbol/interval/DataFrame conventions onto that client; it owns no HTTP itself.

Symbol routing is delegated to :func:`eastmoney_client.resolve_secid`, which in
this build resolves only the US form:

* US — ``AAPL.US`` (market prefix discovered via Eastmoney search, cached)
"""

from __future__ import annotations

import logging
from typing import Dict, List, Optional

import pandas as pd

from backtest.loaders import eastmoney_client
from backtest.loaders.base import cached_loader_fetch, validate_date_range, wants_raw
from backtest.loaders.registry import register

logger = logging.getLogger(__name__)

# OHLCV columns the engine consumes, in canonical order.
_OHLCV_COLUMNS = ["open", "high", "low", "close", "volume"]


def _to_compact_date(value: str) -> str:
    """Convert a ``YYYY-MM-DD`` date into Eastmoney's ``YYYYMMDD`` form.

    Args:
        value: Date string in any pandas-parseable form.

    Returns:
        The date rendered as ``YYYYMMDD``.

    Raises:
        ValueError: ``value`` is not a parseable date.
    """
    try:
        return pd.Timestamp(value).strftime("%Y%m%d")
    except Exception as exc:  # noqa: BLE001 - surfaced as a clear ValueError
        raise ValueError(f"Invalid date for eastmoney: {value!r}") from exc


@register
class DataLoader:
    """Eastmoney OHLCV loader (free, throttled HTTP, no auth)."""

    name = "eastmoney"
    markets = {"us_equity"}
    # Volume unit for the surviving US path is undeclared until empirically
    # verified (the A-share board-lot and HK share declarations left with
    # those markets).
    volume_units = {}
    requires_auth = False

    def is_available(self) -> bool:
        """Always available — uses unauthenticated throttled HTTP."""
        return True

    def fetch(
        self,
        codes: List[str],
        start_date: str,
        end_date: str,
        *,
        interval: str = "1D",
        fields: Optional[List[str]] = None,
        adjustment: Optional[str] = None,
    ) -> Dict[str, pd.DataFrame]:
        """Fetch OHLCV for each symbol; a single failure never aborts the batch.

        Args:
            codes: Symbols such as ``"AAPL.US"`` or ``"SHOP.US"``.
            start_date: Inclusive start date (``YYYY-MM-DD``).
            end_date: Inclusive end date (``YYYY-MM-DD``).
            interval: Bar interval label (e.g. ``"1D"``, ``"1H"``, ``"5m"``).
            fields: Accepted for protocol parity; the OHLCV columns are fixed.
            adjustment: ``None`` keeps fqt=1 and its #1541 conversion. An
                explicit caliber request is refused: unadjusted bars left with
                the removed markets, so this loader serves one caliber only.

        Returns:
            Mapping ``{symbol: DataFrame}`` for every symbol that yielded bars.
            Each DataFrame has a ``trade_date`` ``DatetimeIndex`` and float
            columns ``open/high/low/close/volume``. Symbols that resolve to no
            data are omitted.

        Raises:
            ValueError: ``start_date``/``end_date`` are malformed or inverted,
                or ``adjustment`` is unsupported.
        """
        validate_date_range(start_date, end_date)
        # Read the token so an unknown caliber still raises, then refuse any
        # raw request below: no surviving US/CA market is declared in
        # ``raw_markets``, so this loader answers with one caliber only.
        raw = wants_raw(adjustment)

        self.fetch_errors = {}
        result: Dict[str, pd.DataFrame] = {}
        for code in codes:
            from .acquisition import source_deadline
            import time

            until = source_deadline.get()
            if until is not None and time.monotonic() >= until:
                self.fetch_errors[code] = "request_deadline"
                continue
            if raw:
                self.fetch_errors[code] = "adjustment_unsupported"
                continue
            try:
                df = cached_loader_fetch(
                    source=self.name,
                    symbol=code,
                    timeframe=interval,
                    start_date=start_date,
                    end_date=end_date,
                    fields=None,
                    # Older US frames may contain bars for a fuzzy ticker match.
                    source_revision="us-exact-secid-v1" if code.rpartition(".")[2].strip().upper() == "US" else None,
                    fetch=lambda code=code: self._fetch_one(
                        code, start_date, end_date, interval
                    ),
                )
                if df is not None and not df.empty:
                    result[code] = df
            except Exception as exc:  # noqa: BLE001 - one bad symbol must not abort
                from .base import acquisition_error_kind

                self.fetch_errors[code] = acquisition_error_kind(exc)
                logger.warning("eastmoney failed for %s: %s", code, exc)
        return result

    def _fetch_one(
        self, code: str, start_date: str, end_date: str, interval: str,
    ) -> Optional[pd.DataFrame]:
        """Resolve one symbol and build its OHLCV frame, or ``None`` on a miss.

        Args:
            code: A single Vibe-Trading symbol.
            start_date: Inclusive start date (``YYYY-MM-DD``).
            end_date: Inclusive end date (``YYYY-MM-DD``).
            interval: Bar interval label.
            fqt: Eastmoney adjustment mode (1 forward-adjusted, 0 raw).

        Returns:
            An OHLCV DataFrame, or ``None`` when the symbol/interval is
            unsupported or Eastmoney returns no bars.
        """
        klt = eastmoney_client.KLT_BY_INTERVAL.get(interval)
        if klt is None:
            logger.warning("eastmoney unsupported interval %r for %s", interval, code)
            return None

        secid = eastmoney_client.resolve_secid(code)
        if not secid:
            return None

        rows = eastmoney_client.fetch_kline(
            secid,
            klt=klt,
            fqt=1,
            beg=_to_compact_date(start_date),
            end=_to_compact_date(end_date),
        )
        return self._frame_from_rows(rows)

    @staticmethod
    def _frame_from_rows(rows: List[dict]) -> Optional[pd.DataFrame]:
        """Assemble the canonical OHLCV DataFrame from client kline rows.

        Args:
            rows: Ascending ``{trade_date, open, high, low, close, volume, ...}``
                dicts from :func:`eastmoney_client.fetch_kline`.

        Returns:
            A DataFrame indexed by ``trade_date`` with float OHLCV columns, or
            ``None`` when ``rows`` is empty or fully unparseable.
        """
        if not rows:
            return None

        df = pd.DataFrame(rows)
        if df.empty or "trade_date" not in df.columns:
            return None

        df["trade_date"] = pd.to_datetime(df["trade_date"])
        df = df.set_index("trade_date").sort_index()
        df.index.name = "trade_date"

        for column in _OHLCV_COLUMNS:
            if column not in df.columns:
                return None
            df[column] = pd.to_numeric(df[column], errors="coerce").astype(float)

        df = df[_OHLCV_COLUMNS].dropna(subset=["open", "high", "low", "close"])
        if df.empty:
            return None
        return df
