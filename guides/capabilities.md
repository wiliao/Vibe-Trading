# Data sources and capabilities

## Data sources

Market-data and backtest tools support US and Canadian equities, ETFs, and US
index series used as benchmarks. US symbols may be bare tickers or use `.US`;
Canadian symbols use `.TO` for TSX and `.V` for TSX Venture.

| Source | Coverage | Credentials |
|--------|----------|-------------|
| `yahoo`, `yfinance` | US and Canada | None |
| `stooq`, `sina`, `eastmoney` | US | None |
| `finnhub`, `alphavantage`, `tiingo`, `fmp` | US | Provider API key |
| `local` | User-provided data for supported symbols | None |
| `auto` | Selects the configured chain for the symbol's market | Depends on available sources |

Fallback order is configured per market:

- **US equity** → `yahoo` · `stooq` · `sina` · `eastmoney` · `yfinance` ·
  `tiingo` · `fmp` · `finnhub` · `alphavantage` · `local`
- **Canada equity** → `yahoo` · `yfinance` · `local`
- **US indices** → `yahoo` · `yfinance` · `local`

The `local:` prefix selects user-provided CSV, Parquet, or DuckDB data and never
falls back to a network source. Source-specific availability and credentials
are reported with the returned market-data provenance.

## Research tools

`get_market_data` retrieves normalized OHLCV bars. Stock research tools also
cover financial statements and SEC filings for US listings, company news,
options, symbol search, market screening, ETF holdings, and SEC institutional
holdings. US and Canadian prices use separate settlement currencies; backtest
metrics do not combine USD and CAD as if they were interchangeable.

## Detailed capabilities

### Market research

| Feature | What you can do |
|---|---|
| Filings and holdings | Compare a manager's SEC 13F holdings across quarters, or look through an ETF to its underlying positions. Each holdings report carries its reporting date. |
| Company valuation | Use `/dcf` to see how a valuation changes with the discount rate and terminal growth. Use `/comps` for peer multiples, or build a linked three-statement model and export the results to Excel. |
| Papers and documents | Search arXiv and OpenAlex for a signal, inspect the authors' definition, then test it on your own universe. Upload a filing, spreadsheet or slide deck for questions about a specific exhibit. |
| Market screening | Screen the US full-market quote list (via Eastmoney) by change percent, volume, turnover value or turnover rate. |

### Quant research

| Feature | What you can do |
|---|---|
| Alpha Zoo | 281 cross-sectional alphas across four families — Qlib Alpha158 (154), Kakushadze Alpha101 (101), point-in-time SEC fundamentals (14) and academic (12) — scored with IC + IR statistics and alive/reversed/dead categorisation in one CLI command. |
| Backtest engines | US and Canadian equities under the GlobalEquity engine (market-specific lots, ticks, settlement currencies and costs), a multi-leg options portfolio engine with Greeks and payoff/scenario analysis, and a shared capital pool across US and Canada through the composite engine. |
| Options Lab | Build a spread leg by leg, overlay backend-computed expiry curves for saved strategies on a shared spot axis, inspect portfolio Greeks and a live chain, and export comparisons as JSON or CSV. |
| Portfolio risk | Inspect drawdowns, estimate value at risk and expected shortfall, use Brinson attribution to separate allocation from selection, and report each holding's contribution to portfolio risk. |
| Factor research | Neutralize factors per observation, combine factor panels with walk-forward IC/ICIR weights, run event studies, and control multiple testing with deflated significance and purged cross-validation. |

### Accounts and trading

| Feature | What you can do |
|---|---|
| Portfolio | Bring read-only broker holdings into one snapshot and enter target weights to preview the value change for each holding. |
| Shadow account | Import your broker's trade journal, inspect fees and trading habits, then compare the actual trades with a rule-based replay. |
| Broker connections | Connect Alpaca, Futu, IBKR, Longbridge, Robinhood or Tiger in the CLI or Web and test it with a read. For supported live profiles, set symbol, order and exposure limits before enabling trading; the kill switch halts live activity. |

### Teams and recurring research

| Feature | What you can do |
|---|---|
| Swarm teams | Run pre-configured teams — a bull/bear investment committee, a quant strategy desk, a risk committee — and inspect the workers' reports. Bring your own: drop preset YAMLs into `~/.vibe-trading/swarm/presets/`. |
| Scheduled briefs | Start from a premarket brief, an earnings tracker or a portfolio checkup. Choose a schedule and send the report to a configured channel such as Slack, Telegram, Discord or email. |
| Research Lab | Replay saved studies on their frozen inputs, rerun them under different fees and slippage, freeze parameters for out-of-sample tests with a separate holdout, and export walk-forward folds as CSV. |
| Research history | Search older sessions with full-text search, reopen a saved run, and save a dated conclusion with its evidence as a versioned research artifact. Compare any two revisions and export the full series or a selected comparison as JSON or Markdown. |
| Run records | Inspect the data source, model, execution record and metric references behind a backtest, and reopen the saved trades and equity curve to check a reported figure. |

### Backtest details

