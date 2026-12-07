"""Prompt-to-variable extraction for swarm preset task templates.

`SwarmTool` resolves the team preset from the user prompt and then fills the
preset's YAML template variables. The helpers here keep those variables tied
to what the user actually asked for, using the vocabularies declared in each
preset YAML under ``agent/src/swarm/presets/``.
"""

from __future__ import annotations

import re
from typing import Any

# Market labels used in YAML templates (English, compatible with {market} placeholders).
_MARKET_PATTERNS: list[tuple[str, list[str]]] = [
    ("US", ["美股", "纳斯达克", "标普", "道琼斯", r"S&P", r"\.US\b", r"\bUS\s+(?:equities|stocks?|market)\b", r"\bU\.S\.\s+(?:equities|stocks?|market)\b"]),
    ("Canada", ["加拿大", "加股", r"\bTSX\b", r"\.TO\b", r"\.V\b", r"\bCanad(?:a|ian)\b"]),
]

# Risk tolerance for global_allocation_committee (English).
_RISK_PATTERNS: list[tuple[str, list[str]]] = [
    ("conservative", ["保守", r"低风险", "稳健偏保守", r"conservative"]),
    ("moderate", ["稳健", "中等风险", r"moderate", r"balanced"]),
    ("aggressive", ["激进", "高风险", "进取", r"aggressive"]),
]


_STRATEGY_TYPE_PATTERNS: list[tuple[str, list[str]]] = [
    ("low-price", [r"\blow[- ]price\b", r"\bcheap\b", r"\bdiscount\b", r"\blow premium\b"]),
    ("dual-low", [r"\bdual[- ]low\b", r"\bdouble[- ]low\b"]),
    ("high-convexity", [r"\bhigh[- ]convexity\b", r"\bconvexity\b"]),
    ("rotation", [r"\brotation\b", r"\brotate\b", r"\brebalance\b"]),
]

_TARGET_VARIABLE_PATTERNS: list[tuple[str, list[str]]] = [
    ("volatility", [r"\bvolatility\b", r"\bvol\b", r"\bvariance\b", r"\brisk\b"]),
    ("direction", [r"\bdirection(?:al)?\b", r"\bup[- ]down\b", r"\bclassification\b"]),
    ("return", [r"\breturns?\b", r"\balpha\b", r"\bpredict\b", r"\bforecast\b"]),
]

_REVIEW_PERIOD_PATTERNS: list[tuple[str, list[str]]] = [
    ("monthly", [r"\bmonthly\b", r"\bmonth(?:ly)?\b"]),
    ("quarterly", [r"\bquarter(?:ly)?\b", r"\bq[1-4]\b"]),
]

_SECTOR_PATTERNS: list[tuple[str, list[str]]] = [
    ("banks", [r"\bbank(?:s|ing)?\b", r"\bfinancials?\b"]),
    ("consumer", [r"\bconsumer\b", r"\bretail\b", r"\bstaples\b", r"\bdiscretionary\b"]),
    ("semiconductors", [r"\bsemi(?:s|conductors?)?\b", r"\bchip(?:s)?\b"]),
    ("technology", [r"\btech(?:nology)?\b", r"\bsoftware\b", r"\binternet\b"]),
    ("energy", [r"\benergy\b", r"\boil\b", r"\bgas\b", r"\bpower\b"]),
    ("healthcare", [r"\bhealth ?care\b", r"\bbiotech\b", r"\bpharma\b"]),
    ("industrials", [r"\bindustrial(?:s)?\b", r"\bmanufacturing\b"]),
    ("real estate", [r"\breal estate\b", r"\bproperty\b", r"\breit(?:s)?\b"]),
    ("utilities", [r"\butilit(?:y|ies)\b"]),
    ("materials", [r"\bmaterials?\b", r"\bmetals?\b", r"\bmining\b"]),
]

