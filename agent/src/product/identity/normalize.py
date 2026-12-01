"""Canonical symbols, exchange spellings and instrument classification.

Venue and currency inference cover the surviving settlement markets only —
US equities (``.US``) and Canadian equities (``.TO`` / ``.V``). A symbol for a
market this build no longer routes infers no venue and no currency, so the
identity gate fails closed instead of lending it a plausible-looking identity.
The canonical symbol scan recognizes the same US/CA/index shapes (plus the
crypto pair spellings the surviving resolver still serves through user
connector plugins); a removed market's equity suffix is not scanned as a
symbol at all.
"""

import re
from typing import Any


# spellings still fold because ``search_symbol`` keeps serving connector-plugin
# crypto pairs, and a query and a resolver answer must agree on one canonical
# spelling or the gate reports a contradiction.
_JOINED_CRYPTO_QUOTE_SUFFIXES = ("USDT", "USDC", "BUSD", "TUSD")


# Spot precious metals quoted in USD collide with the TUSD suffix: XPTUSD is
# XPT + USD (platinum), but stripping "TUSD" leaves the alpha base "XP" and
# folds it to XP-TUSD — a crypto pair that does not exist. XAU/XAG/XPD do not
# collide today; they are listed together because they are the same kind of
# symbol and a future suffix would collide with them the same way.
_METAL_USD_PAIR_RE = re.compile(r"^(?:XAU|XAG|XPT|XPD)USD$", re.IGNORECASE)


_JOINED_CRYPTO_RE = re.compile(
    r"(?<![A-Za-z0-9_])[A-Z]{2,15}(?:" + "|".join(_JOINED_CRYPTO_QUOTE_SUFFIXES) + r")(?![A-Za-z0-9_])",
    re.IGNORECASE,
)


_CANONICAL_SYMBOL_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:"
    # Case-SENSITIVE (the connector writes it uppercase): a case-folded
    # match turns any "…/us.reuters/…" host inside a source URL into the
    # symbol REUTERS.US and fails the answer for an unsourced figure.
    r"(?-i:US\.[A-Z][A-Z0-9&-]{0,19})|"
    # Every equity suffix the market-data layer routes (backtest.engines.
    # _market_hooks._MARKET_PATTERNS); test_market_identity_parity keeps the
    # two in step. A removed market's equity suffix is deliberately absent:
    # it is no longer a project symbol.
    r"[A-Z][A-Z0-9&.-]{0,19}\.(?:US|TO|V)|"
    r"[A-Z0-9]{2,15}(?:-|/)(?:USDT|USDC|USD|BTC|ETH)|"
    r"[A-Z]{2,15}(?:" + "|".join(_JOINED_CRYPTO_QUOTE_SUFFIXES) + r")|"
    r"\^[A-Z0-9&.\-]{1,20}|"
    r"[A-Z0-9]{2,15}=[FX]"
    r")(?![A-Za-z0-9_])",
    re.IGNORECASE,
)


def _utc_now() -> str:
    """Return an audit-friendly UTC timestamp."""
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


# Provider spellings that denote one instrument. A crypto pair may be written
# with a slash. Every one of these is a spelling, not an identity: the canonical
# spelling is what the identity state machine compares. Removed markets no
# longer get a venue or a currency here, so this block is spelling
# normalisation only.
#
# The dotted form of the connector's US listing (``US.AAPL``). Only the
# surviving US venue is rewritten; a removed market's venue prefix is no longer
# recognized, and its undotted exchange-prefixed form is left untouched rather
# than folded.
_VENUE_PREFIXES = frozenset({"US"})


_US_TICKER_RE = re.compile(r"[A-Z][A-Z0-9&-]{0,19}")


