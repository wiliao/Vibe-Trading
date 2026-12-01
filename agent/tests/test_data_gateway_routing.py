"""Region-independent recovery on observed network health, not assumed location."""

import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pandas as pd
import pytest

from src.data_gateway.config import Config
from src.data_gateway.service import MarketDataGateway
from src.data_gateway.routing import NetworkRouter
from src.data_gateway.streams import StreamHub, Topic


def test_prefer_local_success_then_reprobe_baseline_after_network_history_expires():
    now = [0]
    router = NetworkRouter(cooldown=10, lifetime=30, clock=lambda: now[0])
    router.record("options", "blocked_here", False, 5)
    router.record("options", "works_here", True, 0.1)
    assert router.order("options", ["blocked_here", "works_here"]) == ["works_here", "blocked_here"]
    assert router.cooling("options", "blocked_here")
    assert router.order("bars:index", ["blocked_here", "works_here"]) == ["blocked_here", "works_here"]
    now[0] = 31
    assert router.order("options", ["blocked_here", "works_here"]) == ["blocked_here", "works_here"]
    assert not router.cooling("options", "blocked_here")


def test_existing_bar_loaders_switch_on_failure_without_changing_provenance(tmp_path, monkeypatch):
    from backtest.loaders import registry
    from src import market_data

    calls = []

    class Unavailable:
        name = "slow"
        volume_units = {}

        def is_available(self):
            return True

        def fetch(self, codes, *args, **kwargs):
            calls.append("slow")
            raise ConnectionError("upstream unavailable")

    class Fast:
        name = "fast"
        volume_units = {"us_equity": "shares"}

        def is_available(self):
            return True

        def fetch(self, codes, *args, **kwargs):
            calls.append("fast")
            return {codes[0]: pd.DataFrame({"close": [100.0]}, index=pd.to_datetime(["2026-01-01"]))}

    monkeypatch.setattr(registry, "_ensure_registered", lambda: None)
    monkeypatch.setattr(registry, "refresh_source_order_overrides", lambda: None)
    monkeypatch.setattr(registry, "LOADER_REGISTRY", {"slow": Unavailable, "fast": Fast})
    monkeypatch.setattr(registry, "FALLBACK_CHAINS", {"us_equity": ["slow", "fast"]})
    monkeypatch.setattr(market_data, "detect_source", lambda code: "slow")
    g = MarketDataGateway(Config(tmp_path))
    try:
        first = g.bars(codes=["AAPL.US"], start_date="2026-01-01", end_date="2026-01-02")
        assert first["ok"], first
        assert first["data"]["_provenance"]["AAPL.US"]["source"] == "fast"
        second = g.bars(codes=["MSFT.US"], start_date="2026-01-01", end_date="2026-01-02")
        assert second["ok"] and calls.count("slow") == 1
        assert second["data"]["_provenance"]["MSFT.US"]["volume_unit"] == "shares"
    finally:
        g.close()


def test_exchange_holiday_is_not_evidence_of_a_missing_equity_bar():
    from src.data_gateway.historical import describe_coverage

    params = {"start_date": "2026-11-11", "end_date": "2026-11-13", "interval": "1m"}
    # An exchange holiday is not evidence of a missing equity bar.
    assert describe_coverage([{"trade_date": "2026-11-12T18:00:00"}], params, "us_equity")["status"] == "unverified"


def test_half_open_probe_keeps_outage_throttle_but_recovers_before_exponential_expiry():
    now = [0]
    router = NetworkRouter(cooldown=30, lifetime=300, clock=lambda: now[0])
    router.record("bars:us_equity:1D", "yahoo", False, 1)
    router.record("bars:us_equity:1D", "yahoo", False, 1)
    assert router.recovery_probe("bars:us_equity:1D", ["yahoo"]) is None
    now[0] = 31
    assert router.cooling("bars:us_equity:1D", "yahoo")  # Original 60-second backoff.
    assert router.recovery_probe("bars:us_equity:1D", ["yahoo"]) == "yahoo"
    assert all(router.recovery_probe("bars:us_equity:1D", ["yahoo"]) is None for _ in range(100))
    router.record("bars:us_equity:1D", "yahoo", True, 0.1)
    assert not router.cooling("bars:us_equity:1D", "yahoo")
    assert router.recovery_probe("bars:index:1D", ["yahoo"]) is None


