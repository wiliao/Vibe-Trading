"""Regression tests for plain XML tool calls emitted by Glimmer."""

from __future__ import annotations

from langchain_core.messages import AIMessageChunk

from src.providers.response import parse_response


def _xml_call(name: str, arguments: str) -> str:
    return (
        "<tool_call>\n"
        f"<function={name}>\n"
        f"<arguments>{arguments}</arguments>\n"
        "</function>\n"
        "</tool_call>"
    )


def test_parse_multiple_glimmer_xml_calls_and_keep_commentary() -> None:
    content = (
        "Quick event check before writing.\n"
        + _xml_call("web_search", '{"query": "Lithium Americas earnings"}')
        + "\n"
        + _xml_call("web_search", '{"query": "QuantumScape earnings"}')
    )

    response = parse_response(AIMessageChunk(content=content))

    assert response.content == "Quick event check before writing."
    assert response.finish_reason == "tool_calls"
    assert [call.id for call in response.tool_calls] == ["xml_call_1", "xml_call_2"]
    assert [call.name for call in response.tool_calls] == ["web_search", "web_search"]
    assert [call.arguments for call in response.tool_calls] == [
        {"query": "Lithium Americas earnings"},
        {"query": "QuantumScape earnings"},
    ]


def test_malformed_xml_call_is_left_for_the_syntax_guard() -> None:
    content = "Checking.\n" + _xml_call("echo_probe", '{"marker": broken}')

    response = parse_response(AIMessageChunk(content=content))

    assert response.tool_calls == []
    assert response.content == content
    assert response.finish_reason == "stop"


def test_xml_call_inside_markdown_code_fence_is_not_executed() -> None:
    content = "Example syntax:\n```xml\n" + _xml_call("echo_probe", '{"marker": "demo"}') + "\n```"

    response = parse_response(AIMessageChunk(content=content))

    assert response.tool_calls == []
    assert response.content == content
    assert response.finish_reason == "stop"
