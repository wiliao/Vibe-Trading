"""Read-only symbol-search tool: resolve a name/ticker to symbols + market.

Backed by the selected Binance connector for exact crypto pairs plus frozen,
IP-throttled public-API clients so the agent never hits a provider un-throttled
and never re-implements transport plumbing:

* The active Binance profile resolves exact spot-pair spellings against its
  exchange market catalog. It does not guess asset names from prose.

* :mod:`backtest.loaders.eastmoney_client` — Eastmoney's free suggest endpoint
  matches U.S. (``.US``) listings, each carrying a fully-qualified ``secid``
  already in ``<market>.<code>`` form.
* :mod:`backtest.loaders.yahoo_client` — Yahoo's v1 search endpoint matches
  US / Canada tickers and company names (plus crypto and indices).
* :mod:`backtest.loaders.sec_edgar_client` — the SEC company-tickers table
  enriches a resolved U.S. equity ticker with its zero-padded CIK.

The tool fans out across these sources, normalizes every hit into one compact
candidate row in the project's symbol convention, de-duplicates by symbol, and
caps the payload. A single failing source never aborts the others; its error is
recorded under ``sources`` and the surviving candidates still return.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Optional

from backtest.loaders import eastmoney_client, sec_edgar_client, yahoo_client
from src.data_gateway.reads import public_data_read
from src.agent.tools import BaseTool

logger = logging.getLogger(__name__)

# Eastmoney's free, no-auth suggest endpoint (the same one the quote site calls)
# returns multi-market candidates under ``QuotationCodeTable.Data`` with a
# ready-made ``QuoteID`` secid. Requests route through the frozen, throttled
# Eastmoney client; this is just the documented endpoint URL + query shape.
_EASTMONEY_SUGGEST_URL = "https://searchapi.eastmoney.com/api/suggest/get"

# Canadian equity suffixes (TSX ``.TO`` / TSX Venture ``.V``). Eastmoney has NO
# Canada coverage: querying it with a Canadian ticker returns a non-JSON body
# (``Expecting value: line 1 column 1 (char 0)``) instead of a clean empty
# result. We fail fast — skip the endpoint entirely — for these queries, and
# drop US OTC aliases (e.g. ``BYAGF.US`` for ``BYN.V``) so the grounding
# ledger never sees one company under two venues (identity_conflict).
#
# The pattern matches a LEADING Canadian ticker, optionally followed by free
# text — the model commonly searches "BTO.TO B2Gold" or "SGML.V Sigma Lithium
# Vancouver", not just a bare "BTO.TO". ``.TO``/``.V`` are exclusively
# Canadian suffixes, so a leading one is unambiguous and Eastmoney can never
# serve it. Bare names with no suffix (e.g. "BTO", "B2Gold BTO") carry no
# venue signal and may be legit non-Canadian lookups, so they are deliberately
# left to the normal fan-out.
_CANADIAN_SYMBOL_RE = re.compile(r"^[A-Z0-9&.\-]+\.(?:TO|V)\b", re.IGNORECASE)

# The project's venue suffix for U.S. listings (``AAPL.US``, ``BRK.B.US``).
# That spelling is OURS, not the search providers': Yahoo serves US tickers
# bare and Eastmoney takes the bare code as its suggest input, so both answer
# ``SPCX.US`` with zero rows — a live listing would read as "not listed" (the
# warning this rewrite exists to kill). Canadian suffixes need no rewrite:
# ``TD.TO`` *is* Yahoo's native spelling and matches as given.
_US_SUFFIX = ".US"

# Explicit exchange-pair spellings are not equity/name searches. Restrict the
# quote leg to assets used by the crypto connectors so an equity such as
# ``BRK-B`` is never misclassified as a pair. The full set is split into
# two tiers:
#
#   * Stablecoin quotes (FDUSD / USDT / USDC / BUSD / TUSD) are unambiguous -
#     a stablecoin-quoted pair cannot be confused with anything outside
#     crypto. These are accepted on any alphanumeric base.
#   * ``USD`` is ambiguous: a ``BTC-USD`` is a real Coinbase crypto pair, but
#     ``XAU-USD`` is spot gold and ``EUR-USD`` / ``GBP-USD`` are currency
#     pairs this build does not serve. Restrict ``USD`` to a whitelist of
#     well-known crypto bases (anything that's actually tradable on Binance/OKX
#     spot, plus the stablecoin-gold tokens XAUT/PAXG that ARE crypto). A pair
#     string off the whitelist is not a crypto pair, and it no longer gets a
#     fallback FX reading either: forex is a removed market, so it is simply
#     not canonicalized.
_STABLECOIN_QUOTES = ("FDUSD", "USDT", "USDC", "BUSD", "TUSD")
_CRYPTO_QUOTE_ASSETS = _STABLECOIN_QUOTES + ("BTC", "ETH", "BNB", "USD")
# Bases that may pair with ``USD`` and still count as a crypto pair. Every
# entry here is listed on Binance spot or OKX spot; ``XAU``, ``EUR``, etc.
# are deliberately excluded.
_CRYPTO_USD_BASES = frozenset(
    {
        "BTC", "ETH", "BNB", "SOL", "ADA", "XRP", "DOGE", "TRX", "DOT",
        "MATIC", "AVAX", "LINK", "LTC", "BCH", "ETC", "XLM", "ATOM",
        "FIL", "APT", "NEAR", "ALGO", "SAND", "MANA", "AXS", "XAUT",
        "PAXG",
    }
)

_CRYPTO_PAIR_RE = re.compile(
    rf"^([A-Z0-9]{{2,15}})[-/]({'|'.join(_CRYPTO_QUOTE_ASSETS)})$",
    re.IGNORECASE,
)

# Eastmoney market-number -> our symbol suffix. Anything else is left unmapped
# (those candidates are skipped rather than emitted with a wrong suffix).
_EASTMONEY_SUFFIX_BY_MARKET: Dict[str, str] = {
    "105": "US",  # NASDAQ
    "106": "US",  # NYSE
    "107": "US",  # AMEX
}

# Coarse market label for the candidate row, keyed by symbol suffix. Every
# market the data layer routes has a row, so none is labelled "global";
# test_market_identity_parity derives that list from the backtest's table.
_MARKET_BY_SUFFIX: Dict[str, str] = {
    "US": "us",
    "TO": "ca",
    "V": "ca",
}

# Quote types Yahoo lists under a plain US ticker (``QQQ``, ``SPY``, ``VFIAX``).
# The data layer already treats a bare ticker as ``us_equity``; only the
# resolver used to disagree, which is what #2084 reported.
_US_LISTED_QUOTE_TYPES = frozenset({"EQUITY", "ETF", "MUTUALFUND"})

# Yahoo exchange codes for US venues. Used only to keep a bare symbol that
# belongs to a non-US venue on its native form; an empty exchange is treated as
# US because Yahoo suffixes every non-US listing it lists.
_US_YAHOO_EXCHANGES = frozenset(
    {
        "NMS",  # Nasdaq Global Select
        "NGM",  # Nasdaq Global Market
        "NCM",  # Nasdaq Capital Market
        "NAS",  # Nasdaq (unspecified tier)
        "NYQ",  # NYSE
        "NYE",  # NYSE (older payload spelling)
        "PCX",  # NYSE Arca (most ETFs)
        "ASE",  # NYSE American
        "BTS",  # Cboe BZX
        "OQX",  # OTCQX
        "OQB",  # OTCQB
        "OBB",  # OTC Bulletin Board
        "PNK",  # Pink Sheets
        "OTC",  # OTC (unspecified tier)
    }
)

# Hard caps so a broad query cannot bloat the envelope.
_MAX_LIMIT = 25
_DEFAULT_LIMIT = 10
# Per-source fan-out ceiling before de-dup/merge keeps each provider bounded.
_PER_SOURCE_CAP = 25

# Sentinel for "no U.S. candidate, SEC was not consulted" so the caller can omit
# the ``sec_edgar`` source entry entirely.
_NO_US = "__no_us__"

# A source that cannot serve a given query shape reports this prefix instead of
# an error string. The distinction is load-bearing, not cosmetic: the grounding
# ledger concludes "this entity does not exist" only when every source that
# could answer did answer, so a source recorded as failed turns a legitimate
# "not listed" into a blocking ``invalidated`` identity. Both skip reasons below
# share this one prefix — two spellings for one concept is exactly how that
# cross-module contract breaks silently.
_SKIPPED = "skipped: "


class SymbolSearchTool(BaseTool):
    """Resolve a company name or ticker fragment to candidate symbols."""

    name = "search_symbol"
    description = (
        "Resolve a company name or ticker fragment to candidate trading symbols "
        "with their market, in the project's symbol convention (U.S. AAPL.US, "
        "Canada TD.TO/PNG.V, plus crypto/index from Yahoo). Exact crypto "
        "pairs are checked against the active Binance profile; other queries "
        "search Eastmoney (US names and tickers) and Yahoo, and for U.S. "
        "equities the SEC CIK is attached. A U.S. ticker query may carry or "
        "omit the .US suffix (SPCX.US and SPCX search identically). Use this "
        "to turn an ambiguous name into a concrete symbol before calling "
        "get_market_data or "
        'get_sec_filings. Example: search_symbol(query="apple", limit=5).'
    )
    parameters = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": (
                    "Free-text company name or ticker fragment to resolve, e.g. "
                    "'apple', 'shopify', 'AAPL', 'TD' — U.S. and Canadian listings only."
                ),
            },
            "refresh": {
                "type": "boolean",
                "description": "Use the gateway-backed resolver instead of reusing a settled session identity; use for listing/issuer verification or additional metadata. Normal gateway cache/freshness policy still applies.",
                "default": False,
            },
            "limit": {
                "type": "integer",
                "description": (
                    f"Maximum number of merged candidates to return "
                    f"(1-{_MAX_LIMIT}). Defaults to {_DEFAULT_LIMIT}."
                ),
                "default": _DEFAULT_LIMIT,
            },
        },
        "required": ["query"],
    }
    repeatable = True
    reuse_session_identity = True

    @public_data_read()
    def execute(self, **kwargs: Any) -> str:
        """Fan out across providers and return a merged candidate envelope.

        Args:
            **kwargs: ``query`` (str, required free-text name/ticker) and
                ``limit`` (int, optional; clamped to ``1.._MAX_LIMIT``).

        Returns:
            A JSON envelope string. On success:
            ``{"ok": true, "market": "multi", "source": "symbol_search",
            "data": {"query": str, "count": int, "candidates": [...],
            "sources": {<name>: "ok"|<error>}}}``. On failure (only when the
            query itself is invalid):
            ``{"ok": false, "error": str}``.
        """
        query = str(kwargs.get("query") or "").strip()
        if not query:
            return _error("'query' is required and must be a non-empty string")

        limit = _clamp_limit(kwargs.get("limit", _DEFAULT_LIMIT))
        # .US is our venue suffix, not a Yahoo/Eastmoney search spelling.
        # Keep the asserted identity in the result, and require an observed
        # exact match after converting the provider query (never invent a hit).
        explicit_us = query.upper() if re.fullmatch(r"[A-Z][A-Z0-9&.\-]{0,19}\.US", query, re.I) else None
        provider_query = explicit_us[:-3].replace(".", "-") if explicit_us else query

        # Search providers match Yahoo-native spellings, so a U.S. ticker
        # query arrives here without the project's ``.US`` venue suffix; the
        # envelope keeps echoing the caller's original query.
        search_query = _search_query(query)

        candidates: List[Dict[str, Any]] = []
        sources: Dict[str, str] = {}

        crypto_pair = _canonical_crypto_pair(query)
        connector_hits, connector_source, connector_status = (
            _search_selected_connector(search_query, limit)
        )
        if connector_source is not None and connector_status is not None:
            sources[connector_source] = connector_status
            candidates.extend(connector_hits)
        if connector_source == "mt5":
            # Broker-native identities must never be substituted by web search.
            return json.dumps({
                "ok": True, "market": "multi", "source": "symbol_search",
                "data": {"query": query, "count": len(connector_hits[:limit]),
                         "candidates": connector_hits[:limit], "sources": sources},
            }, ensure_ascii=False)
        # Eastmoney spells class shares with an underscore (``BRK_B``) while
        # Yahoo and the project convention use a hyphen (``BRK-B``).
        em_query = search_query.replace("-", "_") if explicit_us else search_query
        em_hits, sources["eastmoney"] = _search_eastmoney(em_query)
        candidates.extend(em_hits)

        yh_hits, sources["yahoo"] = _search_yahoo(search_query)
        candidates.extend(yh_hits)

        if crypto_pair is not None:
            # A pair query is an exact instrument assertion. Near-string Yahoo
            # hits such as AETHUSDT-USD are different assets and must not enter
            # the identity ledger as rival candidates (#1234).
            candidates = [
                candidate
                for candidate in candidates
                if _canonical_crypto_pair(str(candidate.get("symbol") or ""))
                == crypto_pair
            ]
        elif query.strip().upper().endswith("=F"):
            # Yahoo's continuous-front-month futures notation is likewise an
            # exact assertion: ``GC=F`` is gold futures, and a near-string hit
            # is a different contract.
            candidates = [
                candidate
                for candidate in candidates
                if str(candidate.get("symbol") or "").strip().upper()
                == query.strip().upper()
            ]

        # Canada fail-fast: a Canadian ticker must resolve to the Canadian venue
        # only. Yahoo also returns the US OTC alias of the same company (e.g.
        # ``BYN.V`` -> ``BYAGF.US``), which would make the grounding ledger see
        # two venues for one entity and reject every downstream call with
        # ``identity_conflict``. Keep only ``.TO``/``.V`` candidates here.
        if _is_canadian_symbol(query):
            candidates = [
                c
                for c in candidates
                if _is_canadian_symbol(str(c.get("symbol") or ""))
            ]

        if explicit_us is not None:
            spellings = {explicit_us, f"{provider_query}.US"}
            candidates = [
                {**candidate, "symbol": explicit_us} for candidate in candidates
                if str(candidate.get("symbol") or "").upper() in spellings
            ]

        merged = _merge_candidates(candidates)
        merged, sources["sec_edgar"] = _enrich_us_cik(merged)
        if sources["sec_edgar"] == _NO_US:
            del sources["sec_edgar"]
        merged = merged[:limit]

        return json.dumps(
            {
                "ok": True,
                "market": "multi",
                "source": "symbol_search",
                "data": {
                    "query": query,
                    "count": len(merged),
                    "candidates": merged,
                    "sources": sources,
                },
            },
            ensure_ascii=False,
        )


def _clamp_limit(value: Any) -> int:
    """Coerce a requested count into the supported ``1.._MAX_LIMIT`` range."""
    try:
        n = int(value)
    except (TypeError, ValueError, OverflowError):
        return _DEFAULT_LIMIT
    return max(1, min(n, _MAX_LIMIT))


def _search_query(query: str) -> str:
    """Rewrite a query into the spelling the search providers can match.

    Args:
        query: The caller's free-text query, in project convention.

    Returns:
        ``query`` unchanged, except that a query whose first token ends in
        the project's U.S. venue suffix (``SPCX.US``, ``BRK.B.US``) drops it
        (``SPCX``, ``BRK.B``): both providers index US listings under the
        bare ticker and answer the suffixed spelling with zero rows, which a
        caller deciding whether an entity exists would read as "not listed".
        The candidates those searches return carry the project convention
        back on their own (``_from_yahoo_symbol`` re-appends ``.US``), so
        only the lookup spelling changes, never the reported symbols.
    """
    text = (query or "").strip()
    head, sep, tail = text.partition(" ")
    if head.upper().endswith(_US_SUFFIX) and len(head) > len(_US_SUFFIX):
        # Same translation the data layer applies to a whole symbol: drop
        # the venue suffix and fold class-share dots to hyphens (``BRK.B.US``
        # -> ``BRK-B``), which is also what the SEC CIK table keys on.
        head = head[: -len(_US_SUFFIX)].replace(".", "-")
        return f"{head}{sep}{tail}".strip()
    return query


def _is_canadian_symbol(text: str) -> bool:
    """Whether *text* is a Canadian ticker (TSX ``.TO`` / TSXV ``.V``).

    Used for fail-fast routing: Canadian symbols are served by Yahoo only, so
    Eastmoney is skipped and US OTC aliases are filtered from the result set.

    Args:
        text: A symbol or free-text query to test.

    Returns:
        ``True`` when the text starts with a Canadian-suffixed ticker
        (``BTO.TO``, ``BTO.TO B2Gold``, ``SGML.V Sigma Lithium``, ...).
    """
    return bool(_CANADIAN_SYMBOL_RE.match((text or "").strip()))


def _canonical_crypto_pair(value: str) -> str | None:
    """Return an explicit crypto pair in canonical ``BASE-QUOTE`` form.

    A ``BASE-QUOTE`` string is a crypto pair only when its base is in the
    appropriate whitelist — there is no other reading. Stablecoin quotes
    (``USDT``/``USDC``/``BUSD``/``TUSD``/``FDUSD``) accept any alphanumeric
    base because no real-world asset except crypto ones trades quoted in
    stablecoins. The ``USD`` quote is gated on :data:`_CRYPTO_USD_BASES` so a
    bare ``XAUUSD`` / ``EURUSD`` / ``GBPUSD`` query is not auto-locked onto a
    tokenized-gold row. Forex is a removed market, so a non-whitelisted pair
    gets no FX fallback here — it is simply not canonicalized.

    Returns ``"BASE-QUOTE"`` for an accepted pair, ``None`` otherwise.
    """
    clean = str(value or "").strip().upper()
    matched = _CRYPTO_PAIR_RE.fullmatch(clean)
    if matched:
        base, quote = matched.group(1), matched.group(2)
        if quote == "USD" and base not in _CRYPTO_USD_BASES:
            return None
        return f"{base}-{quote}"
    if clean.isalnum():
        for quote in _CRYPTO_QUOTE_ASSETS:
            if clean.endswith(quote) and len(clean) > len(quote) + 1:
                base = clean[: -len(quote)]
                # A non-whitelisted USD base only rules out THIS quote asset,
                # so it must `continue` and let a longer quote (USDT/USDC)
                # still match — returning here would strand a longer-quoted
                # pair.
                if quote == "USD" and base not in _CRYPTO_USD_BASES:
                    continue
                return f"{base}-{quote}"
    return None


def _search_selected_connector(
    query: str,
    limit: int,
) -> tuple[List[Dict[str, Any]], str | None, str | None]:
    """Resolve an explicit pair against the active crypto connector, if supported."""
    crypto_pair = _canonical_crypto_pair(query)
    # Lazy imports keep the generic symbol tool usable when optional connector
    # dependencies are absent and avoid loading broker configuration at import.
    from src.trading import profiles as trading_profiles
    from src.trading import service as trading_service

    try:
        profile_id = trading_profiles.load_selected_profile_id()
        profile = trading_profiles.profile_by_id(profile_id)
    except (OSError, ValueError) as exc:
        logger.debug("selected connector lookup failed for %r: %s", query, exc)
        return [], None, None

    if profile.connector == "binance" and crypto_pair is None:
        return [], None, None
    if profile.connector not in {"binance", "mt5"}:
        return [], None, None

    source = profile.connector
    try:
        payload = trading_service.search_instruments(
            query,
            profile.id,
            limit=limit,
        )
    except Exception as exc:  # noqa: BLE001 - one search source is non-fatal
        logger.debug("%s instrument search failed (%s)", source, type(exc).__name__)
        message = "connector search failed" if source == "mt5" else f"connector search failed: {exc}"
        return [], source, message

    if not isinstance(payload, dict) or str(payload.get("status")).casefold() != "ok":
        message = (
            str(payload.get("error") or payload.get("message") or "unknown error")
            if isinstance(payload, dict)
            else "invalid response"
        )
        return [], source, f"connector search failed: {message}"

    rows = payload.get("instruments")
    rows = rows if isinstance(rows, list) else []
    candidates: List[Dict[str, Any]] = []
    if profile.connector == "mt5":
        # Broker-native identities keep their own spelling: only the row whose
        # native symbol matches the query is returned. The broker's venue
        # suffix (``.FX``), when present, is not part of the instrument, so it
        # is ignored for the comparison only.
        requested = query.strip().upper()
        for row in rows:
            if not isinstance(row, dict):
                continue
            native_symbol = str(
                row.get("native_symbol") or row.get("symbol") or ""
            ).strip()
            resolved = native_symbol.upper()
            if resolved.endswith(".FX"):
                resolved = resolved[:-3]
            if resolved != requested:
                continue
            candidates.append(
                {
                    "symbol": native_symbol,
                    "name": str(row.get("name") or native_symbol).strip() or None,
                    "market": str(row.get("market") or "mt5"),
                    "type": str(row.get("type") or "cfd"),
                    "exchange": str(row.get("exchange") or row.get("venue") or "MT5"),
                    "venue": str(row.get("venue") or row.get("exchange") or "MT5"),
                    "source": source,
                    "profile_id": profile.id,
                    "native_symbol": native_symbol,
                }
            )
        if len({candidate["native_symbol"] for candidate in candidates}) > 1:
            return [], source, "ambiguous broker symbol; specify an exact native symbol"
        return candidates, source, "ok"

    for row in rows:
        if not isinstance(row, dict):
            continue
        symbol = _canonical_crypto_pair(str(row.get("symbol") or ""))
        if symbol is None:
            continue
        candidates.append(
            {
                "symbol": symbol,
                "name": str(row.get("name") or row.get("native_symbol") or "").strip()
                or None,
                "market": "crypto",
                "type": str(row.get("type") or "cryptocurrency"),
                "exchange": str(row.get("exchange") or source).upper(),
                "source": source,
                "profile_id": profile.id,
            }
        )
    return candidates, source, "ok"


def _is_ticker_name_query(query: str) -> bool:
    """Whether *query* is a bare all-caps ticker followed by a name hint.

    Yahoo's search endpoint answers this shape ("XOM ExxonMobil") with zero
    quotes, so the Yahoo path skips it rather than letting a caller deciding
    whether an entity exists read the empty result as "not listed". Unlike the
    Canadian fail-fast, Eastmoney is NOT skipped for this shape — it can serve
    multi-token queries — so this helper is only consulted on the Yahoo path.

    The first token must be bare all-caps (``[A-Z0-9&]{1,6}``); the absence of
    a dot/hyphen excludes suffixed tickers (``BTO.TO``, ``BRK.B``) and
    mixed-case name tokens.

    Args:
        query: Free-text name or ticker fragment.

    Returns:
        ``True`` when the query has at least two tokens and starts with a
        bare all-caps ticker-like token.
    """
    tokens = (query or "").strip().split()
    return len(tokens) >= 2 and bool(re.fullmatch(r"[A-Z0-9&]{1,6}", tokens[0]))


def _search_eastmoney(query: str) -> tuple[List[Dict[str, Any]], str]:
    """Query Eastmoney's suggest endpoint and normalize the candidates.

    Fails fast for Canadian (``.TO``/``.V``) queries: Eastmoney has no Canada
    coverage and its suggest endpoint returns a non-JSON body for those,
    so the endpoint is skipped instead of raising a parse error.

    Args:
        query: Free-text name or ticker fragment.

    Returns:
        ``(candidates, status)`` where ``status`` is ``"ok"`` on success or a
        short error string when the source failed (candidates is then empty).
    """
    if _canonical_crypto_pair(query) is not None:
        return [], f"{_SKIPPED}eastmoney has no crypto exchange-pair coverage"
    if _is_canadian_symbol(query):
        logger.info(
            "eastmoney skipped for Canadian symbol %r (no Canada coverage)",
            query,
        )
        return [], f"{_SKIPPED}eastmoney has no Canada coverage"
    try:
        payload = eastmoney_client.get_json(
            _EASTMONEY_SUGGEST_URL,
            params={"input": query, "type": "14", "count": str(_PER_SOURCE_CAP)},
        )
    except Exception as exc:  # noqa: BLE001 - one source failing is non-fatal
        # Deliberately debug-level, not warning: Eastmoney has no coverage for
        # many queries the fan-out legitimately tries (Canadian names, crypto)
        # and returns a non-JSON body for them. That is expected and benign —
        # the status string below still flows to the tool result so nothing is
        # hidden, it just no longer spams the terminal.
        logger.debug("eastmoney suggest failed for %r: %s", query, exc)
        return [], f"eastmoney search failed: {exc}"

    rows = _eastmoney_data_rows(payload)
    candidates = [c for c in (_eastmoney_candidate(r) for r in rows) if c is not None]
    return candidates, "ok"


def _eastmoney_data_rows(payload: Any) -> List[Dict[str, Any]]:
    """Extract the ``QuotationCodeTable.Data`` rows from a suggest payload."""
    if not isinstance(payload, dict):
        return []
    table = payload.get("QuotationCodeTable")
    if not isinstance(table, dict):
        return []
    data = table.get("Data")
    if not isinstance(data, list):
        return []
    return [row for row in data if isinstance(row, dict)]


def _eastmoney_candidate(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Map one Eastmoney suggest row to a normalized candidate, or ``None``.

    Eastmoney rows carry ``QuoteID`` (``<market>.<code>``), ``Code``, ``Name``,
    ``MktNum`` and ``SecurityTypeName``. A row whose market we cannot map to a
    project suffix is dropped rather than emitted with a wrong symbol.

    Args:
        row: One ``QuotationCodeTable.Data`` element.

    Returns:
        A candidate dict, or ``None`` when the row is unusable.
    """
    quote_id = row.get("QuoteID")
    market = ""
    code = str(row.get("Code") or "").strip()
    if isinstance(quote_id, str) and "." in quote_id:
        market, _, qid_code = quote_id.partition(".")
        if _EASTMONEY_SUFFIX_BY_MARKET.get(market) == "US" and code and code.upper() != qid_code.strip().upper():
            return None
        code = code or qid_code.strip()
    else:
        market = str(row.get("MktNum") or "").strip()
    suffix = _EASTMONEY_SUFFIX_BY_MARKET.get(market)
    if not suffix or not code:
        return None
    symbol = _format_symbol(code, suffix)
    if symbol is None:
        return None
    name = str(row.get("Name") or "").strip() or None
    sec_type = str(row.get("SecurityTypeName") or "").strip() or None
    return {
        "symbol": symbol,
        "name": name,
        "market": _MARKET_BY_SUFFIX.get(suffix, suffix.lower()),
        "type": sec_type,
        "source": "eastmoney",
    }


