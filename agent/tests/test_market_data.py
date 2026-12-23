"""Tests for the shared market-data helper layer.

``src.market_data`` is the source-resolution + normalization layer shared by
the MCP server and the agent ``get_market_data`` tool. It shipped (with the
#270 global data layer) without dedicated tests. These cover the
network-free logic: source detection, row capping, JSON-safety, and the
``fetch_market_data`` orchestration via an injected stub loader.
"""

from __future__ import annotations

import json
import os

import numpy as np
import pandas as pd
import pytest

from src.market_data import (
    DEFAULT_MAX_ROWS,
    _json_safe,
    _settling_note,
    cap_rows,
    detect_source,
    fetch_market_data,
    fetch_market_data_json,
)


# --------------------------------------------------------------------------
# detect_source
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "code,expected",
    [
        ("AAPL.US", "yahoo"),
        ("AAPL", "yahoo"),  # bare US ticker
        ("TD.TO", "yahoo"),  # Canada TSX
        ("BBD-B.TO", "yahoo"),  # hyphenated TSX class symbol
        ("PNG.V", "yahoo"),  # Canada TSX Venture
        ("local:AAPL.US", "local"),
        ("^SPX", "yahoo"),  # index (S&P 500)
        ("^GSPC", "yahoo"),  # index (S&P 500 composite)
        ("^VIX", "yahoo")
    ],
)
def test_detect_source(code: str, expected: str) -> None:
    assert detect_source(code) == expected


def test_yahoo_loader_accepts_us_and_canada_suffixes() -> None:
    """The yahoo direct loader accepts the surviving US/Canada suffix forms."""
    from backtest.loaders.yahoo_loader import _is_supported

    assert _is_supported("AAPL.US") is True
    assert _is_supported("TD.TO") is True
    assert _is_supported("PNG.V") is True
    assert _is_supported("600519.SH") is False  # A-share no longer supported


def test_yahoo_loader_accepts_index_symbols() -> None:
    """^SPX-style index symbols must be served verbatim like =F/=X."""
    from backtest.loaders.yahoo_loader import _is_supported

    assert _is_supported("^SPX") is True
    assert _is_supported("^GSPC") is True
    assert _is_supported("^VIX") is True
    assert _is_supported("^FTSE") is True


def test_index_market_detection() -> None:
    """^ symbols classify as index everywhere, not the a_share default."""
    from backtest.engines._market_hooks import _detect_market, code_currency

    assert _detect_market("^SPX") == "index"
    assert _detect_market("^N225") == "index"
    assert code_currency("^SPX") == "USD"  # index levels are USD-comparable


@pytest.mark.parametrize(
    "code", ["GBPUSD=X", "EURUSD=X", "JPY=X", "GC=F", "CL=F", "EUR/USD", "BTC-USDT"]
)
def test_removed_market_symbols_fail_loud(code: str) -> None:
    """Forex / futures / crypto symbols are rejected, not silently misrouted."""
    from backtest.engines._market_hooks import _detect_market

    with pytest.raises(ValueError):
        _detect_market(code)


def test_index_backtest_routes_to_global_equity_not_china_or_crypto() -> None:
    """^SPX must route to the US equity engine through the runner."""
    from backtest.engines.global_equity import GlobalEquityEngine
    from backtest.runner import _create_market_engine, _detect_source

    assert _detect_source("^SPX") == "yahoo"
    engine = _create_market_engine("yahoo", {}, ["^SPX"])
    assert isinstance(engine, GlobalEquityEngine)


def test_composite_builds_index_rule_engine() -> None:
    """A mixed book containing an index gets an index sub-engine, not a drop."""
    from backtest.engines.global_equity import GlobalEquityEngine
    from backtest.engines.composite import _build_rule_engines

    engines = _build_rule_engines({}, ["^SPX"])
    assert "index" in engines
    assert isinstance(engines["index"], GlobalEquityEngine)


