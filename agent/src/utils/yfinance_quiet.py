"""Scope noisy yfinance diagnostics without hiding application logging."""

from __future__ import annotations

import logging
import warnings
from collections.abc import Iterator
from contextlib import contextmanager


@contextmanager
def quiet_yfinance_diagnostics() -> Iterator[None]:
    """Suppress yfinance's expected no-data chatter for one vendor call.

    yfinance logs every failed symbol at ERROR level and emits a NumPy
    deprecation warning from its internals. Missing bars are normal fallback
    outcomes handled by the gateway, so those vendor messages are noise.
    Other loggers and warnings remain visible, and the yfinance logger level is
    restored even when the vendor call raises.

    Yields:
        None while yfinance diagnostics are temporarily muted.
    """
    yf_logger = logging.getLogger("yfinance")
    previous_level = yf_logger.level
    yf_logger.setLevel(logging.CRITICAL + 1)
    try:
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore",
                message=r"The 'generic' unit for NumPy timedelta is deprecated",
                category=DeprecationWarning,
            )
            yield
    finally:
        yf_logger.setLevel(previous_level)
