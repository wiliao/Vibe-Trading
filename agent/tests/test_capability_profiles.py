"""Tests for the opt-in equity-weekly capability profile."""

from __future__ import annotations

import pytest

from src.config.accessor import get_env_config, reset_env_config
from src.product.capability_profiles import (
    EQUITY_WEEKLY_SKILLS,
    EQUITY_WEEKLY_TOOLS,
    FULL_PROFILE,
    current_capability_profile,
)
from src.product.context import ContextBuilder
from src.product.resources.memory import WorkspaceMemory
from src.product.resources.skills import SkillsLoader
from src.product.tool_loading import DeferredToolRegistry, prepare_registry
from src.product.tool_policy import ToolPolicy
from src.tools import build_registry

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _profile_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("VIBE_TRADING_CAPABILITY_PROFILE", raising=False)
    reset_env_config()
    yield
    monkeypatch.delenv("VIBE_TRADING_CAPABILITY_PROFILE", raising=False)
    reset_env_config()


def test_profile_defaults_to_full() -> None:
    assert current_capability_profile() is FULL_PROFILE
    assert get_env_config().agent_tuning.vibe_trading_capability_profile == "full"


def test_equity_weekly_profile_filters_registry_and_compacts_prompt(monkeypatch) -> None:
    monkeypatch.setenv("VIBE_TRADING_CAPABILITY_PROFILE", "equity-weekly")
    reset_env_config()
    assert current_capability_profile().tools == EQUITY_WEEKLY_TOOLS

    raw = build_registry(
        policy=ToolPolicy.from_config(get_env_config()), include_shell_tools=True
    )
    assert "alpha_compare" in raw.tool_names

    registry = prepare_registry(raw)
    assert isinstance(registry, DeferredToolRegistry)
    assert set(registry.tool_names) == set(EQUITY_WEEKLY_TOOLS)
    assert "alpha_compare" not in registry.tool_names
    assert "trading_place_order" not in registry.tool_names
    assert "load_tools" in registry.exposed_names()
    assert registry.expose(["alpha_compare"])["status"] == "error"

    prompt = ContextBuilder(registry, WorkspaceMemory()).build_system_prompt()
    assert len(prompt) < 25_000
    assert "## Output Principles" in prompt
    assert "trading-plan" in prompt
    assert "**Strategy Discovery**" not in prompt
    assert "alpha_compare" not in prompt


def test_skill_descriptions_can_be_restricted_and_shortened() -> None:
    loader = SkillsLoader()
    text = loader.get_descriptions(
        allowed=frozenset({"trading-plan"}), max_description_chars=60
    )
    assert "trading-plan:" in text
    assert "alpha-zoo:" not in text
    assert "…" in text
    assert all(len(line) < 120 for line in text.splitlines())
    assert EQUITY_WEEKLY_SKILLS  # the profile keeps its plan workflow skills