def test_fetch_market_data_auto_routes_yahoo_index_symbols() -> None:
    """auto mode groups index symbols under yahoo, not a removed chain."""
    seen_sources: list[str] = []

    class _StubLoader:
        def fetch(self, codes, start, end, *, interval="1D"):  # noqa: ANN001
            index = pd.DatetimeIndex(pd.to_datetime(["2024-01-02"]))
            return {
                code: pd.DataFrame(
                    {"open": [1.0], "high": [1.0], "low": [1.0], "close": [1.0], "volume": [0.0]},
                    index=index,
                )
                for code in codes
            }

    def _resolver(source: str):
        seen_sources.append(source)
        return _StubLoader

    out = fetch_market_data(
        codes=["^SPX", "^VIX", "TD.TO", "PNG.V"],
        start_date="2024-01-01",
        end_date="2024-01-03",
        source="auto",
        loader_resolver=_resolver,
    )

    assert "_unresolved" not in out
    assert all(code in out for code in ("^SPX", "^VIX", "TD.TO", "PNG.V"))
    assert seen_sources and seen_sources[0] == "yahoo"


# --------------------------------------------------------------------------
# cap_rows
# --------------------------------------------------------------------------


def test_cap_rows_passthrough_when_under_limit() -> None:
    rows = [{"a": i} for i in range(3)]
    assert cap_rows(rows, 250) is rows


def test_cap_rows_zero_means_no_cap() -> None:
    rows = [{"a": i} for i in range(1000)]
    assert cap_rows(rows, 0) is rows


def test_cap_rows_negative_falls_back_to_default() -> None:
    rows = [{"a": i} for i in range(DEFAULT_MAX_ROWS + 10)]
    out = cap_rows(rows, -5)
    # Negative max_rows is treated as DEFAULT_MAX_ROWS -> truncated payload.
    assert isinstance(out, dict)
    assert out["truncated"] is True


def test_cap_rows_samples_with_stride_and_pins_last() -> None:
    rows = [{"a": i} for i in range(10)]
    out = cap_rows(rows, 4)
    assert isinstance(out, dict)
    assert out["rows"] == 10
    assert out["truncated"] is True
    # Even stride of ceil(10/4)=3 plus the pinned final bar.
    assert out["data"][0] == {"a": 0}
    assert out["data"][-1] == {"a": 9}  # last bar always pinned
    assert out["returned"] == len(out["data"])


# --------------------------------------------------------------------------
# _json_safe
# --------------------------------------------------------------------------


def test_json_safe_non_finite_becomes_none() -> None:
    assert _json_safe(float("nan")) is None
    assert _json_safe(float("inf")) is None
    assert _json_safe(float("-inf")) is None


def test_json_safe_timestamp_isoformat() -> None:
    assert _json_safe(pd.Timestamp("2026-01-01")) == "2026-01-01T00:00:00"


def test_json_safe_numpy_scalar_unwrapped() -> None:
    out = _json_safe(np.int64(5))
    assert out == 5
    assert not isinstance(out, np.integer)


def test_json_safe_plain_value_passthrough() -> None:
    assert _json_safe("hello") == "hello"
    assert _json_safe(3.5) == 3.5


# --------------------------------------------------------------------------
# fetch_market_data (stub loader — no network)
# --------------------------------------------------------------------------


class _StubLoader:
    """Returns a fixed 2-row OHLCV frame for every requested code."""

    def __init__(self) -> None:
        pass

    def fetch(self, codes, start_date, end_date, interval="1D"):
        idx = pd.to_datetime(["2026-01-01", "2026-01-02"])
        idx.name = "trade_date"
        return {
            code: pd.DataFrame({"close": [1.0, 2.0], "volume": [100, 200]}, index=idx)
            for code in codes
        }


class _BadLoader:
    def __init__(self) -> None:
        pass

    def fetch(self, *args, **kwargs):
        raise RuntimeError("loader exploded")


class _PartialLoader:
    """Returns data for only the first requested code."""

    def __init__(self) -> None:
        pass

    def fetch(self, codes, start_date, end_date, interval="1D"):
        idx = pd.to_datetime(["2026-01-01"])
        idx.name = "trade_date"
        return {codes[0]: pd.DataFrame({"close": [1.0]}, index=idx)}


