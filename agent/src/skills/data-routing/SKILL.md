---
name: data-routing
category: data-source
description: Choose a gateway-backed data tool when the required coverage, authentication or routing is unknown. The runtime gateway owns source routing, bounded acquisition and caching; preserve credentials and source provenance. Reuse supplied data and known tool contracts; loading this router is not a prerequisite for every research task.
---
# Data Routing (Router)

The runtime data gateway owns acquisition, source health, queues and cache.
This skill maps a research need to the existing gateway-backed tool; the model
must not recreate a separate provider-selection or retry loop. The supported
universe is **US and Canadian equities plus indices**; the registered backtest
data **source** names listed below are a strict subset of
`backtest.loaders.registry.VALID_SOURCES` (enforced by
`tests/test_data_routing_sources_subset.py`).

Use `get_market_data`, `get_options_chain`, and the research tools below first.
`get_market_data` with a task workspace exports the same returned rows to CSV
in Python by default (`export_csv=false` disables the sidecar) with source/currency/adjustment metadata and sampling flags. Its
`_csv_file` receipt provides the path, columns, row count and checksum. Sampling
still applies; this is a task artifact, not another acquisition or a full-history
download. `_data_layout` describes the saved JSON structure for custom calculations.
For Python bars use `src.market_data.fetch_market_data`; for additional vendor
fields use `src.data_gateway.skill_sources` or a `managed_reader` that creates,
reads and materializes its SDK result inside the bounded callback. Do not return
lazy SDK properties, iterators or network clients for later unbounded reads.
Credential-scoped data uses uncached acquisition and keeps existing authorization.
Large history requests use `history_data`; do not download whole years into an
unbounded script cache. These adapters share the existing resource limits.

## Generated Python and external MCP

For supported data, acquire it with the available gateway-backed tool in the
agent process and calculate from the returned artifact path. Do not refetch the
same observations inside `bash` or `background_run`. A saved artifact is a
returned file, not a path to guess. This keeps repeated requests in the host's
shared cache and acquisition pool.

For an additional vendor field that the existing tools do not expose:

```python
from src.data_gateway.skill_sources import yahoo_ticker

# This adapter materializes the field inside bounded acquisition.
profile = yahoo_ticker("AAPL").info
print(profile)
```

For other SDKs, place client creation, the read, full result materialization and
client cleanup inside a `managed_reader` function. Use `managed_async_reader`
only for a self-contained async collector that also closes its clients. These
are process-local limits: launching many Python children creates independent
gateways. Do not use per-symbol subprocesses or add polling/retry/cache loops to
get around the host's limits. Use `history_data` for large persisted downloads
when it is available in the current tool catalog.

For public-data MCP calls, first select a gateway-backed equivalent with the
same market, instrument, interval and price basis. A busy response, timeout or
cooldown is a recovery condition, not missing coverage: follow the returned
recovery instructions, and do not switch to raw Python or another MCP provider
to evade it. If a capability truly is not covered, or the user explicitly needs
a particular provider, keep using the existing authorized MCP tool and disclose
its source and the gateway-coverage gap. This policy does not intercept remote
server network activity; do not claim external MCP reads share the local cache.
Account reads and mutations retain their own authorization and order gates.

## Acquisition planning

Resolve bare or ambiguous stock names once before dependent reads, including
options. Batch canonical symbols with the same exact requested dates and
interval. For `get_market_data`, keep `start_date`/`end_date` as the analysis
window. When calculation history is needed, set `warmup_start_date` explicitly
before `start_date`; the result's `_request_window` distinguishes analysis and
acquisition dates, and returned rows/CSV include the prefix. The agent runtime
clips accidental overlapping date padding for a single literal ISO date range
and canonical instruments named in the current user request. Multiple windows,
disjoint comparisons and indicator/backtest internal warmup remain separate.
Reuse the options response's underlying price when sufficient. For a
bounded full-day minute calculation, request `max_rows=0` on the first call;
a sampled result's artifact also contains sampled rows. Inspect an existing
artifact before fetching again, and combine inspection, calculation and CSV
writing in one Python execution where possible. Preserve `quote_currency_basis`:
`source_metadata` is declared upstream; `instrument_market_contract` is the
project's instrument currency rule, not a vendor declaration.

