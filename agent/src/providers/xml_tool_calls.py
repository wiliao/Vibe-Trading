"""Decode plain XML tool calls emitted as assistant text by some models."""

from __future__ import annotations

import html
import json
import re
from typing import Any

from src.kernel import contracts


_TOOL_CALL_RE = re.compile(r"<tool_call\b[^>]*>(.*?)</tool_call\s*>", re.IGNORECASE | re.DOTALL)
_XML_TOOL_CALL_START = "<tool_call"
_FUNCTION_RE = re.compile(
    r"<function\s*=\s*([A-Za-z_][A-Za-z0-9_.:-]*)\s*>(.*?)</function\s*>",
    re.IGNORECASE | re.DOTALL,
)
_ARGUMENTS_RE = re.compile(r"<arguments\b[^>]*>(.*?)</arguments\s*>", re.IGNORECASE | re.DOTALL)


def _reject_json_constant(value: str) -> None:
    """Reject non-JSON numeric constants such as NaN or Infinity."""
    raise ValueError(f"Invalid tool-call JSON constant: {value}")


def _inside_code_fence(text: str, offset: int) -> bool:
    """Return whether an offset falls inside a Markdown triple-backtick fence."""
    return text[:offset].count("```") % 2 == 1


def _split_text_before_xml_tool_call(text: str) -> tuple[str, str]:
    """Split stream text before a complete or partial ``<tool_call`` marker.

    Args:
        text: Newly released stream text not yet shown to the user.

    Returns:
        ``(visible, held)`` where ``held`` begins at the first possible XML
        tool-call marker, including a marker split across stream chunks.
    """
    lowered = text.lower()
    index = lowered.find(_XML_TOOL_CALL_START)
    if index >= 0:
        return text[:index], text[index:]
    for size in range(min(len(text), len(_XML_TOOL_CALL_START) - 1), 0, -1):
        if lowered.endswith(_XML_TOOL_CALL_START[:size]):
            return text[:-size], text[-size:]
    return text, ""


def _parse_xml_tool_calls(
    content: Any,
) -> tuple[list[contracts.ToolCallRequest], str]:
    """Decode valid ``<tool_call>`` blocks and remove them from visible commentary.

    The accepted shape is the plain XML emitted by Glimmer in text when its
    provider does not populate native ``tool_calls``::

        prose
        <tool_call>
        <function=web_search>
        <arguments>{"query": "..."}</arguments>
        </function>
        </tool_call>

    Multiple blocks are supported. Parsing is all-or-nothing: a malformed block
    leaves the entire payload untouched so the final-answer syntax guard can
    withhold it and request a correction.

    Args:
        content: Normalized assistant text, possibly with commentary preceding
            one or more XML tool-call blocks.

    Returns:
        ``(calls, remaining_text)``. When parsing fails, calls are empty and
        ``remaining_text`` is the original content.
    """
    if not isinstance(content, str) or "<tool_call" not in content.lower():
        return [], content if isinstance(content, str) else ""

    blocks = list(_TOOL_CALL_RE.finditer(content))
    if not blocks:
        return [], content

    calls: list[contracts.ToolCallRequest] = []
    spans: list[tuple[int, int]] = []
    for block in blocks:
        if _inside_code_fence(content, block.start()):
            return [], content
        body = block.group(1).strip()
        functions = list(_FUNCTION_RE.finditer(body))
        if len(functions) != 1:
            return [], content
        function = functions[0]
        if body[:function.start()].strip() or body[function.end():].strip():
            return [], content
        arguments_text = function.group(2).strip()
        arguments = list(_ARGUMENTS_RE.finditer(arguments_text))
        if len(arguments) != 1:
            return [], content
        argument = arguments[0]
        if arguments_text[:argument.start()].strip() or arguments_text[argument.end():].strip():
            return [], content
        raw_arguments = html.unescape(argument.group(1)).strip()
        try:
            value = (
                json.loads(raw_arguments, parse_constant=_reject_json_constant)
                if raw_arguments
                else {}
            )
        except (ValueError, RecursionError):
            return [], content
        if not isinstance(value, dict):
            return [], content
        calls.append(
            contracts.ToolCallRequest(
                id=f"xml_call_{len(calls) + 1}",
                name=function.group(1),
                arguments=value,
            )
        )
        spans.append(block.span())

    pieces: list[str] = []
    position = 0
    for start, end in spans:
        pieces.append(content[position:start])
        position = end
    pieces.append(content[position:])
    return calls, "".join(pieces).strip()