class _LocalAliasLoader:
    """Mirrors the local loader, which returns keys without ``local:``."""

    def fetch(self, codes, start_date, end_date, interval="1D"):
        idx = pd.to_datetime(["2026-01-01"])
        idx.name = "trade_date"
        clean = codes[0].split(":", 1)[-1]
        return {clean: pd.DataFrame({"close": [1.0]}, index=idx)}


class _TorontoOnlyLoader:
    """Serves only ``.TO`` symbols — mimics Yahoo after a listing moved
    TSX Venture -> TSX main (HIVE.V 404s, HIVE.TO resolves)."""

    def fetch(self, codes, start_date, end_date, interval="1D"):
        self.fetch_errors = {
            code: "symbol_not_found"
            for code in codes
            if not code.upper().endswith(".TO")
        }
        idx = pd.to_datetime(["2026-01-01", "2026-01-02"])
        idx.name = "trade_date"
        out = {}
        for code in codes:
            if code.upper().endswith(".TO"):
                out[code] = pd.DataFrame(
                    {"close": [4.24, 4.30], "volume": [100, 200]}, index=idx
                )
        return out


class _VentureOnlyLoader:
    """Serves only ``.V`` symbols — the reverse (TSX -> TSX Venture move)."""

    def fetch(self, codes, start_date, end_date, interval="1D"):
        self.fetch_errors = {
            code: "symbol_not_found"
            for code in codes
            if not code.upper().endswith(".V")
        }
        idx = pd.to_datetime(["2026-01-01", "2026-01-02"])
        idx.name = "trade_date"
        out = {}
        for code in codes:
            if code.upper().endswith(".V"):
                out[code] = pd.DataFrame(
                    {"close": [0.55, 0.60], "volume": [300, 400]}, index=idx
                )
        return out


def test_fetch_explicit_source_normalizes_rows() -> None:
    out = fetch_market_data(
        codes=["AAPL.US"],
        start_date="2026-01-01",
        end_date="2026-01-02",
        source="yahoo",
        loader_resolver=lambda src: _StubLoader,
    )
    assert "AAPL.US" in out
    rows = out["AAPL.US"]
    assert rows[0]["trade_date"] == "2026-01-01T00:00:00"  # index reset + isoformat
    assert rows[0]["close"] == 1.0


def test_explicit_source_for_incompatible_market_is_skipped_before_fetch() -> None:
    """A US-only source must not be called for a Canadian ticker."""

    class _USOnlyLoader:
        name = "stooq"
        markets = {"us_equity"}

        def fetch(self, *args, **kwargs):
            raise AssertionError("an incompatible source must not be fetched")

    out = fetch_market_data(
        codes=["XNDU.TO"],
        start_date="2026-12-01",
        end_date="2026-12-23",
        source="stooq",
        loader_resolver=lambda _src: _USOnlyLoader,
    )

    assert out["_unresolved"] == ["XNDU.TO"]
    attempts = out["_diagnostics"]["XNDU.TO"]["attempts"]
    assert {"source": "stooq", "reason": "market_unsupported"} in attempts
    assert "market_unsupported" in out["_diagnostics"]["XNDU.TO"]["recovery"]


def test_fetch_auto_groups_by_detected_source() -> None:
    seen: dict[str, list[str]] = {}

    def resolver(src: str):
        seen[src] = []
        return _StubLoader

    out = fetch_market_data(
        codes=["AAPL.US", "local:AAPL"],
        start_date="2026-01-01",
        end_date="2026-01-02",
        source="auto",
        loader_resolver=resolver,
    )
    # AAPL.US -> yahoo, local:AAPL -> local: two distinct loader groups.
    assert set(seen) == {"yahoo", "local"}
    assert "_unresolved" not in out


def test_fetch_auto_us_still_walks_us_chain() -> None:
    """US routing is unchanged by the market-aware chain selection."""
    from backtest.loaders.base import NoAvailableSourceError

    attempts: list[str] = []

    def resolver(src: str):
        attempts.append(src)
        if src == "sina":
            return _StubLoader
        raise NoAvailableSourceError(f"{src} unavailable in test")

    out = fetch_market_data(
        codes=["AAPL.US"],
        start_date="2026-01-01",
        end_date="2026-01-02",
        source="auto",
        loader_resolver=resolver,
    )
    assert attempts[:2] == ["yahoo", "sina"]
    assert "_unresolved" not in out
    assert "AAPL.US" in out