## Source Overview

Every name here is a registered OHLCV/backtest source in `VALID_SOURCES`.
"Runner-internal" sources are selected by the backtest runner, not authored as a
per-source skill.

| Source | Markets | Auth (env key) | Network | Skill |
|--------|---------|----------------|---------|-------|
| yahoo | US + Canada equities, indices | No (IP-throttled) | Needs Yahoo access | data-routing |
| yfinance | US + Canada equities, indices | No | Needs Yahoo access | yfinance |
| stooq | US equities (daily OHLCV) | No | Unrestricted | data-routing |
| sina | US equities (daily OHLCV) | No (IP-throttled) | Unrestricted | data-routing |
| eastmoney | US equities (daily OHLCV) | No (IP-throttled) | Unrestricted | data-routing |
| tiingo | US equities | Yes (`TIINGO_API_KEY`) | Unrestricted | data-routing |
| fmp | US equities | Yes (`FMP_API_KEY`) | Unrestricted | data-routing |
| finnhub | US equities | Yes (`FINNHUB_API_KEY`) | Unrestricted | data-routing |
| alphavantage | US equities | Yes (`ALPHAVANTAGE_API_KEY`) | Unrestricted | data-routing |
| local | US + Canada equities, indices (user CSV/parquet) | No | Offline | data-routing (runner-internal) |

Free with no key: `yahoo` / `yfinance` (US + Canada equities and indices),
`stooq` / `sina` / `eastmoney` (US daily OHLCV) and `local` (your own files).
Key-gated: `tiingo`, `fmp`, `finnhub`, `alphavantage` (US only). `source: "auto"`
is the cross-market selector, not a source of its own.

## Capability → Tool Routing

Pick the tool by the data need. "Market" is the universe the tool covers; "Env key"
is required only where listed (no key listed = free / no auth).

| Data need | Tool | Market | Env key |
|-----------|------|--------|---------|
| OHLCV price bars | `get_market_data` | US / Canada / index | per-source (see Source Overview) |
| Fund flow | `get_fund_flow` | US | — |
| Stock news | `get_stock_news` | US | — |
| SEC filings (EDGAR) | `get_sec_filings` | US | — |
| Financial statements | `get_financial_statements` | US | — |
| Options chain | `get_options_chain` | US | — |
| Stock profile / fundamentals | `get_stock_profile` | US / Canada | — |
| PIT-safe fundamentals panels | `get_fundamentals` | US | — |
| Institutional holdings (13F) | `get_institutional_holdings` | US | — |
| ETF look-through | `etf_holdings` | US | — |
| Market screen | `screen_market` | US | — |
| Symbol search | `search_symbol` | US / Canada / index | — |
| Technical indicators | `technical_indicators` | US / Canada / index | — |
| Broker quote snapshot | `trading_quote` | selected connector profile | Connector app / OAuth |
| Broker historical bars | `trading_history` | selected connector profile | Connector app / OAuth |
| Macro / FRED series | `get_macro_series` | Macro (US / global) | `FRED_API_KEY` |

Notes:
- `get_financial_statements` reads US statements from SEC EDGAR companyfacts
  (ticker -> CIK -> XBRL concepts). Canadian issuers file on SEDAR+, which is not
  wired to this tool, so use `local` statement data for them.
- `get_stock_news` fetches US-listed headlines from a Yahoo Finance search client;
  a failure on the upstream is returned as an error envelope, never raised, so a
  single bad symbol never aborts a batch.
- `screen_market` screens the **US** universe only; Canada has no screener here.
- `technical_indicators` and `get_market_data` read through the same loader layer,
  so their fallback behaviour and `_provenance` stamps are identical.

## Decision Tree

### Backtest scenario (writing config.json)

Use `source: "auto"` — the runner routes by symbol pattern and falls back across
same-market sources automatically. Only set a concrete source when the user asks.

### Analysis / research scenario

1. Identify the data need, then read the Capability table for the tool + env key.
2. If the need is plain OHLCV, call `get_market_data` and let source fallback run.
3. Set any required env key before calling a key-gated tool; if it is missing,
   report the missing key rather than failing silently.