def test_recovered_source_is_actually_called_while_old_cooldown_would_return_503(tmp_path, monkeypatch):
    import json
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backtest.loaders import registry
    from src import market_data
    from src.data_gateway import api

    monkeypatch.setattr(registry, "_ensure_registered", lambda: None)
    monkeypatch.setattr(registry, "refresh_source_order_overrides", lambda: None)
    monkeypatch.setattr(registry, "FALLBACK_CHAINS", {"us_equity": ["yahoo"]})
    monkeypatch.setattr(market_data, "detect_source", lambda code: "yahoo")
    calls = []

    def fetch(**kwargs):
        calls.append(1)
        return json.dumps(
            {"AAPL.US": [{"trade_date": "2026-11-01", "close": 100}], "_provenance": {"AAPL.US": {"source": "yahoo"}}}
        )

    monkeypatch.setattr(market_data, "fetch_market_data_json", fetch)
    gateway = MarketDataGateway(Config(tmp_path))
    now = [0]
    gateway.router.clock = lambda: now[0]
    for _ in range(2):
        gateway.router.record("bars:us_equity:1D", "yahoo", False, 1)
    monkeypatch.setattr(api, "get_gateway", lambda: gateway)
    app = FastAPI()
    api.register_gateway_routes(app, lambda: None)
    try:
        with TestClient(app) as client:
            params = {"codes": ["AAPL.US"], "start_date": "2026-11-01", "end_date": "2026-11-02", "interval": "1D"}
            response = client.post("/data/bars", json=params)
            assert response.status_code == 503 and calls == []
            # A distinct page avoids the deliberate per-request 30s throttle.
            now[0] = 31
            response = client.post("/data/bars", json={**params, "max_rows": 99})
            assert response.status_code == 200, response.text
            assert response.json()["ok"] and len(calls) == 1
    finally:
        gateway.close()


def test_recovery_prefers_previously_working_source_and_rotates_if_it_still_fails():
    now = [0.0]
    router = NetworkRouter(cooldown=30, lifetime=300, clock=lambda: now[0])
    scope = "bars:ca_equity:1D"
    router.record(scope, "working", True, 1)
    for _ in range(4):
        router.record(scope, "working", False, 1)
    for _ in range(3):
        router.record(scope, "blocked", False, 1)
        router.record(scope, "alternative", False, 1)
    now[0] = 31
    assert router.recovery_probe(scope, ["blocked", "working", "alternative"]) == "working"
    assert all(router.recovery_probe(scope, ["blocked", "working", "alternative"]) is None for _ in range(100))
    router.record(scope, "working", False, 1)
    now[0] = 62
    assert router.recovery_probe(scope, ["blocked", "working", "alternative"]) == "blocked"
    router.record(scope, "blocked", False, 1)
    now[0] = 93
    assert router.recovery_probe(scope, ["blocked", "working", "alternative"]) == "alternative"
    router.record(scope, "working", True, 1)
    assert scope not in router.probe_tried
    assert not router.cooling(scope, "working")
    now[0] = 500
    router.prune()
    assert not router.health and not router.probe_tried