def test_fetch_loader_error_falls_through_to_unresolved() -> None:
    out = fetch_market_data(
        codes=["X.US"],
        start_date="2026-01-01",
        end_date="2026-01-02",
        source="yahoo",
        loader_resolver=lambda src: _BadLoader,
    )
    assert out["_unresolved"] == ["X.US"]


def test_fetch_missing_symbol_listed_as_unresolved() -> None:
    class _OnlyALoader:
        """Serves A.US on every source; B.US fails everywhere down the chain."""

        def fetch(self, codes, start_date, end_date, interval="1D"):
            idx = pd.to_datetime(["2026-01-01"])
            idx.name = "trade_date"
            return {
                code: pd.DataFrame({"close": [1.0]}, index=idx)
                for code in codes
                if code == "A.US"
            }

    out = fetch_market_data(
        codes=["A.US", "B.US"],
        start_date="2026-01-01",
        end_date="2026-01-02",
        source="yahoo",
        loader_resolver=lambda src: _OnlyALoader,
    )
    assert "A.US" in out
    assert out["_unresolved"] == ["B.US"]


def test_fetch_local_result_alias_is_not_unresolved() -> None:
    out = fetch_market_data(
        codes=["local:AAPL.US"],
        start_date="2026-01-01",
        end_date="2026-01-02",
        source="auto",
        loader_resolver=lambda src: _LocalAliasLoader,
    )

    assert "AAPL.US" in out
    assert "_unresolved" not in out


# --------------------------------------------------------------------------
# Canadian venue-alias fallback (.V <-> .TO) — moved listings resolve via the
# sibling venue's symbol instead of landing in _unresolved.
# --------------------------------------------------------------------------


def test_fetch_canadian_v_falls_back_to_to_sibling() -> None:
    """HIVE.V 404s (listing moved to TSX) -> HIVE.TO served under HIVE.V."""
    out = fetch_market_data(
        codes=["HIVE.V"],
        start_date="2026-01-01",
        end_date="2026-01-02",
        source="auto",
        loader_resolver=lambda src: _TorontoOnlyLoader,
        include_provenance=True,
    )
    assert "_unresolved" not in out
    assert "HIVE.V" in out
    assert out["HIVE.V"][0]["close"] == 4.24
    prov = out["_provenance"]["HIVE.V"]
    assert prov["venue_fallback"] is True
    assert prov["resolved_symbol"] == "HIVE.TO"


def test_fetch_canadian_to_falls_back_to_v_sibling() -> None:
    """Reverse direction: a .TO symbol whose only live venue is .V."""
    out = fetch_market_data(
        codes=["HIVE.TO"],
        start_date="2026-01-01",
        end_date="2026-01-02",
        source="auto",
        loader_resolver=lambda src: _VentureOnlyLoader,
        include_provenance=True,
    )
    assert "_unresolved" not in out
    assert "HIVE.TO" in out
    assert out["HIVE.TO"][0]["close"] == 0.55
    prov = out["_provenance"]["HIVE.TO"]
    assert prov["venue_fallback"] is True
    assert prov["resolved_symbol"] == "HIVE.V"


