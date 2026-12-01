"""Unadjusted (raw) bars on request — owner decision 2026-11-26.

Asked for a symbol's unadjusted high/low, real-model runs found every source in
the chain serving split/dividend-adjusted bars and either answered with them or
spent rounds writing a private fetcher. ``get_market_data(adjustment="raw")``
now asks the chain for unadjusted bars: a source that can serve them is asked to
(its request parameter pinned here), a source that cannot refuses so the chain
moves on, every served frame states the adjustment actually applied, and the
opt-in loader cache keeps raw and adjusted series apart. Omitting the parameter
is today's behaviour exactly.

This branch carries only US/Canada markets, so the fixtures exercise the generic
dispatch with a ``us_equity`` chain and an ``index`` (native-raw) request rather
than the removed A-share adapters. All payloads are fixtures; no test opens a
socket.
"""

from __future__ import annotations

import json

import pandas as pd
import pytest

_RAW_CLOSES = [1475.01, 1478.50]


def _bars(closes, *, adjustment=None, start="2025-09-01") -> pd.DataFrame:
    index = pd.date_range(start, periods=len(closes), freq="B", name="trade_date")
    frame = pd.DataFrame(
        {
            "open": closes,
            "high": [c + 5 for c in closes],
            "low": [c - 5 for c in closes],
            "close": closes,
            "volume": [100.0] * len(closes),
        },
        index=index,
    )
    if adjustment is not None:
        frame.attrs["adjustment"] = adjustment
    return frame


# ---------------------------------------------------------------------------
# Shared fetch path: honour, refuse, verify the served caliber
# ---------------------------------------------------------------------------


class _AdjustedOnly:
    """Yahoo-like: serves only adjusted bars, knows no raw request."""

    name = "yahoo"
    volume_units = {}
    calls: list = []

    def is_available(self):
        return True

    def fetch(self, codes, start, end, interval="1D"):
        type(self).calls.append(list(codes))
        return {code: _bars([9.0, 9.5]) for code in codes}


class _RawCapable:
    """A source that declares raw US bars and honours the request."""

    name = "rawcap"
    volume_units = {"us_equity": "shares"}
    raw_markets = frozenset({"us_equity"})
    requests: list = []
    stamp = "raw"

    def is_available(self):
        return True

    def fetch(self, codes, start, end, *, interval="1D", adjustment=None):
        type(self).requests.append(adjustment)
        stamp = type(self).stamp if adjustment == "raw" else "split_dividend"
        return {code: _bars(_RAW_CLOSES, adjustment=stamp) for code in codes}


@pytest.fixture
def chain(monkeypatch):
    from backtest.loaders import registry
    from src import market_data

    _AdjustedOnly.calls = []
    _RawCapable.requests = []
    _RawCapable.stamp = "raw"
    classes = {"yahoo": _AdjustedOnly, "rawcap": _RawCapable}
    monkeypatch.setattr(registry, "_ensure_registered", lambda: None)
    monkeypatch.setattr(registry, "refresh_source_order_overrides", lambda: None)
    monkeypatch.setattr(registry, "get_source_order_override", lambda market: None)
    monkeypatch.setattr(registry, "LOADER_REGISTRY", dict(classes))
    monkeypatch.setattr(registry, "FALLBACK_CHAINS", {"us_equity": ["yahoo", "rawcap"]})
    monkeypatch.setattr(market_data, "detect_source", lambda code: "yahoo")
    return classes


def _direct(**kwargs):
    from backtest.loaders import registry
    from src.market_data import fetch_market_data

    return fetch_market_data(
        codes=["AAPL.US"], start_date="2025-09-01", end_date="2025-09-02",
        include_provenance=True, loader_resolver=lambda name: registry.LOADER_REGISTRY[name],
        **kwargs,
    )


def test_raw_request_skips_a_source_that_cannot_serve_raw(chain):
    out = _direct(adjustment="raw")

    assert _AdjustedOnly.calls == []
    assert _RawCapable.requests == ["raw"]
    assert [row["close"] for row in out["AAPL.US"]] == _RAW_CLOSES
    assert out["_provenance"]["AAPL.US"]["source"] == "rawcap"
    assert out["_provenance"]["AAPL.US"]["adjustment"] == "raw"


def test_raw_request_drops_a_frame_that_is_not_raw(chain):
    _RawCapable.stamp = "split_dividend"  # a loader that ignored the request

    out = _direct(adjustment="raw")

    assert "AAPL.US" not in out
    assert out["_unresolved"] == ["AAPL.US"]
    reasons = [a["reason"] for a in out["_diagnostics"]["AAPL.US"]["attempts"]]
    assert reasons == ["adjustment_unsupported", "adjustment_unsupported"]