def test_options_recover_while_exponential_cooldown_is_still_active(tmp_path):
    from src.data_gateway.config import Config
    from src.data_gateway.service import MarketDataGateway
    from dataclasses import replace
    import time

    calls = []
    gateway = MarketDataGateway(
        replace(Config(tmp_path), sources=("test",)),
        {
            "options_chain": {
                "test": lambda **kwargs: calls.append(1) or {"ok": True, "data": {"ticker": kwargs["ticker"]}}
            }
        },
    )
    now = [0.0]
    gateway.router.clock = lambda: now[0]
    gateway.router.record("options_chain", "test", True, 1)
    for _ in range(4):
        gateway.router.record("options_chain", "test", False, 1)
    gateway.failures[("options_chain", "test")] = time.monotonic() + 100
    try:
        assert not gateway.options_chain("AAPL")["ok"] and not calls
        now[0] = 31
        recovered = gateway.options_chain("SPY")
        assert recovered["ok"] and calls == [1]
        assert not gateway.router.cooling("options_chain", "test")
        assert ("options_chain", "test") not in gateway.failures
    finally:
        gateway.close()


def test_options_capacity_pressure_has_short_retry_without_poisoning_health(tmp_path):
    from src.data_gateway.config import Config
    from src.data_gateway.service import MarketDataGateway
    from dataclasses import replace

    calls = []
    gateway = MarketDataGateway(
        replace(Config(tmp_path), sources=("test",)),
        {"options_chain": {"test": lambda **kwargs: calls.append(1) or {"ok": True}}},
    )
    try:
        for _ in range(gateway.config.workers):
            assert gateway.source_slots.acquire(blocking=False)
        value = gateway.options_chain("AAPL")
        assert not value["ok"] and value["retry_after_seconds"] == 1 and not calls
        assert not gateway.router.health and not gateway.failures
        for _ in range(gateway.config.workers):
            gateway.source_slots.release()
        assert gateway.options_chain("SPY")["ok"] and calls == [1]
    finally:
        gateway.close()


def test_skipped_options_routes_do_not_restart_a_full_request_cooldown(tmp_path, monkeypatch):
    """A new symbol just before half-open must recover at the source deadline."""
    import threading
    import time
    from src.data_gateway import service

    now = [100.0]
    monkeypatch.setattr(service, "time", SimpleNamespace(monotonic=lambda: now[0], time=time.time))
    calls = []
    gateway = MarketDataGateway(
        replace(Config(tmp_path), sources=("test",)),
        {"options_chain": {"test": lambda **kwargs: calls.append(kwargs["ticker"]) or {"ok": True}}},
    )
    gateway.router.clock = lambda: now[0]
    finished = threading.Event()
    original_done = gateway._done

    def done(key, future, **kwargs):
        original_done(key, future, **kwargs)
        finished.set()

    monkeypatch.setattr(gateway, "_done", done)
    for _ in range(4):
        gateway.router.record("options_chain", "test", False, 0.1)
    gateway.failures[("options_chain", "test")] = now[0] + 30
    try:
        now[0] = 129.0
        first = gateway.options_chain("AAPL", allow_stale=False)
        assert finished.wait(1)
        assert not first["ok"] and calls == []
        assert 0 < first["retry_after_seconds"] <= 1.01
        # Repeated callers still cannot probe ahead of the original deadline.
        assert not gateway.options_chain("AAPL", allow_stale=False)["ok"]
        assert calls == []
        now[0] = 130.1
        assert gateway.options_chain("AAPL", allow_stale=False)["ok"]
        assert calls == ["AAPL"]
    finally:
        gateway.close()


def test_router_retry_delay_keeps_exponential_and_half_open_limits():
    now = [100.0]
    router = NetworkRouter(clock=lambda: now[0])
    for _ in range(4):
        router.record("options", "a", False, 1)
    now[0] = 129
    assert router.retry_after("options", ["a"]) == 1
    assert router.recovery_probe("options", ["a"]) is None
    now[0] = 130
    assert router.recovery_probe("options", ["a"]) == "a"
    assert router.retry_after("options", ["a"]) == 30
    assert router.recovery_probe("options", ["a"]) is None
    # A healthy alternative must not inherit a failed source's delay.
    router.record("options", "b", True, 0.1)
    assert router.retry_after("options", ["a", "b"]) == 0