# Commodity labels accepted by commodity_research_team (see the preset YAML).
_COMMODITY_PATTERNS: list[tuple[str, list[str]]] = [
    ("crude oil", [r"\bcrude(?:\s+oil)?\b", r"\bWTI\b", r"\bBrent\b", "原油"]),
    ("natural gas", [r"\bnatural\s+gas\b", "天然气"]),
    ("iron ore", [r"\biron\s+ore\b", "铁矿石"]),
    ("gold", [r"\bgold\b", "黄金"]),
    ("silver", [r"\bsilver\b", "白银"]),
    ("copper", [r"\bcopper\b", "铜"]),
    ("aluminum", [r"\balumin(?:um|ium)\b", "铝"]),
    ("nickel", [r"\bnickel\b", "镍"]),
    ("lithium", [r"\blithium\b", "锂"]),
    ("coal", [r"\bcoal\b", r"\bcoking\s+coal\b", "煤炭", "焦煤"]),
    ("soybeans", [r"\bsoybeans?\b", "大豆"]),
    ("rebar", [r"\brebar\b", r"\bsteel\s+rebar\b", "螺纹钢"]),
]

# Factor types accepted by factor_research_committee (see the preset YAML).
_FACTOR_TYPE_PATTERNS: list[tuple[str, list[str]]] = [
    ("value", [r"\bvalue\b", r"\bvaluation\b", "价值"]),
    ("momentum", [r"\bmomentum\b", r"\btrend[- ]following\b", "动量"]),
    ("quality", [r"\bquality\b", "质量"]),
    ("growth", [r"\bgrowth\b", "成长"]),
    ("alternative", [r"\balternative\b", "另类"]),
]

# Event types accepted by event_driven_task_force (see the preset YAML).
_EVENT_TYPE_PATTERNS: list[tuple[str, list[str]]] = [
    ("M&A", [r"\bM&A\b", r"\bmergers?\b", r"\bacquisitions?\b", "并购", "收购"]),
    ("earnings", [r"\bearnings\b", "财报", "业绩"]),
    ("insider trading", [r"\binsider\b", "内部人", "内幕"]),
    ("policy", [r"\bpolicy\b", r"\bregulat(?:ion|ory)\b", "政策", "监管"]),
    ("litigation", [r"\blitigation\b", r"\blawsuits?\b", "诉讼"]),
    ("management change", [r"\bmanagement\s+change\b", "高管变动", "管理层变动"]),
]

# Market views accepted by derivatives_strategy_desk (see the preset YAML).
_VIEW_PATTERNS: list[tuple[str, list[str]]] = [
    ("long volatility", [r"\blong\s+vol(?:atility)?\b", "做多波动率"]),
    ("short volatility", [r"\bshort\s+vol(?:atility)?\b", "做空波动率"]),
    ("bullish", [r"\bbullish\b", r"\bupside\b", "看涨", "看多"]),
    ("bearish", [r"\bbearish\b", r"\bdownside\b", "看跌", "看空"]),
    ("neutral", [r"\bneutral\b", r"\brange[- ]bound\b", "中性", "震荡"]),
]

# Fund types accepted by fund_selection_panel (see the preset YAML).
_FUND_TYPE_PATTERNS: list[tuple[str, list[str]]] = [
    ("QDII", [r"\bQDII\b"]),
    ("index-enhanced", [r"\bindex[- ]enhanced\b", "指数增强"]),
    ("quant hedge", [r"\bquant(?:itative)?\s+hedge\b", r"\bhedge\s+fund\b", "量化对冲", "对冲基金"]),
    ("balanced", [r"\bbalanced\b", r"\bhybrid\b", "平衡型", "混合型"]),
    ("bond", [r"\bbond\b", r"\bfixed[- ]income\b", "债券", "固收", "债基"]),
    ("equity", [r"\bequit(?:y|ies)\b", r"\bstocks?\b", "股票型", "权益"]),
]




def build_variables(preset_name: str, prompt: str) -> dict[str, str]:
    """Build the template variables a preset needs from one user prompt.

    Args:
        preset_name: Matched preset name.
        prompt: User's original prompt.

    Returns:
        Dict of template variables for the preset's YAML template.
    """
    from src.tools.swarm_tool import _build_variables

    return _build_variables(preset_name, prompt)


def merge_variables(variables: dict[str, str], overrides: Any) -> tuple[dict[str, str], str | None]:
    """Merge caller-supplied template-variable overrides over extracted values.

    Args:
        variables: Variables extracted from the prompt.
        overrides: Explicit values from the tool call; None means no override.

    Returns:
        Tuple of (merged variables, error string or None).
    """
    if overrides is None:
        return variables, None
    if not isinstance(overrides, dict):
        return variables, "variables must be an object of string values"
    merged = dict(variables)
    for key, value in overrides.items():
        if not isinstance(key, str) or not isinstance(value, str):
            return variables, "variables must be an object of string values"
        merged[key] = value
    return merged, None
