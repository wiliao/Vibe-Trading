"""Prompt routing, cache stability, and opt-in turn pacing coverage."""

from __future__ import annotations

from src.product.tool_policy import ToolPolicy


import json
from pathlib import Path

import pytest

from src.product.context import ContextBuilder
from src.product.pacing import TurnPacing
from src.agent.runtime import AgentRuntime
from src.product.resources.memory import WorkspaceMemory
from src.product.resources.skills import SkillsLoader
from src.product.tool_loading import loading_policy
from src.agent.tools import BaseTool, ToolRegistry
from src.kernel.contracts import LLMResponse, ToolCallRequest
from src.config.accessor import get_env_config, reset_env_config

pytestmark = pytest.mark.unit


def test_request_triage_and_routing_are_short_and_explicit() -> None:
    prompt = ContextBuilder(ToolRegistry(policy=ToolPolicy.from_config(get_env_config())), WorkspaceMemory()).build_system_prompt()

    assert prompt.index("## Request Triage") < prompt.index("## Output Principles")
    assert "question" in prompt and "task" in prompt
    assert "one line naming possible next steps" in prompt
    assert 'load_skill("financial-facts")' in prompt
    assert 'load_skill("trading-plan")' in prompt
    assert 'load_skill("shadow-account") as the FIRST tool call' in prompt
    assert "Post-backtest attribution" not in prompt


def test_lazy_initial_tools_include_market_and_indicator_tools() -> None:
    assert "get_market_data" in loading_policy()["initial_tools"]
    assert "technical_indicators" in loading_policy()["initial_tools"]


def test_quantlib_index_is_available_through_the_normal_skill_loader() -> None:
    loader = SkillsLoader()
    content = loader.get_content("quantlib-index")
    assert "# quantlib_call function index" in content
    assert "`risk`" in content
    assert "`historical_var" in content


def test_moved_workflow_rules_live_in_their_skills() -> None:
    loader = SkillsLoader()
    prompt = ContextBuilder(ToolRegistry(policy=ToolPolicy.from_config(get_env_config())), WorkspaceMemory(), skills_loader=loader).build_system_prompt()
    assert "Original issuer or regulatory HTTPS" not in prompt
    assert "shadow_pnl" not in prompt
    assert "financial-facts/v1" in loader.get_content("financial-facts")
    assert "shadow_pnl" in loader.get_content("shadow-account")
    assert "observed prices for every symbol" in loader.get_content("trading-plan")
    assert "Layer 1 — Trade Attribution" in loader.get_content("strategy-generate")


def test_pacing_knobs_are_disabled_by_default_and_env_configurable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VIBE_TRADING_MID_TURN_NUDGE_ROUNDS", raising=False)
    monkeypatch.delenv("VIBE_TRADING_WRAP_UP_NUDGE_REMAINING", raising=False)
    reset_env_config()
    assert get_env_config().agent_tuning.vibe_trading_mid_turn_nudge_rounds == 0
    assert get_env_config().agent_tuning.vibe_trading_wrap_up_nudge_remaining == 0

    monkeypatch.setenv("VIBE_TRADING_MID_TURN_NUDGE_ROUNDS", "2")
    monkeypatch.setenv("VIBE_TRADING_WRAP_UP_NUDGE_REMAINING", "4")
    reset_env_config()
    config = get_env_config().agent_tuning
    assert config.vibe_trading_mid_turn_nudge_rounds == 2
    assert config.vibe_trading_wrap_up_nudge_remaining == 4


class _MarketObservation(BaseTool):
    name = "get_market_data"
    description = "Return a test market observation."
    parameters = {"type": "object", "properties": {"symbol": {"type": "string"}}}
    is_readonly = True
    repeatable = True

    def execute(self, symbol: str = "AAPL.US", **kwargs: object) -> str:
        return json.dumps({"ok": True, "symbol": symbol, "close": 100.0})


class _ScriptedLLM:
    model_name = "offline"

    def __init__(self) -> None:
        self.responses = [
            LLMResponse(tool_calls=[ToolCallRequest(id="c1", name="get_market_data", arguments={})]),
            LLMResponse(tool_calls=[ToolCallRequest(id="c2", name="get_market_data", arguments={})]),
            LLMResponse(content="The answer is ready."),
        ]
        self.requests = []

    def stream_chat(self, messages, **kwargs):
        self.requests.append(messages)
        return self.responses.pop(0)