Bars: 1m / 5m / 15m / 30m / 1H / 4H / 1D, plus weekly / monthly (1W / 1M, built from daily bars). The metric suite covers annualized return, Sharpe, Sortino, Calmar, max drawdown, win rate, profit factor, turnover and more, plus benchmark comparison. **5 portfolio optimizers** (equal-volatility / risk-parity / mean-variance / max-diversification / turnover-aware) and 3 validation tools (Monte Carlo / Bootstrap / Walk-Forward) round out the workflow.

### Custom data source

Need a market or vendor we don't ship a loader for? Add your own historical-bar
loader and select it with `source="<name>"`. The steps edit package source, so
run from a clone (`pip install -e .`).

1. **Write the loader** — create `agent/backtest/loaders/<name>_loader.py` with a
   class that satisfies `DataLoaderProtocol` (duck-typed, no base class needed)
   and is tagged with `@register`:

   ```python
   import pandas as pd
   from backtest.loaders.registry import register

   @register
   class DataLoader:
       name = "mysource"            # the value you pass as source=
       markets = {"us_equity"}      # us_equity/ca_equity/index
       requires_auth = False

       def is_available(self) -> bool:
           return True              # token present? network reachable?

       def fetch(self, codes, start_date, end_date, *, interval="1D", fields=None):
           # return {symbol: DataFrame indexed by trade_date,
           #         columns: open, high, low, close, volume}
           ...
   ```

2. **Register the module** so `@register` fires — add
   `"backtest.loaders.<name>_loader"` to `_loader_modules` in
   `agent/backtest/loaders/registry.py`.
3. **Allow the name** through config validation — add `"mysource"` to
   `_VALID_SOURCES` in `agent/backtest/runner.py`.
4. *(Optional)* slot it into a market's `FALLBACK_CHAINS` in `registry.py` so
   `source="auto"` can reach it.
5. **Use it** — `source="mysource"` in a backtest config, or via the CLI / agent.

> **Real-time ticks / order-book depth are out of scope for loaders** — the
> loader layer is point-in-time historical bars only. Live market data flows
> through the broker connectors instead.

## Project structure

<details>
<summary><b>Click to expand</b></summary>

```
Vibe-Trading/
├── agent/                          # Backend (Python)
│   ├── cli/                        # CLI package — interactive TUI + subcommands
│   ├── api_server.py               # FastAPI server — runs, sessions, upload, swarm, SSE
│   ├── mcp_server.py               # MCP server — agent tools for OpenClaw / Claude Desktop
│   │
│   ├── src/
│   │   ├── agent/                  # Agent core — runtime, loop drivers, tools, skills
│   │   ├── product/                # Product layer — identity, goals, tool policy, verification
│   │   ├── kernel/                 # Shared run kernel — loop, tool runner, progress, events
│   │   ├── data_gateway/           # Market-data gateway, source availability, routing
│   │   ├── tools/                  # Auto-discovered agent tools — research, backtests,
│   │   │                           #   options, swarm, shadow account, artifacts, web search
│   │   ├── factors/                # Alpha Zoo — 281 alphas across 4 families
│   │   ├── quantlib/               # Finance math library + valuation engine (quantlib_call)
│   │   ├── research_artifacts/     # Versioned, revision-comparable research artifacts
│   │   ├── research_lab/           # Frozen research replay, cost studies, walk-forward
│   │   ├── memory/                 # Cross-session persistent memory + full-text search
│   │   ├── session/                # Multi-turn chat, compaction, FTS5 session search
│   │   ├── swarm/                  # Swarm DAG execution engine + 26 bundled presets
│   │   ├── channels/               # IM channels — Slack, Telegram, Discord, Email, Matrix, …
│   │   ├── providers/              # LLM provider abstraction + model discovery
│   │   ├── trading/                # Broker connectors — Alpaca, Futu, IBKR, Longbridge,
│   │   │                           #   Robinhood, Tiger
│   │   └── skills/                 # 61 bundled finance skills (SKILL.md each)
│   │
│   └── backtest/                   # Backtest layer
│       ├── engines/                #   GlobalEquity (US/CA) + options portfolio + composite
│       ├── loaders/                #   10 sources: yahoo, yfinance, stooq, sina, eastmoney,
│       │                           #   finnhub, alphavantage, tiingo, fmp, local
│       ├── optimizers/             #   equal vol, risk parity, MVO, max div, turnover-aware
│       └── validation.py           #   Monte Carlo, bootstrap Sharpe CI, walk-forward
│
├── frontend/                       # Web UI (React 19 + Vite + TypeScript)
│   └── src/
│       ├── pages/                  #   Home, Agent, AlphaZoo, ResearchLab, OptionsLab,
│       │                           #   ResearchArtifacts, RunDetail, Compare, Correlation,
│       │                           #   Portfolio, Scheduled, PixelOffice, Settings
│       ├── components/             #   chat, charts, layout, options
│       └── stores/                 #   Zustand state management
│
├── guides/                         # Long-form guides (capabilities, research, CLI/API, MCP)
├── Dockerfile                      # Multi-stage build
├── docker-compose.yml              # One-command deploy
├── pyproject.toml                  # Package config + CLI entrypoint
├── tools/                          # Repo-level CI helpers
│   └── ci_grep_gates.sh            # rejects yaml.load / trademark / per-stock-data leaks
└── LICENSE                         # MIT
```

</details>
