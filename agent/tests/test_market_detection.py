"""Tests for US/CA market detection, source mapping, and code grouping.

The US/CA refactor (docs/refactor-plan.md Phase 1) reduced the data plane to
two settlement markets plus the index chain. These tests pin the surviving
surface: US/Canada/index acceptance and the fail-loud rejection of every
removed market.

Upstream's routing regressions that still touch a surviving surface are ported
here (issue #986 bare US tickers, dotted class shares, Yahoo ``^`` index
symbols); upstream cases about removed markets — A-share/HK/India/Korea/Taiwan
equities, China and global futures, FX pairs, crypto spellings — stay as
fail-loud rejections instead of market assertions.
"""

from __future__ import annotations

import pandas as pd
import pytest

from backtest.engines._market_hooks import _detect_market, code_currency
from backtest.runner import (
    _detect_source,
    _group_codes_by_market,
    _group_codes_by_source,
    _normalize_codes,
)
from src.market_data import detect_source, detect_source as detect_data_source, fetch_market_data


class TestDetectMarket:
    """Symbol pattern -> market type for the surviving markets."""

    @pytest.mark.parametrize(
        "code, expected",
        [
            # US equity — suffixed, dotted class shares, and bare tickers
            ("AAPL.US", "us_equity"),
            ("TSLA.US", "us_equity"),
            ("NVDA.US", "us_equity"),
            ("BRK.B.US", "us_equity"),
            ("BRK.A.US", "us_equity"),
            ("BF.B.US", "us_equity"),
            ("RDS.A.US", "us_equity"),
            ("WRB.B.US", "us_equity"),
            ("LEN.B.US", "us_equity"),
            ("AAPL", "us_equity"),
            ("MSFT", "us_equity"),
            ("NVDA", "us_equity"),
            ("AMZN", "us_equity"),
            ("GOOGL", "us_equity"),
            ("SPY", "us_equity"),
            ("T", "us_equity"),
            ("V", "us_equity"),
            # Canada equity (TSX / TSX Venture)
            ("TD.TO", "ca_equity"),
            ("BBD-B.TO", "ca_equity"),
            ("SHOP.TO", "ca_equity"),
            ("PNG.V", "ca_equity"),
            # Yahoo index symbols (decision D1)
            ("^SPX", "index"),
            ("^GSPC", "index"),
            ("^NDX", "index"),
            ("^VIX", "index"),
        ],
    )
    def test_known_patterns(self, code: str, expected: str) -> None:
        assert _detect_market(code) == expected

    def test_case_insensitive(self) -> None:
        assert _detect_market("aapl.us") == "us_equity"
        assert _detect_market("aapl") == "us_equity"
        assert _detect_market("td.to") == "ca_equity"
        assert _detect_market("png.v") == "ca_equity"
        assert _detect_market("brk.b.us") == "us_equity"

    @pytest.mark.parametrize(
        "code",
        [
            # A-share
            "000001.SZ", "600519.SH", "300750.SZ", "830799.BJ",
            # HK
            "0700.HK", "9988.HK", "00005.HK",
            # India / Korea
            "RELIANCE.NS", "500325.BO", "005930.KS", "247540.KQ",
            # UK
            "VOD.L", "SHEL.L",
            # Crypto
            "BTC-USDT", "BTCUSDT", "ETH/USDT", "ETHUSDC",
            # Futures
            "IF2406.CFFEX", "ES.CME", "GC=F", "RB0",
            # Forex
            "EUR/USD", "EURUSD", "XAUUSD=X",
            # Garbage / unclassifiable
            "UNKNOWN", "random-string", "12345", "123456", "@#$",
        ],
    )
    def test_removed_markets_fail_loud(self, code: str) -> None:
        # A code that matches no US/CA/index pattern is a user error now, not
        # a silent misroute to a removed market.
        with pytest.raises(ValueError):
            _detect_market(code)

    @pytest.mark.parametrize(
        "code",
        [
            "BTC-USD", "ETH-USD", "BTC/USD", "BTC-USDT", "BTCUSDT",
            "ETH/USDT", "SOL-USD", "DOGE-USD", "XAUT-USD", "PAXG-USD",
            "SHIB-USDT", "local:BTC-USD",
        ],
    )
    def test_crypto_pairs_are_not_stock_symbols(self, code: str) -> None:
        """The reported bug: BTC-USD was rejected as a malformed US ticker.

        A crypto pair must be recognized as crypto and answered with a
        message that names crypto — never "expected a US ticker". It still
        fails loud because this build has no crypto data source.
        """
        with pytest.raises(ValueError) as excinfo:
            _detect_market(code)
        message = str(excinfo.value)
        assert "Crypto symbol" in message
        assert "not a supported market" in message
        assert "expected a US ticker" not in message

    @pytest.mark.parametrize(
        "code", ["EUR/USD", "EURUSD", "GBP-USD", "XAU-USD", "JPY=X", "GC=F"]
    )
    def test_forex_metal_futures_stay_generic(self, code: str) -> None:
        # The crypto recognizer must not swallow FX/metal/futures spellings:
        # a fiat-vs-fiat pair (GBP-USD) or an unlisted metal base (XAU-USD)
        # keeps the generic format error.
        with pytest.raises(ValueError, match="Unsupported symbol format"):
            _detect_market(code)

    @pytest.mark.parametrize(
        "code", ["2330.TW", "6488.TWO", "VIC.VN", "2330.TWX", "6488.TWO.X"]
    )
    def test_removed_venue_suffixes_do_not_resolve(self, code: str) -> None:
        # Upstream added Taiwan (.TW/.TWO) and Vietnam (.VN) routing. Those
        # markets were removed here, so the spellings must not resolve to any
        # market — they fail loud instead of silently misrouting. ``.TO`` is
        # Canada and stays unaffected (see test_known_patterns).
        with pytest.raises(ValueError):
            _detect_market(code)


