"""Tests for startup preflight checks."""

from __future__ import annotations


import requests

from src import preflight


def _configure_llm_preflight(monkeypatch) -> None:
    """Install a minimal OpenAI-compatible provider environment for preflight tests."""
    from src.providers import settings
    from src.providers import diagnostics

    monkeypatch.setenv("LANGCHAIN_PROVIDER", "openai")
    monkeypatch.setenv("LANGCHAIN_MODEL_NAME", "gpt-test")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.test/v1")
    monkeypatch.delenv("OPENAI_API_BASE", raising=False)
    monkeypatch.setattr(settings, "_ensure_dotenv", lambda: None)
    monkeypatch.setattr(settings, "_sync_provider_env", lambda: None)
    monkeypatch.setattr(
        diagnostics,
        "provider_diagnostics",
        lambda *, policy: {
            "base_url": "https://example.test/v1",
            "timeout_seconds": 120,
            "max_retries": 2,
            "proxy": {},
        },
    )


def test_llm_preflight_probe_does_not_follow_redirects(monkeypatch) -> None:
    """A redirect response still proves the HTTPS provider base is reachable."""
    _configure_llm_preflight(monkeypatch)
    calls: list[tuple[str, dict[str, object]]] = []

    def fake_get(url: str, **kwargs: object) -> object:
        calls.append((url, kwargs))
        response = requests.Response()
        response.status_code = 307
        return response

    monkeypatch.setattr(requests, "get", fake_get)

    result = preflight._check_llm_provider()

    assert result.status == "ready"
    assert calls == [
        (
            "https://example.test",
            {
                "timeout": 10,
                "allow_redirects": False,
            },
        )
    ]


def test_llm_preflight_probe_reports_request_errors(monkeypatch) -> None:
    """Request failures remain critical errors for the LLM provider check."""
    _configure_llm_preflight(monkeypatch)

    def fake_get(url: str, **kwargs: object) -> object:
        del url, kwargs
        raise requests.Timeout("timed out")

    monkeypatch.setattr(requests, "get", fake_get)

    result = preflight._check_llm_provider()

    assert result.status == "error"
    assert result.critical is True
    assert "Timeout: timed out" in result.message


def test_llm_preflight_reports_client_and_stream_timeout(monkeypatch) -> None:
    """The two timeout limits must be distinguishable in preflight."""
    _configure_llm_preflight(monkeypatch)
    from src.providers import diagnostics

    monkeypatch.setenv("TIMEOUT_SECONDS", "1800")
    monkeypatch.setenv("VIBE_TRADING_LLM_TIMEOUT_SECONDS", "300")
    monkeypatch.setattr(
        diagnostics,
        "provider_diagnostics",
        lambda *, policy: {
            "base_url": "https://example.test/v1",
            "timeout_seconds": 1800,
            "max_retries": 2,
            "proxy": {},
        },
    )
    response = requests.Response()
    response.status_code = 200
    monkeypatch.setattr(requests, "get", lambda *args, **kwargs: response)

    result = preflight._check_llm_provider()

    assert result.status == "ready"
    assert "client_timeout=1800s" in result.message
    assert "stream_timeout=300s" in result.message


def test_copilot_preflight_uses_sdk_auth_instead_of_openai_base_url(
    monkeypatch,
) -> None:
    """Copilot has no OpenAI base URL because the official SDK owns transport."""
    import src.providers.copilot_auth as copilot_auth
    from src.providers import settings
    from src.providers import diagnostics

    monkeypatch.setenv("LANGCHAIN_PROVIDER", "copilot")
    monkeypatch.setenv("LANGCHAIN_MODEL_NAME", "claude-sonnet-5")
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.delenv("OPENAI_API_BASE", raising=False)
    monkeypatch.setattr(settings, "_ensure_dotenv", lambda: None)
    monkeypatch.setattr(settings, "_sync_provider_env", lambda: None)
    monkeypatch.setattr(
        diagnostics,
        "provider_diagnostics",
        lambda *, policy: {
            "base_url": "https://api.githubcopilot.com",
            "timeout_seconds": 120,
            "max_retries": 2,
            "proxy": {},
        },
    )
    monkeypatch.setattr(
        copilot_auth,
        "get_copilot_auth_status",
        lambda: (True, "sykuang (via gh)"),
        raising=False,
    )

    result = preflight._check_llm_provider()

    assert result.status == "ready"
    assert result.critical is False
    assert "sykuang (via gh)" in result.message


def test_content_filter_threshold_check(monkeypatch) -> None:
    """Content Filter Threshold row must appear in preflight output."""
    monkeypatch.setenv("CONTENT_FILTER_WARNING_THRESHOLD", "0.10")

    result = preflight._check_content_filter_threshold()

    assert result.name == "Content Filter Threshold"
    assert result.status == "ready"
    assert "10%" in result.message
    assert "CONTENT_FILTER_WARNING_THRESHOLD" in result.message


def test_content_filter_threshold_default(monkeypatch) -> None:
    """Default threshold is 5% when env var is unset."""
    monkeypatch.delenv("CONTENT_FILTER_WARNING_THRESHOLD", raising=False)

    result = preflight._check_content_filter_threshold()

    assert result.name == "Content Filter Threshold"
    assert result.status == "ready"
    assert "5%" in result.message