def test_enabled_mid_turn_nudge_is_injected_after_data_without_commentary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VIBE_TRADING_MID_TURN_NUDGE_ROUNDS", "2")
    monkeypatch.setenv("VIBE_TRADING_WRAP_UP_NUDGE_REMAINING", "0")
    reset_env_config()
    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(_MarketObservation())
    llm = _ScriptedLLM()
    loop = AgentRuntime(registry=registry, llm=llm, max_iterations=4)
    loop.memory.run_dir = str(tmp_path)

    result = loop.run("Compare the two observations.")

    assert result["status"] == "success"
    trace = (Path(result["run_dir"]) / "thread.jsonl").read_text(encoding="utf-8")
    assert '"name": "mid_turn_nudge"' in trace
    assert any(
        isinstance(message.get("content"), str)
        and "Evidence is already in hand" in message["content"]
        for request in llm.requests
        for message in request
    )


class _BashObservation(BaseTool):
    name = "bash"
    description = "Return a test shell observation."
    parameters = {"type": "object", "properties": {"command": {"type": "string"}}}
    is_readonly = True
    repeatable = True

    def execute(self, command: str = "echo ok", **kwargs: object) -> str:
        return json.dumps({"status": "ok", "exit_code": 0, "stdout": "observed data"})


class _BashScriptedLLM(_ScriptedLLM):
    def __init__(self) -> None:
        self.responses = [
            LLMResponse(tool_calls=[ToolCallRequest(id="b1", name="bash", arguments={"command": "cat data"})]),
            LLMResponse(tool_calls=[ToolCallRequest(id="b2", name="bash", arguments={"command": "cat data"})]),
            LLMResponse(content="The answer is ready."),
        ]
        self.requests = []


def test_mid_turn_nudge_does_not_count_shell_reads_as_fresh_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VIBE_TRADING_MID_TURN_NUDGE_ROUNDS", "2")
    monkeypatch.setenv("VIBE_TRADING_WRAP_UP_NUDGE_REMAINING", "0")
    reset_env_config()
    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(_BashObservation())
    llm = _BashScriptedLLM()
    loop = AgentRuntime(registry=registry, llm=llm, max_iterations=4)
    loop.memory.run_dir = str(tmp_path)

    result = loop.run("Use the shell data.")

    assert result["status"] == "success"
    trace = (Path(result["run_dir"]) / "thread.jsonl").read_text(encoding="utf-8")
    assert '"name": "mid_turn_nudge"' not in trace
    assert not any(
        isinstance(message.get("content"), str)
        and "Evidence is already in hand" in message["content"]
        for request in llm.requests
        for message in request
    )


def test_nudge_evidence_gate_distinguishes_data_from_local_inspection() -> None:
    failed = {
        "role": "tool",
        "name": "bash",
        "content": json.dumps({"status": "error", "exit_code": 1, "stderr": "boom"}),
    }
    succeeded = {
        "role": "tool",
        "name": "bash",
        "content": json.dumps({"status": "ok", "exit_code": 0, "stdout": "observed data"}),
    }
    read_ok = {
        "role": "tool",
        "name": "read_file",
        "content": json.dumps({"status": "ok", "content": "old watchlist"}),
    }
    market_ok = {
        "role": "tool",
        "name": "get_market_data",
        "content": json.dumps({"ok": True, "close": 100.0}),
    }
    market_failed = {
        "role": "tool",
        "name": "get_market_data",
        "content": json.dumps({"status": "error", "error_code": "no_market_data"}),
    }

    assert not TurnPacing._has_successful_tool_result([failed], {"bash"})
    assert TurnPacing._has_successful_tool_result([succeeded], {"bash"})
    assert not TurnPacing._has_successful_data_result([succeeded])
    assert not TurnPacing._has_successful_data_result([read_ok])
    assert not TurnPacing._has_successful_data_result([market_failed])
    assert TurnPacing._has_successful_data_result([market_ok])


class _DataThenShellLLM:
    model_name = "offline"

    def __init__(self) -> None:
        self.responses = [
            LLMResponse(tool_calls=[ToolCallRequest(id="d1", name="get_market_data", arguments={})]),
            LLMResponse(tool_calls=[ToolCallRequest(id="b1", name="bash", arguments={"command": "cat data"})]),
            LLMResponse(tool_calls=[ToolCallRequest(id="b2", name="bash", arguments={"command": "cat data"})]),
            LLMResponse(content="The answer is ready."),
        ]
        self.requests = []

    def stream_chat(self, messages, **kwargs):
        self.requests.append(messages)
        return self.responses.pop(0)