# ---------------------------------------------------------------------------
# Issue #986 — bare US tickers must route to the us_equity chain
# ---------------------------------------------------------------------------


class TestBareUsTickerRouting:
    """Regression suite for issue #986.

    Bare US tickers (the Shadow Account US basket, agent-generated configs)
    previously fell through to a removed-market default, walked a pruned loader
    chain, and died with NoAvailableSourceError. The catch-all ``^[A-Z]{1,5}$``
    pattern must stay the lowest-priority entry so every suffixed form keeps
    winning first.
    """

    def test_shadow_us_basket_groups_into_us_equity(self) -> None:
        basket = ["AAPL", "MSFT", "NVDA", "AMZN", "GOOGL"]
        groups = _group_codes_by_market(basket)
        assert groups == {"us_equity": basket}

    def test_bare_ticker_source_and_currency(self) -> None:
        assert _detect_source("AAPL") == "yfinance"
        assert code_currency("AAPL") == "USD"
        assert code_currency("AAPL.US") == "USD"

    def test_dotted_class_share_source_and_currency(self) -> None:
        """Dotted class shares must route to USD + yfinance, not a removed source."""
        for code in ("BRK.B.US", "BRK.A.US", "BF.B.US"):
            assert _detect_source(code) == "yfinance", code
            assert code_currency(code) == "USD", code

    def test_dotted_class_share_groups_with_other_us_equities(self) -> None:
        basket = ["BRK.B.US", "AAPL.US"]
        groups = _group_codes_by_market(basket)
        assert groups == {"us_equity": basket}

    def test_canadian_tickers_route_to_canada_and_cad(self) -> None:
        assert _detect_source("TD.TO") == "yahoo"
        assert _detect_source("PNG.V") == "yahoo"
        assert code_currency("TD.TO") == "CAD"
        assert code_currency("PNG.V") == "CAD"

    def test_index_symbols_route_to_yahoo_and_usd(self) -> None:
        for code in ("^SPX", "^GSPC", "^VIX"):
            assert _detect_market(code) == "index", code
            assert _detect_source(code) == "yahoo", code
            assert code_currency(code) == "USD", code

    def test_catch_all_is_lowest_priority(self) -> None:
        # Every suffixed / removed-market form must keep winning over the bare
        # US-ticker catch-all — here that means failing loud, never silently
        # resolving to us_equity.
        for code in (
            "600519.SH", "00700.HK", "BTC-USDT", "RELIANCE.NS", "005930.KS",
            "RB2410", "ES2503", "CLZ4", "EUR/USD",
        ):
            with pytest.raises(ValueError):
                _detect_market(code)

    def test_shadow_liquid_baskets_route_to_their_own_market(self) -> None:
        from src.shadow_account.backtester import _LIQUID_BASKETS

        expected = {"us": "us_equity", "ca": "ca_equity"}
        assert set(_LIQUID_BASKETS) == set(expected)
        for market, codes in _LIQUID_BASKETS.items():
            for code in codes:
                assert _detect_market(code) == expected[market], (
                    f"{market} basket code {code!r} detected as "
                    f"{_detect_market(code)!r}, expected {expected[market]!r}"
                )