def test_fetch_canadian_aliases_sibling_already_resolved() -> None:
    """When both venues are requested and only the sibling resolves, the
    missing one is aliased to the resolved sibling's bars with no extra fetch."""
    calls: list[list[str]] = []

    class _RecordingTorontoLoader:
        def fetch(self, codes, start_date, end_date, interval="1D"):
            calls.append(list(codes))
            idx = pd.to_datetime(["2026-01-01", "2026-01-02"])
            idx.name = "trade_date"
            return {
                code: pd.DataFrame(
                    {"close": [4.24, 4.30], "volume": [100, 200]}, index=idx
                )
                for code in codes
                if code.upper().endswith(".TO")
            }

    out = fetch_market_data(
        codes=["HIVE.V", "HIVE.TO"],
        start_date="2026-01-01",
        end_date="2026-01-02",
        source="auto",
        loader_resolver=lambda src: _RecordingTorontoLoader,
        include_provenance=True,
    )
    assert "_unresolved" not in out
    assert "HIVE.V" in out and "HIVE.TO" in out
    assert out["HIVE.V"] == out["HIVE.TO"]  # aliased — identical bars
    # The .V symbol must be aliased from the already-resolved .TO sibling:
    # the group fetch covered both codes, and any later chain attempts for the
    # missing .V sibling returned nothing, so the alias is the only resolution.
    assert set(calls[0]) == {"HIVE.V", "HIVE.TO"}
    assert all(call == ["HIVE.V"] for call in calls[1:])
    assert out["_provenance"]["HIVE.V"]["resolved_symbol"] == "HIVE.TO"
    assert out["_provenance"]["HIVE.V"]["venue_fallback"] is True


def test_fetch_non_canadian_symbol_unaffected_by_venue_fallback() -> None:
    """A non-Canadian symbol that fails must stay _unresolved — the sibling
    fallback only ever fires for .TO/.V symbols."""
    out = fetch_market_data(
        codes=["AAPL.US"],
        start_date="2026-01-01",
        end_date="2026-01-02",
        source="auto",
        loader_resolver=lambda src: _TorontoOnlyLoader,
    )
    assert out["_unresolved"] == ["AAPL.US"]


def test_fetch_canadian_date_gap_does_not_probe_sibling_venue() -> None:
    """A provider hole for a valid .TO symbol must not become a TSX-V lookup."""
    calls: list[str] = []

    class _GapLoader:
        name = "yahoo"

        def fetch(self, codes, start_date, end_date, interval="1D"):
            calls.extend(codes)
            # The symbol is valid; the requested window simply has no rows.
            # With no fetch_errors, the chain records ordinary no_data.
            return {}

    out = fetch_market_data(
        codes=["CAE.TO"],
        start_date="2026-12-22",
        end_date="2026-12-22",
        source="yahoo",
        loader_resolver=lambda src: _GapLoader,
        include_provenance=True,
        max_fallback_attempts=1,
    )

    assert calls == ["CAE.TO"]
    assert out["_unresolved"] == ["CAE.TO"]
    assert out["_diagnostics"]["CAE.TO"]["attempts"] == [
        {"source": "yahoo", "reason": "no_data"}
    ]


def test_fetch_canadian_network_failure_does_not_probe_sibling_venue() -> None:
    """A transport failure is not evidence that the listing changed venue."""
    calls: list[str] = []

    class _NetworkFailureLoader:
        name = "yahoo"

        def fetch(self, codes, start_date, end_date, interval="1D"):
            calls.extend(codes)
            self.fetch_errors = {code: "network_failure" for code in codes}
            return {}

    out = fetch_market_data(
        codes=["CAE.TO"],
        start_date="2026-12-22",
        end_date="2026-12-22",
        source="yahoo",
        loader_resolver=lambda src: _NetworkFailureLoader,
        max_fallback_attempts=1,
    )

    assert calls == ["CAE.TO"]
    assert out["_unresolved"] == ["CAE.TO"]
    assert out["_diagnostics"]["CAE.TO"]["attempts"] == [
        {"source": "yahoo", "reason": "network_failure"}
    ]


def test_acquisition_error_kind_marks_only_http_404_as_symbol_not_found() -> None:
    import requests

    from backtest.loaders.base import acquisition_error_kind

    def response(status: int) -> requests.Response:
        result = requests.Response()
        result.status_code = status
        return result

    assert acquisition_error_kind(requests.HTTPError("gone", response=response(404))) == "symbol_not_found"
    assert acquisition_error_kind(requests.HTTPError("busy", response=response(429))) == "network_failure"


def test_yahoo_loader_marks_404_as_symbol_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    import requests

    from backtest.loaders import yahoo_loader

    def raise_404(*args, **kwargs):
        response = requests.Response()
        response.status_code = 404
        raise requests.HTTPError("404 Not Found", response=response)

    monkeypatch.setattr(yahoo_loader.yahoo_client, "get_chart", raise_404)
    loader = yahoo_loader.DataLoader()

    assert loader.fetch(["CAE.V"], "2026-12-22", "2026-12-22", interval="1D") == {}
    assert loader.fetch_errors == {"CAE.V": "symbol_not_found"}