def test_later_same_adapter_success_allows_one_probe_without_clearing_backoff():
    now = [100.0]
    router = NetworkRouter(cooldown=30, clock=lambda: now[0])
    router.record("bars:ca_equity:1D", "yahoo", False, 1)
    # Different adapters and success before this failure prove nothing.
    router.record("bars:index:1D", "yahoo", True, 0.1)
    now[0] += 1
    router.record("bars:us_equity:1D", "td_direct", True, 0.1)
    assert router.recovery_probe("bars:ca_equity:1D", ["yahoo"]) is None
    router.record("bars:index:1D", "yahoo", True, 0.1)
    assert router.retry_after("bars:ca_equity:1D", ["yahoo"]) == 0
    assert router.recovery_probe("bars:ca_equity:1D", ["yahoo"]) == "yahoo"
    assert router.cooling("bars:ca_equity:1D", "yahoo")
    assert all(router.recovery_probe("bars:ca_equity:1D", ["yahoo"]) is None for _ in range(100))
    router.record("bars:ca_equity:1D", "yahoo", False, 0.1)
    now[0] += 1
    router.record("bars:index:1D", "yahoo", True, 0.1)
    assert router.recovery_probe("bars:ca_equity:1D", ["yahoo"]) is None
    assert router.retry_after("bars:ca_equity:1D", ["yahoo"]) == 29


@pytest.mark.parametrize("restored", [True, False])
def test_mixed_request_completes_only_cooled_missing_market_after_sibling_success(tmp_path, monkeypatch, restored):
    import time
    from backtest.loaders import registry
    from src import market_data

    registry._ensure_registered()
    calls = []

    class Loader:
        name = "recovery_fixture"
        volume_units = {"us_equity": "shares", "ca_equity": "shares"}

        def is_available(self):
            return True

        def fetch(self, codes, *args, **kwargs):
            calls.extend(codes)
            if any(code.endswith(".TO") or code.endswith(".V") for code in codes) and not restored:
                raise ConnectionError("Canada endpoint still unavailable")
            time.sleep(0.02)  # Canada walker first finishes while this call runs.
            result = {}
            for code in codes:
                frame = pd.DataFrame(
                    {"open": [10.0], "high": [11.0], "low": [9.0], "close": [10.0], "volume": [100.0]},
                    index=pd.to_datetime(["2026-11-12"]),
                )
                frame.index.name = "trade_date"
                frame.attrs["quote_currency"] = "CAD" if code.endswith(".TO") or code.endswith(".V") else "USD"
                result[code] = frame
            return result

    monkeypatch.setitem(registry.LOADER_REGISTRY, Loader.name, Loader)
    for market in ("ca_equity", "us_equity"):
        monkeypatch.setitem(registry.FALLBACK_CHAINS, market, [Loader.name])
    monkeypatch.setattr(registry, "get_source_order_override", lambda market: None)
    monkeypatch.setattr(market_data, "detect_source", lambda code: Loader.name)
    gateway = MarketDataGateway(Config(tmp_path))
    try:
        gateway.router.record("bars:ca_equity:1D", Loader.name, False, 0.1)
        response = gateway.bars(
            codes=["TD.TO", "AAPL.US"], start_date="2026-11-12", end_date="2026-11-12", interval="1D"
        )
        # Healthy data is never replayed. When the TSX code stays unresolved,
        # its TSX-Venue sibling (.TO <-> .V) retries through the same chain; a
        # recovered first attempt needs no sibling retry.
        assert calls == ["AAPL.US", "TD.TO"] + ([] if restored else ["TD.V"])
        if not restored:
            assert response["complete"] is False
            assert response["data"]["_unresolved"] == ["TD.TO"]
            assert gateway.router.cooling("bars:ca_equity:1D", Loader.name)
            assert gateway.router.recovery_probe("bars:ca_equity:1D", [Loader.name]) is None
            assert gateway.cache.stats()["memory_entries"] == 0
            assert response["data"]["_diagnostics"]["TD.TO"][-1]["reason"] == "network_failure"
            return
        assert response["complete"] is True, response
        assert response["data"]["_recovery"]["TD.TO"]["state"] == "recovered_in_request"
        assert "retry_after_seconds" not in response
        assert response["data"]["_provenance"]["TD.TO"]["quote_currency"] == "CAD"
        assert response["data"]["_provenance"]["AAPL.US"]["quote_currency"] == "USD"
        assert response["data"]["_diagnostics"]["TD.TO"][0]["reason"] == "network_cooldown"
    finally:
        gateway.close()


