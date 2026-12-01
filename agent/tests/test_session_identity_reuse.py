"""Only already settled exact identities can avoid a network resolver call."""

from src.product.tool_policy import ToolPolicy
from src.config.accessor import get_env_config


from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

from src.product.identity.ledger import IdentityLedger
from src.agent.runtime import AgentRuntime
from src.agent.tools import ToolRegistry
from src.tools.symbol_search_tool import SymbolSearchTool
from tests.test_agent_loop_deterministic_cache import _drive


@pytest.mark.parametrize("symbol", ["SHOP.TO", "TD.TO"])
def test_reuse_keeps_user_assertion_and_ledger_version_unchanged(tmp_path, symbol):
    ledger = IdentityLedger(run_dir=tmp_path, user_message=f"Compare {symbol}")
    before = ledger.identity_summary()
    result = json.loads(ledger.reusable_resolution({"query": symbol}))
    assert result["reused"] and not result["network_lookup_performed"]
    assert result["data"]["candidates"][0]["source"] == ["user_message"]
    assert result["data"]["candidates"][0]["symbol"] == symbol
    assert ledger.identity_summary() == before


@pytest.mark.parametrize("arguments", [
    {"query": "AAPL"}, {"query": "SHOP"}, {"query": "SHOP.TO Shopify"},
    {"query": "SHOP.TO", "refresh": True}, {"query": "TD"},
])
def test_bare_new_enriched_or_explicit_fresh_queries_use_resolver(tmp_path, arguments):
    ledger = IdentityLedger(run_dir=tmp_path, user_message="Read SHOP.TO")
    assert ledger.reusable_resolution(arguments) is None


@pytest.mark.parametrize("status", ["ambiguous", "conflicting", "invalidated", "unresolved", "not_found"])
def test_unsettled_identity_never_reuses(tmp_path, status):
    ledger = IdentityLedger(run_dir=tmp_path, user_message="Read SHOP.TO")
    key = next(iter(ledger._identities))
    ledger._identities[key] = replace(ledger._identities[key], status=status)
    assert ledger.reusable_resolution({"query": "SHOP.TO"}) is None


def test_context_constraints_still_require_resolver(tmp_path, monkeypatch):
    ledger = IdentityLedger(run_dir=tmp_path, user_message="Read SHOP.TO")
    monkeypatch.setattr(type(ledger.resolution_context), "constraints_for", lambda *args: (object(),))
    assert ledger.reusable_resolution({"query": "SHOP.TO"}) is None


@pytest.mark.parametrize("mode", ["reuse", "refresh", "denied"])
def test_actual_loop_reuses_without_bypassing_policy_or_identity(tmp_path, monkeypatch, mode):
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(tmp_path))
    tool = SymbolSearchTool()
    calls = []

    def execute(**kwargs):
        calls.append(kwargs)
        return json.dumps({"ok": True, "data": {"query": "SHOP.TO", "candidates": [{"symbol": "SHOP.TO"}], "sources": {"fixture": "ok"}}})

    monkeypatch.setattr(tool, "execute", execute)
    if mode == "denied":
        monkeypatch.setenv("VIBE_TRADING_DENY_TOOL_PREFIXES", "search_symbol")
    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(tool)
    agent = AgentRuntime(registry=registry, llm=SimpleNamespace(), max_iterations=3)
    agent.memory.run_dir = str(tmp_path)
    agent.tool_env.identity = IdentityLedger(run_dir=tmp_path, user_message="Read SHOP.TO")
    before = agent.tool_env.identity.identity_summary()
    args = {"query": "SHOP.TO", **({"refresh": True} if mode == "refresh" else {})}
    messages, trace = _drive(agent, "search_symbol", tmp_path, [args])
    result = json.loads(messages[-1]["content"])
    if mode == "reuse":
        assert not calls and result["reused"]
        assert agent.tool_env.identity.identity_summary() == before
        assert any(row["type"] == "identity_reused" for row in trace)
    elif mode == "refresh":
        assert len(calls) == 1 and not result.get("reused")
    else:
        assert not calls and result["status"] == "error"
