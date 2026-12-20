"""Named, opt-in capability profiles for narrowing the agent's surface."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CapabilityProfile:
    """A named allowlist of tools/skills plus prompt-weight choices.

    ``None`` for a field means "unrestricted" (the ``full`` profile).
    """

    name: str
    tools: frozenset[str] | None = None
    skills: frozenset[str] | None = None
    compact_prompt: bool = False
    skill_description_chars: int | None = None


# The fifteen tools used by recent weekly-plan runs (load_tools is added by
# DeferredToolRegistry). Keeping this list evidence-based avoids hiding a tool
# the weekly-plan workflow actually calls.
EQUITY_WEEKLY_TOOLS = frozenset({
    "ask_user",
    "bash",
    "edit_file",
    "get_market_data",
    "get_sec_filings",
    "get_stock_news",
    "load_skill",
    "load_tools",
    "read_file",
    "read_url",
    "remember",
    "search_symbol",
    "technical_indicators",
    "web_search",
    "write_file",
})

# Skills relevant to the US/CA weekly-plan workflow. Other bundled skills stay
# loadable by name, but are not advertised in the always-on prompt.
EQUITY_WEEKLY_SKILLS = frozenset({
    "compact-trading-plan-creation",
    "data-routing",
    "technical-basic",
    "trading-plan",
    "us-stock-news",
    "weekly-trading-plan",
    "yfinance",
})


FULL_PROFILE = CapabilityProfile(name="full")
EQUITY_WEEKLY_PROFILE = CapabilityProfile(
    name="equity-weekly",
    tools=EQUITY_WEEKLY_TOOLS,
    skills=EQUITY_WEEKLY_SKILLS,
    compact_prompt=True,
    skill_description_chars=140,
)

CAPABILITY_PROFILES = {
    "full": FULL_PROFILE,
    "equity-weekly": EQUITY_WEEKLY_PROFILE,
}


def current_capability_profile() -> CapabilityProfile:
    """Return the profile selected by VIBE_TRADING_CAPABILITY_PROFILE.

    Unknown values fall back to ``full`` so a typo cannot make the agent
    unusable; the setting is validated by the env schema too.
    """
    from src.config.accessor import get_env_config

    raw = get_env_config().agent_tuning.vibe_trading_capability_profile
    name = (raw or "full").strip().lower().replace("_", "-")
    return CAPABILITY_PROFILES.get(name, FULL_PROFILE)