def _format_symbol(code: str, suffix: str) -> Optional[str]:
    """Render a bare code + suffix into the project symbol convention.

    Args:
        code: Bare instrument code (e.g. ``"AAPL"``, ``"BRK.B"``).
        suffix: Exchange suffix, e.g. ``"US"``, ``"TO"``, ``"V"``.

    Returns:
        The formatted symbol (``"AAPL.US"``, ``"SHOP.TO"``, ``"BRK.B.US"``),
        or ``None`` when the code is empty.
    """
    code = code.strip().upper()
    if not code:
        return None
    if suffix == "US":
        code = code.replace("_", "-")  # Eastmoney BRK_B and Yahoo BRK-B name one listing.
    return f"{code}.{suffix}"


def _search_yahoo(query: str) -> tuple[List[Dict[str, Any]], str]:
    """Query Yahoo's search endpoint and normalize the quote candidates.

    Args:
        query: Free-text name or ticker fragment.

    Returns:
        ``(candidates, status)`` where ``status`` is ``"ok"`` on success, a
        ``"skipped: ..."`` marker when the source cannot serve this query shape,
        or a short error string when the source failed (candidates is then
        empty).
    """
    if not query.isascii():
        # Yahoo's search endpoint answers any non-ASCII query with HTTP 400
        # (verified against both query1 and query2 hosts), so calling it spends
        # a request to manufacture a source failure. That failure is not
        # cosmetic: a caller deciding whether an entity exists counts clean
        # sources, and an unsupported query shape must not read as an outage.
        return [], f"{_SKIPPED}non-ASCII query is not supported by this source"
    try:
        quotes = yahoo_client.search(query)
    except Exception as exc:  # noqa: BLE001 - one source failing is non-fatal
        logger.warning("yahoo search failed for %r: %s", query, exc)
        return [], f"yahoo search failed: {exc}"

    if not quotes and _is_ticker_name_query(query):
        # Mirror the non-ASCII guard above: Yahoo answers a multi-token
        # ticker+name query ("XOM ExxonMobil") with zero quotes, which a
        # caller deciding whether an entity exists would otherwise read as
        # "not listed". An unsupported query shape must not read as an outage.
        return [], f"{_SKIPPED}ticker+name query is not supported by this source"

    candidates: List[Dict[str, Any]] = []
    for quote in quotes[:_PER_SOURCE_CAP]:
        candidate = _yahoo_candidate(quote)
        if candidate is not None:
            candidates.append(candidate)
    return candidates, "ok"