def test_ca_venue_sibling_swaps_suffix_only() -> None:
    """Unit check for the sibling helper, incl. hyphenated class bases."""
    from src.market_data import _ca_venue_sibling

    assert _ca_venue_sibling("HIVE.V") == "HIVE.TO"
    assert _ca_venue_sibling("HIVE.TO") == "HIVE.V"
    assert _ca_venue_sibling("BBD-B.TO") == "BBD-B.V"
    assert _ca_venue_sibling("PNG.V") == "PNG.TO"
    assert _ca_venue_sibling("AAPL.US") is None
    assert _ca_venue_sibling("local:HIVE.V") is None
    assert _ca_venue_sibling("BTC-USDT") is None


# --------------------------------------------------------------------------
# MARKET_DATA_ORDER_* overrides — auto routing honors the configured order,
# while explicit sources, local: codes and the chain-provider test hook keep
# their existing semantics.
# --------------------------------------------------------------------------


@pytest.fixture()
def us_equity_sina_first():
    """Apply a sina-first US-equity order override, restore defaults after.

    Env is managed manually (not via monkeypatch): the fixture's own teardown
    must scrub the var and refresh BEFORE monkeypatch's later undo, otherwise
    the chains would stay overridden for subsequent tests.
    """
    from backtest.loaders import registry

    os.environ["MARKET_DATA_ORDER_US_EQUITY"] = (
        "sina,yahoo,eastmoney,yfinance,tiingo,fmp,finnhub,alphavantage,local"
    )
    registry.refresh_source_order_overrides()
    try:
        yield
    finally:
        os.environ.pop("MARKET_DATA_ORDER_US_EQUITY", None)
        registry.refresh_source_order_overrides()


def test_fetch_auto_respects_source_order_override_head(
    us_equity_sina_first,
) -> None:
    """auto mode starts at the override's head (sina), not the default's."""
    from backtest.loaders.base import NoAvailableSourceError

    attempts: list[str] = []

    def resolver(src: str):
        attempts.append(src)
        if src == "sina":
            return _StubLoader
        raise NoAvailableSourceError(f"{src} unavailable in test")

    out = fetch_market_data(
        codes=["AAPL.US"],
        start_date="2026-01-01",
        end_date="2026-01-02",
        source="auto",
        loader_resolver=resolver,
    )
    assert attempts[0] == "sina"  # default head would be yahoo
    assert "_unresolved" not in out
    assert "AAPL.US" in out


def test_fetch_explicit_source_stays_src_first_with_override(
    us_equity_sina_first,
) -> None:
    """An explicit source= never gets reordered by the market's override."""
    from backtest.loaders.base import NoAvailableSourceError

    attempts: list[str] = []

    def resolver(src: str):
        attempts.append(src)
        if src == "yahoo":
            return _StubLoader
        raise NoAvailableSourceError(f"{src} unavailable in test")

    out = fetch_market_data(
        codes=["AAPL.US"],
        start_date="2026-01-01",
        end_date="2026-01-02",
        source="yahoo",
        loader_resolver=resolver,
    )
    assert attempts[0] == "yahoo"
    assert "stooq" not in attempts
    assert "AAPL.US" in out


def test_fetch_local_prefix_unaffected_by_override(
    us_equity_sina_first,
) -> None:
    """local: codes keep the local entry point — no-network sources are
    exempt from reordering."""
    seen: list[str] = []

    def resolver(src: str):
        seen.append(src)
        return _LocalAliasLoader

    out = fetch_market_data(
        codes=["local:AAPL"],
        start_date="2026-01-01",
        end_date="2026-01-02",
        source="auto",
        loader_resolver=resolver,
    )
    assert seen[0] == "local"
    assert "_unresolved" not in out