# ---------------------------------------------------------------------------
# _detect_source (runner legacy source name)
# ---------------------------------------------------------------------------


class TestDetectSource:
    """Market type -> legacy source name."""

    @pytest.mark.parametrize(
        "code, expected_source",
        [
            ("AAPL.US", "yfinance"),
            ("BRK.B.US", "yfinance"),
            ("AAPL", "yfinance"),
            ("TD.TO", "yahoo"),
            ("PNG.V", "yahoo"),
            ("^SPX", "yahoo"),
            ("^GSPC", "yahoo"),
        ],
    )
    def test_source_mapping(self, code: str, expected_source: str) -> None:
        assert _detect_source(code) == expected_source

    @pytest.mark.parametrize("code", ["000001.SZ", "0700.HK", "BTC-USDT", "EUR/USD"])
    def test_removed_markets_have_no_source(self, code: str) -> None:
        with pytest.raises(ValueError):
            _detect_source(code)


# ---------------------------------------------------------------------------
# src.market_data data path
# ---------------------------------------------------------------------------


class TestMarketDataPath:
    """Surviving identities reach Yahoo on the agent-tool data path.

    Unknown venue suffixes must keep an explicit identity error rather than
    fall through to a default provider.
    """

    @pytest.mark.parametrize(
        "code", ["AAPL.US", "TD.TO", "PNG.V", "^SPX", "^GSPC", "local:AAPL"]
    )
    def test_surviving_symbols_detect_their_source(self, code: str) -> None:
        assert detect_data_source(code) == ("local" if code.startswith("local:") else "yahoo")

    @pytest.mark.parametrize("code", ["2330.TW", "6488.TWO", "AAPL.TWX"])
    def test_the_suffix_is_end_anchored(self, code: str) -> None:
        with pytest.raises(ValueError, match="Unsupported market identity"):
            detect_data_source(code)

    def test_fetch_market_data_reaches_yahoo_first(self) -> None:
        seen_sources: list[str] = []

        class _StubLoader:
            def fetch(self, codes, start, end, *, interval="1D"):  # noqa: ANN001
                index = pd.DatetimeIndex(pd.to_datetime(["2024-01-02"]))
                return {
                    code: pd.DataFrame(
                        {"open": [190.0], "high": [195.0], "low": [188.0], "close": [193.0], "volume": [1000.0]},
                        index=index,
                    )
                    for code in codes
                }

        def _resolver(source: str):
            seen_sources.append(source)
            return _StubLoader

        out = fetch_market_data(
            codes=["AAPL.US", "TD.TO"],
            start_date="2024-01-01",
            end_date="2024-01-03",
            source="auto",
            loader_resolver=_resolver,
        )

        assert "_unresolved" not in out
        assert all(code in out for code in ("AAPL.US", "TD.TO"))
        # A mixed US+Canada basket is resolved per market group, and both
        # groups start at the same chain head.
        assert seen_sources and set(seen_sources) == {"yahoo"}


# ---------------------------------------------------------------------------
# _group_codes_by_market / _group_codes_by_source
# ---------------------------------------------------------------------------


class TestGroupCodes:
    def test_mixed_us_ca_index(self) -> None:
        codes = ["AAPL.US", "TD.TO", "^SPX", "MSFT"]
        groups = _group_codes_by_market(codes)
        assert groups["us_equity"] == ["AAPL.US", "MSFT"]
        assert groups["ca_equity"] == ["TD.TO"]
        assert groups["index"] == ["^SPX"]

    def test_same_market(self) -> None:
        assert _group_codes_by_market(["AAPL", "MSFT"]) == {
            "us_equity": ["AAPL", "MSFT"],
        }

    def test_empty(self) -> None:
        assert _group_codes_by_market([]) == {}

    def test_group_by_source(self) -> None:
        codes = ["AAPL.US", "TD.TO"]
        groups = _group_codes_by_source(codes)
        assert groups["yfinance"] == ["AAPL.US"]
        assert groups["yahoo"] == ["TD.TO"]


# ---------------------------------------------------------------------------
# _normalize_codes
# ---------------------------------------------------------------------------


class TestNormalizeCodes:
    def test_no_source_rewrites_symbols(self) -> None:
        # Crypto slash-to-dash rewriting left with the removed markets; every
        # surviving source takes the symbol verbatim.
        codes = ["AAPL.US", "TD.TO"]
        for source in ("yahoo", "yfinance", "stooq", "tiingo", "fmp", "local"):
            assert _normalize_codes(codes, source) == codes
