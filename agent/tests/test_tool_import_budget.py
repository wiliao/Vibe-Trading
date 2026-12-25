"""Tool discovery must not pay for heavy optional dependencies.

``_discover_subclasses()`` imports every ``src.tools`` module on every
registry build, and ``build_registry()`` runs on every session start. The
heavy dependencies behind the options/alpha/risk math (scipy via
``src.quantlib``) and the MCP client stack (fastmcp, the MCP SDK, key_value)
used to load eagerly through tool-module imports, adding seconds to every
CLI/API startup even when no option was priced and no MCP server configured.

They are now imported lazily at their use sites. This test pins that budget
in a child interpreter — the discovery cache is process-wide, so an
in-process check would be contaminated by earlier tests — and asserts the
tools that own the lazy imports still register and still execute.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

AGENT_DIR = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.unit

# Top-level packages that must stay out of ``sys.modules`` after a plain
# discovery + registry build. ``pandas``/``numpy`` are core dependencies the
# market-data tools import directly, so they are not part of this budget.
_BUDGET_PACKAGES = ("scipy", "fastmcp", "mcp", "key_value", "httpx")

_PROBE = """
import json
import sys

sys.path.insert(0, {agent_dir!r})

from src.config.accessor import get_env_config
from src.product.tool_policy import ToolPolicy
from src.tools import build_registry

registry = build_registry(
    policy=ToolPolicy.from_config(get_env_config()),
    include_shell_tools=True,
)
names = set(registry.tool_names)

# Snapshot the import budget BEFORE exercising the lazy sites: running a
# tool is supposed to load its heavy dependency on demand.
budget_violations = sorted(p for p in {budget!r} if p in sys.modules)

# The lazy-import sites must still work end to end.
from src.tools.options_pricing_tool import OptionsPricingTool

priced = json.loads(
    OptionsPricingTool().execute(
        spot=100, strike=100, expiry_days=30, volatility=0.2, option_type="call"
    )
)

from src.tools.options_payoff_tool import OptionsPayoffTool

import numpy as np

payoff = json.loads(
    OptionsPayoffTool().execute(
        legs=[{{"option_type": "call", "strike": 110, "qty": 1}}],
        entry_spot=100,
        expiry_days=30,
        volatility=0.2,
    )
)

print(
    json.dumps(
        {{
            "budget_violations": budget_violations,
            "alpha_compare_registered": "alpha_compare" in names,
            "options_pricing_registered": "options_pricing" in names,
            "options_payoff_registered": "options_payoff" in names,
            "pricing_status": priced.get("status"),
            "payoff_status": payoff.get("status"),
            "tool_count": len(names),
        }}
    )
)
"""


def _run_probe() -> dict:
    """Run the discovery probe in a child interpreter and return its result."""
    code = _PROBE.format(agent_dir=str(AGENT_DIR), budget=list(_BUDGET_PACKAGES))
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=AGENT_DIR,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_registry_build_stays_out_of_heavy_optional_imports() -> None:
    result = _run_probe()

    assert result["budget_violations"] == [], (
        "heavy packages loaded during discovery/registry build: "
        + ", ".join(result["budget_violations"])
    )
    assert result["tool_count"] == 109


def test_lazy_import_tools_still_register_and_execute() -> None:
    result = _run_probe()

    assert result["alpha_compare_registered"]
    assert result["options_pricing_registered"]
    assert result["options_payoff_registered"]
    # options_pricing computes a finite BS price; options_payoff prices one
    # leg with an omitted premium (the lazy bs_price path in options_payoff).
    assert result["pricing_status"] == "ok"
    assert result["payoff_status"] in ("ok", "degenerate")