def test_fetch_chain_provider_hook_wins_over_override(
    us_equity_sina_first,
) -> None:
    """The fallback_chain_provider test hook defines the chain; the override
    must not leak its order in."""
    from backtest.loaders.base import NoAvailableSourceError

    attempts: list[str] = []

    def resolver(src: str):
        attempts.append(src)
        if src == "sina":
            return _StubLoader
        raise NoAvailableSourceError(f"{src} unavailable in test")

    out = fetch_market_data(
        codes=["AAPL.US"],
        start_date="2026-01-01",
        end_date="2026-01-02",
        source="auto",
        loader_resolver=resolver,
        fallback_chain_provider=lambda src: ["sina"],
    )
    # Detected source first, then the hook's chain — never the override order.
    assert attempts[:2] == ["yahoo", "sina"]
    assert "stooq" not in attempts
    assert "AAPL.US" in out


# --------------------------------------------------------------------------
# fetch_market_data_json
# --------------------------------------------------------------------------


def test_fetch_json_is_strict_and_parseable() -> None:
    payload = fetch_market_data_json(
        codes=["AAPL.US"],
        start_date="2026-01-01",
        end_date="2026-01-02",
        source="yahoo",
        loader_resolver=lambda src: _StubLoader,
    )
    parsed = json.loads(payload)  # must be valid JSON
    assert "AAPL.US" in parsed


def test_fetch_json_rejects_nan_via_allow_nan_false() -> None:
    class _NanLoader:
        def __init__(self) -> None:
            pass

        def fetch(self, codes, start_date, end_date, interval="1D"):
            idx = pd.to_datetime(["2026-01-01"])
            idx.name = "trade_date"
            # A NaN close must be sanitized to null by _json_safe, so strict
            # JSON (allow_nan=False) still succeeds.
            return {codes[0]: pd.DataFrame({"close": [float("nan")]}, index=idx)}

    payload = fetch_market_data_json(
        codes=["A.US"],
        start_date="2026-01-01",
        end_date="2026-01-02",
        source="yahoo",
        loader_resolver=lambda src: _NanLoader,
    )
    parsed = json.loads(payload)
    assert parsed["A.US"][0]["close"] is None


def test_fetch_auto_partial_batch_retries_missing_symbols_down_chain() -> None:
    """One 404 out of five must not strand the rest in _unresolved.

    yahoo serves four of five US symbols and omits the fifth; the chain walk
    must keep going with only the missing symbol so stooq can serve it, and
    provenance must name the source each symbol actually came from.
    """
    idx = pd.to_datetime(["2026-01-01"])
    idx.name = "trade_date"
    stooq_calls: list[list[str]] = []

    class _YahooPartialLoader:
        def fetch(self, codes, start_date, end_date, interval="1D"):
            return {
                code: pd.DataFrame({"close": [1.0]}, index=idx)
                for code in codes
                if code != "MSFT.US"
            }

    class _StooqLoader:
        def fetch(self, codes, start_date, end_date, interval="1D"):
            stooq_calls.append(list(codes))
            return {code: pd.DataFrame({"close": [2.0]}, index=idx) for code in codes}

    def resolver(src: str):
        return {"yahoo": _YahooPartialLoader, "sina": _StooqLoader}[src]

    out = fetch_market_data(
        codes=["AAPL.US", "MSFT.US", "NVDA.US", "AMZN.US", "META.US"],
        start_date="2026-01-01",
        end_date="2026-01-02",
        source="auto",
        loader_resolver=resolver,
        include_provenance=True,
    )

    prov = out["_provenance"]
    assert "_unresolved" not in out
    assert "MSFT.US" in out
    assert stooq_calls == [["MSFT.US"]]
    assert prov["MSFT.US"]["source"] == "sina"
    assert prov["MSFT.US"]["fallback_used"] is True
    assert prov["AAPL.US"]["source"] == "yahoo"