def test_raw_request_serves_a_source_whose_default_is_already_raw(chain):
    """An index has no corporate actions: every source's level is raw."""
    from backtest.loaders import registry
    from src.market_data import fetch_market_data

    out = fetch_market_data(
        codes=["^GSPC"], start_date="2025-09-01", end_date="2025-09-02", adjustment="raw",
        include_provenance=True, loader_resolver=lambda name: registry.LOADER_REGISTRY[name],
    )

    assert _AdjustedOnly.calls == [["^GSPC"]]
    assert out["_provenance"]["^GSPC"]["adjustment"] == "raw"


def test_default_request_passes_no_adjustment_to_any_loader(chain):
    out = _direct()

    assert _AdjustedOnly.calls == [["AAPL.US"]]
    assert _RawCapable.requests == []
    assert out["_provenance"]["AAPL.US"]["source"] == "yahoo"
    assert out["_provenance"]["AAPL.US"]["adjustment"] == "split_dividend"


def test_unknown_adjustment_is_refused(chain):
    with pytest.raises(ValueError, match="adjustment"):
        _direct(adjustment="qfq")


# ---------------------------------------------------------------------------
# Tool, gateway and MCP surfaces
# ---------------------------------------------------------------------------


def _tool():
    from src.config.accessor import get_env_config
    from src.tools.market_data_tool import MarketDataTool
    from src.tools.path_utils import FileRoots

    return MarketDataTool(roots=FileRoots.from_config(get_env_config().api))


def test_tool_schema_offers_raw_adjustment():
    from src.tools.market_data_tool import MarketDataTool

    schema = MarketDataTool.parameters["properties"]["adjustment"]
    assert schema["enum"] == ["raw"]
    assert "adjustment" not in MarketDataTool.parameters["required"]


def test_tool_rejects_an_unknown_adjustment():
    out = json.loads(_tool().execute(
        codes=["AAPL.US"], start_date="2025-09-01", end_date="2025-09-02", adjustment="qfq",
    ))
    assert out["ok"] is False and "adjustment" in out["error"]


def test_tool_names_the_raw_refusal_when_no_source_can_serve(chain):
    from backtest.loaders import registry

    registry.FALLBACK_CHAINS["us_equity"] = ["yahoo"]
    out = json.loads(_tool().execute(
        codes=["AAPL.US"], start_date="2025-09-01", end_date="2025-09-02", adjustment="raw",
        loader_resolver=lambda name: registry.LOADER_REGISTRY[name],
    ))

    assert out["status"] == "error" and out["error_code"] == "no_market_data"
    assert "adjustment='raw'" in out["error"]
    assert "AAPL.US" not in out
    assert _AdjustedOnly.calls == []


def test_gateway_keys_and_serves_raw_separately(chain, tmp_path):
    from src.data_gateway.config import Config
    from src.data_gateway.service import MarketDataGateway

    gateway = MarketDataGateway(Config(tmp_path))
    try:
        raw = gateway.bars(codes=["AAPL.US"], start_date="2025-09-01", end_date="2025-09-02",
                           adjustment="raw")
        default = gateway.bars(codes=["AAPL.US"], start_date="2025-09-01", end_date="2025-09-02")
    finally:
        gateway.close()

    assert raw["data"]["_provenance"]["AAPL.US"]["adjustment"] == "raw"
    assert raw["data"]["_provenance"]["AAPL.US"]["source"] == "rawcap"
    # The default request is a separate gateway entry: it reaches a loader
    # again, without the raw request, and is served adjusted. (Which source
    # serves it is the router's health order: rawcap just succeeded.)
    assert default["data"]["_provenance"]["AAPL.US"]["adjustment"] == "split_dividend"
    assert _RawCapable.requests[0] == "raw"
    assert "raw" not in _RawCapable.requests[1:]
    assert len(_RawCapable.requests) + len(_AdjustedOnly.calls) == 2


def test_gateway_reports_the_raw_refusal_reason(chain, tmp_path):
    from backtest.loaders import registry
    from src.data_gateway.config import Config
    from src.data_gateway.service import MarketDataGateway

    registry.FALLBACK_CHAINS["us_equity"] = ["yahoo"]
    gateway = MarketDataGateway(Config(tmp_path))
    try:
        out = gateway.bars(codes=["AAPL.US"], start_date="2025-09-01", end_date="2025-09-02",
                           adjustment="raw")
    finally:
        gateway.close()

    assert out["data"]["_unresolved"] == ["AAPL.US"]
    assert {a["reason"] for a in out["data"]["_diagnostics"]["AAPL.US"]} == {"adjustment_unsupported"}


def test_mcp_get_market_data_forwards_adjustment(monkeypatch):
    import mcp_server

    gmd = getattr(mcp_server.get_market_data, "fn", None) or mcp_server.get_market_data
    monkeypatch.setattr(mcp_server, "_get_loader", lambda src: _RawCapable)
    _RawCapable.requests = []

    out = json.loads(gmd(codes=["AAPL.US"], start_date="2025-09-01", end_date="2025-09-02",
                         source="yahoo", adjustment="raw"))

    assert _RawCapable.requests == ["raw"]
    assert out["_provenance"]["AAPL.US"]["adjustment"] == "raw"
