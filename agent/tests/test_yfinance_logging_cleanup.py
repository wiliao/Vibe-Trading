"""yfinance fallback noise is suppressed without hiding application logs."""

from __future__ import annotations

import logging
import warnings

import pandas as pd
import pytest

from backtest.loaders import yfinance_loader as yfl


def test_download_history_silences_vendor_noise_but_keeps_application_logs(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    yf_logger = logging.getLogger("yfinance")
    previous_level = yf_logger.level
    app_logger = logging.getLogger("vibe.test.yfinance_cleanup")

    def noisy_download(*args, **kwargs):
        yf_logger.error("$XIU.TO: possibly delisted; no price data found")
        warnings.warn(
            "The 'generic' unit for NumPy timedelta is deprecated",
            DeprecationWarning,
            stacklevel=1,
        )
        app_logger.warning("application warning remains visible")
        return "downloaded"

    monkeypatch.setattr(yfl.yf, "download", noisy_download)
    with caplog.at_level(logging.WARNING):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            result = yfl._download_history("XIU.TO", "2026-12-22", "2026-12-23", "1d")

    assert result == "downloaded"
    assert not any("possibly delisted" in record.getMessage() for record in caplog.records)
    assert any("application warning remains visible" in record.getMessage() for record in caplog.records)
    assert not any("NumPy timedelta" in str(warning.message) for warning in caught)
    assert yf_logger.level == previous_level


def test_download_history_restores_logger_level_after_exception(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    yf_logger = logging.getLogger("yfinance")
    previous_level = yf_logger.level

    def failing_download(*args, **kwargs):
        yf_logger.error("vendor error should be hidden")
        raise RuntimeError("download failed")

    monkeypatch.setattr(yfl.yf, "download", failing_download)
    with caplog.at_level(logging.WARNING):
        with pytest.raises(RuntimeError, match="download failed"):
            yfl._download_history("XIU.TO", "2026-12-22", "2026-12-23", "1d")

    assert not any("vendor error should be hidden" in record.getMessage() for record in caplog.records)
    assert yf_logger.level == previous_level


def test_declared_currency_silences_ticker_diagnostics(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class _NoisyTicker:
        @property
        def history_metadata(self):
            logging.getLogger("yfinance").error("vendor metadata noise")
            warnings.warn(
                "The 'generic' unit for NumPy timedelta is deprecated",
                DeprecationWarning,
                stacklevel=1,
            )
            return {"currency": "CAD"}

    monkeypatch.setattr(yfl.yf, "Ticker", lambda symbol: _NoisyTicker())
    with caplog.at_level(logging.WARNING):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            assert yfl._declared_currency("XIU.TO") == "CAD"

    assert not any("vendor metadata noise" in record.getMessage() for record in caplog.records)
    assert not any("NumPy timedelta" in str(warning.message) for warning in caught)


def test_fetch_collapses_per_symbol_no_data_warnings(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(yfl, "loader_cache_get", lambda **kwargs: None)
    monkeypatch.setattr(yfl, "loader_cache_put", lambda **kwargs: None)
    monkeypatch.setattr(yfl.yf, "download", lambda *args, **kwargs: pd.DataFrame())

    with caplog.at_level(logging.WARNING, logger=yfl.__name__):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            result = yfl.DataLoader().fetch(
                ["CAE.TO", "ENB.TO"], "2026-12-22", "2026-12-22", interval="1D"
            )

    assert result == {}
    assert not any("NumPy timedelta" in str(warning.message) for warning in caught)
    summaries = [
        record.getMessage() for record in caplog.records
        if "yfinance returned no usable data" in record.getMessage()
    ]
    assert len(summaries) == 1
    assert "2 of 2 requested symbols" in summaries[0]
    assert "CAE.TO" in summaries[0]
    assert "ENB.TO" in summaries[0]