def _yahoo_candidate(quote: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Map one Yahoo search quote to a normalized candidate, or ``None``.

    Yahoo carries US tickers bare and Canadian listings with ``.TO`` / ``.V``
    suffixes. We translate those into the project convention (``AAPL.US`` /
    ``TD.TO`` / ``PNG.V``) and leave other instruments (crypto, indices) on
    their native Yahoo symbol.

    Args:
        quote: One element of Yahoo search's ``quotes`` list.

    Returns:
        A candidate dict, or ``None`` when the quote has no symbol.
    """
    raw_symbol = str(quote.get("symbol") or "").strip()
    if not raw_symbol:
        return None
    symbol, market = _from_yahoo_symbol(raw_symbol, quote)
    name = (
        str(quote.get("shortname") or quote.get("longname") or "").strip() or None
    )
    return {
        "symbol": symbol,
        "name": name,
        "market": market,
        "type": str(quote.get("quoteType") or "").strip().lower() or None,
        "exchange": str(quote.get("exchange") or "").strip() or None,
        "source": "yahoo",
    }


def _from_yahoo_symbol(raw_symbol: str, quote: Dict[str, Any]) -> tuple[str, str]:
    """Translate a Yahoo symbol into the project convention + market label.

    Args:
        raw_symbol: The Yahoo-side symbol (e.g. ``AAPL``, ``TD.TO``,
            ``PNG.V``, or a crypto pair).
        quote: The full Yahoo quote, used to distinguish a bare US equity from a
            crypto/index instrument via ``quoteType``.

    Returns:
        ``(symbol, market)`` in the project convention.
    """
    upper = raw_symbol.upper()
    suffix = upper.rsplit(".", 1)[-1] if "." in upper else ""
    if suffix in _MARKET_BY_SUFFIX:
        return upper, _MARKET_BY_SUFFIX[suffix]
    quote_type = str(quote.get("quoteType") or "").strip().upper()
    if raw_symbol.startswith("^"):
        return raw_symbol, "index"
    exchange = str(quote.get("exchange") or "").strip().upper()
    if (
        quote_type in _US_LISTED_QUOTE_TYPES
        and "." not in raw_symbol
        and (not exchange or exchange in _US_YAHOO_EXCHANGES)
    ):
        # ETFs and mutual funds are US listings just like equities: Yahoo
        # carries them bare (``QQQ``, ``SPY``), and the fetch layer already
        # routes a bare ticker as ``us_equity``. Leaving them on Yahoo's
        # native symbol with market ``global`` split the two layers — the
        # resolver locked ``QQQ`` while ``get_market_data`` demands
        # ``QQQ.US``, so every ETF question ended degraded (#2084).
        return f"{upper}.US", "us"
    # Crypto, currency and off-venue listings: keep Yahoo's native symbol.
    # Currency (``XXXYYY=X``) is a removed market, so its spelling is left
    # exactly as Yahoo served it — no FX canonicalization.
    return raw_symbol, "global"


def _merge_candidates(candidates: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """De-duplicate candidates by symbol, preserving first-seen order.

    When two sources resolve the same symbol the first hit wins and the second
    source name is appended to a ``also_from`` list so provenance is not lost.

    Args:
        candidates: Raw candidates from every source, in fan-out order.

    Returns:
        A de-duplicated candidate list (immutable inputs are copied, not mutated).
    """
    by_symbol: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    for candidate in candidates:
        symbol = candidate.get("symbol")
        if not symbol:
            continue
        if symbol not in by_symbol:
            by_symbol[symbol] = dict(candidate)
            order.append(symbol)
            continue
        existing = by_symbol[symbol]
        other = candidate.get("source")
        if other and other != existing.get("source"):
            also = list(existing.get("also_from") or [])
            if other not in also:
                also.append(other)
            merged = dict(existing)
            merged["also_from"] = also
            # Backfill a missing name from the duplicate hit.
            if not merged.get("name") and candidate.get("name"):
                merged["name"] = candidate["name"]
            by_symbol[symbol] = merged
    return [by_symbol[sym] for sym in order]


def _enrich_us_cik(
    candidates: List[Dict[str, Any]],
) -> tuple[List[Dict[str, Any]], str]:
    """Return new candidates with a SEC CIK attached to U.S.-equity rows.

    Only ``.US`` equity symbols are looked up; the SEC table maps bare tickers
    to a zero-padded 10-digit CIK. A lookup failure stops further lookups and is
    reported via the status; resolved CIKs found before it still apply.

    Args:
        candidates: Merged candidate rows (left unmodified).

    Returns:
        ``(new_candidates, status)`` where ``status`` is :data:`_NO_US` when no
        U.S. equity was present, ``"ok"`` on a clean pass, or a short error
        string when a SEC lookup failed.
    """
    has_us = any(
        isinstance(c.get("symbol"), str) and c["symbol"].upper().endswith(".US")
        for c in candidates
    )
    if not has_us:
        return candidates, _NO_US

    status = "ok"
    out: List[Dict[str, Any]] = []
    for candidate in candidates:
        symbol = candidate.get("symbol")
        if status == "ok" and isinstance(symbol, str) and symbol.upper().endswith(".US"):
            ticker = symbol[: -len(".US")]
            try:
                cik = sec_edgar_client.cik_for(ticker)
            except Exception as exc:  # noqa: BLE001 - enrichment failure is non-fatal
                logger.warning("sec cik_for failed for %s: %s", ticker, exc)
                status = f"sec lookup failed: {exc}"
                out.append(candidate)
                continue
            if cik:
                out.append({**candidate, "cik": cik})
                continue
        out.append(candidate)
    return out, status


def _error(message: str) -> str:
    """Render a failure envelope as a JSON string."""
    return json.dumps({"ok": False, "error": message}, ensure_ascii=False)