def test_mid_turn_nudge_does_not_treat_later_shell_reads_as_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VIBE_TRADING_MID_TURN_NUDGE_ROUNDS", "2")
    monkeypatch.setenv("VIBE_TRADING_WRAP_UP_NUDGE_REMAINING", "0")
    reset_env_config()
    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(_MarketObservation())
    registry.register(_BashObservation())
    loop = AgentRuntime(registry=registry, llm=_DataThenShellLLM(), max_iterations=5)
    loop.memory.run_dir = str(tmp_path)

    result = loop.run("Fetch one observation and inspect the notes.")

    assert result["status"] == "success"
    trace = (Path(result["run_dir"]) / "thread.jsonl").read_text(encoding="utf-8")
    assert '"name": "mid_turn_nudge"' not in trace


def test_mid_turn_nudge_waits_for_a_pending_requested_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VIBE_TRADING_MID_TURN_NUDGE_ROUNDS", "2")
    monkeypatch.setenv("VIBE_TRADING_WRAP_UP_NUDGE_REMAINING", "0")
    reset_env_config()
    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(_MarketObservation())
    loop = AgentRuntime(
        registry=registry, llm=_ScriptedLLM(), max_iterations=4,
        background_manager=None,
    )
    loop.memory.run_dir = str(tmp_path)

    result = loop.run("Update report.md with the comparison.")

    trace = (Path(result["run_dir"]) / "thread.jsonl").read_text(encoding="utf-8")
    assert '"name": "mid_turn_nudge"' not in trace
    assert result["status"] == "failed"
    assert "run ended without writing" in result["reason"]


class _RepeatingObservationLLM:
    model_name = "offline"

    def __init__(self) -> None:
        self.calls = 0
        self.requests = []

    def stream_chat(self, messages, **kwargs):
        self.calls += 1
        self.requests.append(messages)
        if self.calls <= 3:
            return LLMResponse(tool_calls=[
                ToolCallRequest(
                    id=f"same-{self.calls}",
                    name="bash",
                    arguments={"command": "echo same"},
                )
            ])
        return LLMResponse(content="The answer is ready.")


def test_repeat_result_nudge_fires_early_only_for_repeated_observations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VIBE_TRADING_MID_TURN_NUDGE_ROUNDS", "0")
    reset_env_config()
    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(_BashObservation())
    llm = _RepeatingObservationLLM()
    loop = AgentRuntime(registry=registry, llm=llm, max_iterations=6)
    loop.memory.run_dir = str(tmp_path)

    result = loop.run("Repeat the same market observation.")

    assert result["status"] == "success"
    trace = (Path(result["run_dir"]) / "thread.jsonl").read_text(encoding="utf-8")
    assert trace.count('"name": "repeat_result_nudge"') == 1
    assert '"name": "mid_turn_nudge"' not in trace
    nudge_requests = [
        message["content"]
        for request in llm.requests
        for message in request
        if isinstance(message.get("content"), str)
        and "Your last 2 tool rounds returned the same results" in message["content"]
    ]
    assert len(nudge_requests) == 1


class _ProbeSequenceBash(BaseTool):
    name = "bash"
    description = "Succeed once, then fail for two differently named sources."
    parameters = {"type": "object", "properties": {"command": {"type": "string"}}}
    is_readonly = True
    repeatable = True

    def execute(self, command: str = "", **kwargs: object) -> str:
        if command == "ok":
            return '{"status":"ok","exit_code":0,"stdout":"fresh evidence"}'
        return '{"status":"error","exit_code":1,"stderr":"source unavailable"}'


class _FailureProbeLLM:
    model_name = "offline"

    def __init__(self) -> None:
        self.calls = 0
        self.requests = []

    def stream_chat(self, messages, **kwargs):
        self.calls += 1
        self.requests.append(messages)
        if self.calls == 1:
            command = "ok"
        elif self.calls == 2:
            command = "eastmoney"
        elif self.calls == 3:
            command = "stooq"
        else:
            return LLMResponse(content="Done.")
        return LLMResponse(tool_calls=[
            ToolCallRequest(id=f"probe-{self.calls}", name="bash", arguments={"command": command})
        ])


def test_two_distinct_failed_probes_do_not_trigger_repeat_nudge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VIBE_TRADING_MID_TURN_NUDGE_ROUNDS", "0")
    reset_env_config()
    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(_ProbeSequenceBash())
    llm = _FailureProbeLLM()
    loop = AgentRuntime(registry=registry, llm=llm, max_iterations=6)
    loop.memory.run_dir = str(tmp_path)

    result = loop.run("Try two different sources.")

    assert result["status"] == "success"
    trace = (Path(result["run_dir"]) / "thread.jsonl").read_text(encoding="utf-8")
    assert '"name": "repeat_result_nudge"' not in trace
    assert not any(
        isinstance(message.get("content"), str)
        and "returned the same results" in message["content"]
        for request in llm.requests
        for message in request
    )