def _normalize_symbol(value: Any) -> str:
    """Normalize a symbol onto one canonical identity for exact comparison.

    Args:
        value: Any provider- or model-supplied symbol spelling.

    Returns:
        The canonical spelling — uppercased, with the connector's ``US.`` venue
        prefix rewritten as the ``.US`` suffix and a crypto pair hyphenated. A
        joined crypto pair with no separator is rewritten as the dashed form so
        every downstream check sees one identity. Text that is not a symbol is
        returned uppercased and otherwise untouched: a removed market's suffix
        or FX notation is preserved verbatim (no ``<code>.<venue>`` fold onto a
        surviving suffix) so it can never compare equal to a surviving identity.
    """
    # The slash is rewritten to the dashed crypto-pair spelling before the
    # joined-pair fold below. FX notation is deliberately NOT canonicalized:
    # forex is a removed market, so ``EUR/USD`` and ``EURUSD`` keep their
    # spelling and infer no venue or currency.
    raw = str(value or "").strip().upper()
    symbol = raw.replace("/", "-")
    if not symbol:
        return ""

    base, dot, suffix = symbol.rpartition(".")
    if not dot:
        # No separator at all: rewrite a joined crypto pair
        # as the dashed form so the dash/slash branch and the canonical
        # regex both match. The base must be all-alpha so a numeric prefix
        # cannot collide with another numeric-code branch downstream.
        joined = _JOINED_CRYPTO_RE.fullmatch(symbol)
        if joined and not _METAL_USD_PAIR_RE.fullmatch(symbol):
            for quote in _JOINED_CRYPTO_QUOTE_SUFFIXES:
                if symbol.endswith(quote) and len(symbol) > len(quote):
                    base_part = symbol[: -len(quote)]
                    if base_part.isalpha():
                        return f"{base_part}-{quote}"
        return symbol
    # Venue-prefixed US listing (connector format: US.AAPL): rewrite to the
    # canonical suffix spelling so identity matching agrees with the
    # market-data chain (AAPL.US) that get_market_data uses. Prefixes for the
    # removed markets are not rewritten — no venue is inferred for them, and
    # folding one into a suffix would invent an identity the build cannot price.
    if base in _VENUE_PREFIXES and suffix and _US_TICKER_RE.fullmatch(suffix):
        return f"{suffix}.US"
    return f"{base}.{suffix}"


def _query_key(value: Any) -> str:
    """Normalize resolver queries into stable state-machine keys."""
    return " ".join(str(value or "").casefold().split())


def _scan_symbols(text: str) -> set[str]:
    """Return the canonical symbols written anywhere in a blob of text."""
    return {
        _normalize_symbol(match.group(0))
        for match in _CANONICAL_SYMBOL_RE.finditer(text or "")
    }


def _infer_venue(symbol: str) -> str | None:
    """Infer a coarse venue from a project symbol.

    Only the surviving settlement markets are known: US equities and the two
    Canadian venues. Anything else — a removed market's suffix, a futures or
    forex notation, or a bare code — returns ``None`` so the caller fails
    closed rather than inventing a venue.
    """
    upper = _normalize_symbol(symbol)
    suffixes = {
        ".US": "us",
        ".TO": "toronto",
        ".V": "tsx_venture",
    }
    for suffix, venue in suffixes.items():
        if upper.endswith(suffix):
            return venue
    return None


def _infer_currency(symbol: str) -> str | None:
    """Infer quote currency without performing an implicit conversion.

    Only the surviving settlement markets are known: US equities settle in USD
    and Canadian listings in CAD. Anything else returns ``None``.
    """
    upper = _normalize_symbol(symbol)
    suffixes = {
        ".US": "USD",
        ".TO": "CAD",
        ".V": "CAD",
    }
    for suffix, currency in suffixes.items():
        if upper.endswith(suffix):
            return currency
    return None


def _infer_instrument_type(symbol: str, candidate_type: Any = None) -> str:
    """Normalize provider types into the identity contract.

    Only a provider-declared type is trusted. A bare symbol shape infers
    nothing beyond an index (``^``) and a listed security: crypto, forex and
    futures are removed markets, so their notations no longer earn an
    instrument type from their spelling. The surviving resolver may still
    *return* such an instrument through a user connector plugin, and its
    declared type is honoured here.
    """
    raw = str(candidate_type or "").strip().casefold()
    if raw == "cfd":
        return "cfd"
    if "fund" in raw or "etf" in raw or "trust" in raw:
        return "fund"
    if "crypto" in raw:
        return "crypto"
    if "future" in raw:
        return "future"
    if "option" in raw:
        return "option"
    if "forex" in raw or raw == "currency":
        return "forex"
    if "index" in raw:
        return "index"
    upper = _normalize_symbol(symbol)
    if upper.startswith("^"):
        return "index"
    return "listed_security"