def test_cooldown_partial_exposes_actual_remaining_delay_and_is_not_cached(tmp_path, monkeypatch):
    from backtest.loaders import registry
    from src import market_data

    monkeypatch.setattr(registry, "_ensure_registered", lambda: None)
    monkeypatch.setattr(registry, "get_source_order_override", lambda market: None)
    monkeypatch.setattr(registry, "FALLBACK_CHAINS", {"ca_equity": ["blocked"]})
    monkeypatch.setattr(market_data, "detect_source", lambda code: "blocked")
    gateway = MarketDataGateway(Config(tmp_path))
    now = [100.0]
    gateway.router.clock = lambda: now[0]
    try:
        gateway.router.record("bars:ca_equity:1D", "blocked", False, 1)
        now[0] += 25
        value = gateway.bars(codes=["TD.TO"], start_date="2026-11-12", end_date="2026-11-12", interval="1D")
        assert not value["complete"]
        assert value["retry_after_seconds"] == 5
        assert value["data"]["_recovery"]["TD.TO"] == {"state": "waiting_for_route", "retry_after_seconds": 5}
        assert gateway.cache.stats()["memory_entries"] == 0
    finally:
        gateway.close()


def test_known_healthy_fallback_precedes_unobserved_baseline():
    router = NetworkRouter()
    router.record("bars:ca_equity:1D", "yahoo", True, 0.1)
    assert router.order("bars:ca_equity:1D", ["td_direct", "yahoo"]) == ["yahoo", "td_direct"]
    assert router.order("bars:index:1D", ["td_direct", "yahoo"]) == ["td_direct", "yahoo"]


@pytest.mark.parametrize('reasons', [['source_busy'], ['source_busy', 'network_failure']])
def test_failed_network_attempt_is_never_reissued_as_deferred_admission(tmp_path, monkeypatch, reasons):
    """Only wholly local admission failures qualify; mixed/network failures do not."""
    import json
    from backtest.loaders import registry
    from src import market_data

    calls = []
    monkeypatch.setattr(registry, '_ensure_registered', lambda: None)
    monkeypatch.setattr(registry, 'get_source_order_override', lambda market: None)
    monkeypatch.setattr(registry, 'LOADER_REGISTRY', {
        source: lambda: SimpleNamespace(is_available=lambda: True) for source in ('first', 'second')
    })
    monkeypatch.setattr(registry, 'FALLBACK_CHAINS', {'us_equity': ['first', 'second']})
    monkeypatch.setattr(market_data, 'detect_source', lambda code: 'first')

    def fetch(**params):
        calls.append(params['source'])
        return json.dumps({'_diagnostics': {c: {'attempts': [
            {'reason': reason} for reason in reasons
        ]} for c in params['codes']}})

    monkeypatch.setattr(market_data, 'fetch_market_data_json', fetch)
    gateway = MarketDataGateway(Config(tmp_path))
    try:
        value = gateway.bars(codes=['AAPL.US'], start_date='2026-01-02', end_date='2026-01-02')
        assert not value['ok']
        assert calls == ['first', 'second']
    finally:
        gateway.close()
