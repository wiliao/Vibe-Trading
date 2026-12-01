from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import pytest

from src.tools import alpha_bench_tool
from src.tools.alpha_bench_tool import AlphaBenchTool, _load_universe_panel
from src.tools.alpha_compare_tool import AlphaCompareTool


def test_removed_universe_is_rejected_before_cache_or_download(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runtime_root = Mock(return_value=tmp_path)
    monkeypatch.setattr(alpha_bench_tool, "get_runtime_root", runtime_root)

    # A removed market's universe (and any non-sp500 key) is refused up front,
    # before the panel cache or a download is touched.
    with pytest.raises(ValueError, match="not recognized"):
        _load_universe_panel("btc-usdt", "2024-2024")

    runtime_root.assert_not_called()


@pytest.mark.parametrize("tool_class", [AlphaBenchTool, AlphaCompareTool])
def test_tool_schema_describes_actual_universe_limits(tool_class: type) -> None:
    description = tool_class.parameters["properties"]["universe"]["description"]

    # This branch ships the S&P 500 universe only; removed-market universes
    # (csi300, btc-usdt, nifty100) are absent from the schema.
    assert "sp500" in description
    assert "csi300" not in description
    assert "btc-usdt" not in description


def test_alpha_zoo_skill_describes_actual_universe_limits() -> None:
    skill = (
        Path(__file__).parents[1] / "src" / "skills" / "alpha-zoo" / "SKILL.md"
    ).read_text(encoding="utf-8")
    purpose = skill.split("## Purpose", 1)[1].split("## Tools Available", 1)[0]
    constraints = skill.split("## Constraints", 1)[1].split("## Common Pitfalls", 1)[0]

    assert "S&P 500" in purpose
    assert "BTC-USDT" not in purpose
    for expected in (
        "single instrument cannot be benched",
        "fund:*",
        "survivorship-biased",
        "requested_instruments",
        "fetched_instruments",
        "missing_instruments",
    ):
        assert expected in constraints