### Source priority (for OHLCV by market)

These chains are exactly `backtest.loaders.registry.FALLBACK_CHAINS`; the first
available source wins.

- **US equities (`us_equity`)**: yahoo > stooq > sina > eastmoney > yfinance >
  tiingo > fmp > finnhub > alphavantage > local.
- **Canada equities (`ca_equity`, TSX `.TO` / TSXV `.V`)**: yahoo > yfinance > local.
- **Indices (`index`, Yahoo `^` symbols)**: yahoo > yfinance > local.

`yahoo` / `yfinance` are free and lead both equity markets and indices. `stooq`,
`sina` and `eastmoney` are free US EOD fallbacks. `tiingo`, `fmp`, `finnhub` and
`alphavantage` are US-only key-gated REST sources and trail the free ones. `local`
is last everywhere and, like an explicit `fmp`, never silently degrades to a
network source — an unavailable `local` is a Data Bridge config problem the user
must see.

Keep `source="auto"` unless the user requests an explicit source: the gateway reads
these chains together with observed local network health, and this list is never a
license to retry a source the gateway has already cooled down.

## Symbol Format Reference

| Market | Format | Examples |
|--------|--------|----------|
| US equity | `TICKER` or `TICKER.US` | AAPL, AAPL.US, MSFT.US |
| Canada equity (TSX / TSXV) | `TICKER.TO` / `TICKER.V` | TD.TO, BBD-B.TO, PNG.V |
| Index | `^SYMBOL` | ^GSPC, ^GSPTSE, ^NDX, ^VIX |

US tickers may be written bare (`AAPL`) or suffixed with the project's `.US`
convention; Canada always carries Yahoo's canonical `.TO` (TSX) or `.V` (TSXV)
suffix; indices keep Yahoo's leading `^`.

## Ban-Risk & Fallback Notes

- Use the gateway's compatible routes and observed network health; no source is guaranteed immune to blocking.
- **Eastmoney rate-limits by IP and must be throttled.** Every Eastmoney-backed
  tool/loader routes through the shared per-host throttle; do not hammer it. On a
  throttle/timeout, let the gateway apply its compatible fallback/cooldown policy.
- **Sina / Yahoo also throttle by IP** — same per-host wrapper, same fallback rule.
- **Key-gated sources need their env key** (`TIINGO_API_KEY`, `FMP_API_KEY`,
  `FINNHUB_API_KEY`, `ALPHAVANTAGE_API_KEY`, `FRED_API_KEY`). If the key is absent
  the tool/loader is unavailable — route to a free same-market source instead of
  erroring out.
- A single failing symbol or transient HTTP error is reported inside the envelope;
  it never aborts the surrounding batch.

## Data Verification Discipline

Reuse supplied or inherited evidence with its source, date, units and limitations.
A task restricted to a specified source or snapshot does not authorize another
retrieval. State that independent source verification was not performed; a sourced
observation is not an estimate merely because it has one source.

- Cross-check a material figure when the task requires independent verification
  or a concrete discrepancy affects the conclusion and another source is allowed.
  Prefer original disclosures over aggregators. Re-reading or copying the same
  source is not independent corroboration.
- Compare definitions before values: period, currency, consolidated versus parent,
  and reported versus adjusted figures. Preserve unresolved differences and state
  which basis the analysis uses; do not silently pick one.
- For an authorized numerical cross-check, the `financial_rigor` tool's
  `cross_validate` command accepts `{source: value, ...}` and a configurable tolerance (default 2%). Report
  that actual tolerance and the deviations; agreement alone does not prove accuracy.
- **Label a material figure that rests on a single source as "single-source"**
  when you present it, and an estimate as "estimate" — never present an
  uncorroborated figure as established fact.

- Keep collection within its assigned scope. Hand off observations and unresolved
  gaps; do not turn data verification into downstream metric calculation or a new
  research report. A missing calendar or definition remains unknown, not a reason
  to manufacture a defect from memory or run unrelated sensitivity analyses.

This discipline is what separates analysis from aggregation.