def test_fetch_auto_full_batch_never_touches_the_next_source() -> None:
    """When the chain head serves everything, the walk stops as before."""
    stooq_calls: list[list[str]] = []

    class _YahooFullLoader:
        def fetch(self, codes, start_date, end_date, interval="1D"):
            idx = pd.to_datetime(["2026-01-01"])
            idx.name = "trade_date"
            return {code: pd.DataFrame({"close": [1.0]}, index=idx) for code in codes}

    class _StooqLoader:
        def fetch(self, codes, start_date, end_date, interval="1D"):
            stooq_calls.append(list(codes))
            idx = pd.to_datetime(["2026-01-01"])
            idx.name = "trade_date"
            return {code: pd.DataFrame({"close": [2.0]}, index=idx) for code in codes}

    def resolver(src: str):
        return {"yahoo": _YahooFullLoader, "stooq": _StooqLoader}[src]

    out = fetch_market_data(
        codes=["AAPL.US", "NVDA.US"],
        start_date="2026-01-01",
        end_date="2026-01-02",
        source="auto",
        loader_resolver=resolver,
    )
    assert stooq_calls == []
    assert "AAPL.US" in out and "NVDA.US" in out


# --------------------------------------------------------------------------
# _settling_note (post-close revision-window hint)
# --------------------------------------------------------------------------


def _settling_frame(last_bar_utc, tz_name=None, timestamp_basis=None):
    idx = pd.DatetimeIndex([last_bar_utc])
    if idx.tz is None:
        idx = idx.tz_localize("UTC")
    if tz_name:
        idx = idx.tz_convert(tz_name)
    frame = pd.DataFrame({"close": [1.0]}, index=idx)
    attrs = {}
    if tz_name is not None:
        attrs["timezone"] = tz_name
    if timestamp_basis is not None:
        attrs["timestamp_basis"] = timestamp_basis
    return frame, attrs


def test_settling_note_flags_bar_within_window_of_close():
    """A bar dated today inside the post-close window is flagged."""
    from datetime import datetime, timezone

    now = datetime(2026, 12, 22, 21, 30, tzinfo=timezone.utc)
    frame, attrs = _settling_frame(
        datetime(2026, 12, 22, tzinfo=timezone.utc),
        "America/New_York",
        "session_date",
    )
    note = _settling_note(frame, attrs, now=now)
    assert note is not None and note["settling"] is True


def test_settling_note_ignores_settled_bars():
    """Bars older than the settling window carry no hint."""
    from datetime import datetime, timedelta, timezone

    now = datetime(2026, 12, 22, 21, 30, tzinfo=timezone.utc)
    frame, attrs = _settling_frame(
        now - timedelta(days=2), "America/New_York", "session_date"
    )
    assert _settling_note(frame, attrs, now=now) is None


def test_settling_note_ignores_bars_older_than_one_hour():
    """The window is 60 minutes, not 60 hours."""
    from datetime import datetime, timedelta, timezone

    now = datetime(2026, 12, 22, 21, 30, tzinfo=timezone.utc)
    frame, attrs = _settling_frame(now - timedelta(hours=2))
    assert _settling_note(frame, attrs, now=now) is None


def test_settling_note_unknown_timezone_recent_bar():
    """Without a known exchange timezone a recent bar still gets a generic flag."""
    from datetime import datetime, timedelta, timezone

    now = datetime(2026, 12, 22, 21, 30, tzinfo=timezone.utc)
    frame, attrs = _settling_frame(now - timedelta(minutes=10))
    note = _settling_note(frame, attrs, now=now)
    assert note is not None and note["settling"] is True
    assert note["settling_reason"] == "recent_bar"


def test_settling_note_uses_exchange_close_for_session_date_utc_labels():
    """Yahoo normalizes sessions to UTC midnight but closes at 16:00 New York."""
    from datetime import datetime, timezone

    now = datetime(2026, 12, 22, 21, 30, tzinfo=timezone.utc)
    frame, attrs = _settling_frame(
        datetime(2026, 12, 22, tzinfo=timezone.utc), "UTC", "session_date"
    )
    note = _settling_note(frame, attrs, market="us_equity", now=now)
    assert note is not None and note["settling"] is True
    assert "regular close" in note["settling_note"]


def test_settling_note_empty_frame_is_safe():
    """An empty frame never raises; provenance hints must not break a fetch."""
    frame = pd.DataFrame({"close": []}, index=pd.DatetimeIndex([]))
    assert _settling_note(frame, {"timezone": "America/New_York"}) is None
