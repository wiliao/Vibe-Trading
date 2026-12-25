# Architecture — vibe-trading-us-ca

**Audience:** contributors and agents making changes to this fork.
**Scope:** system layout, runtime surfaces, and the module map of the
`vibe-trading-ai` package as it exists on the `refactor/us-ca-only` branch.

`vibe-trading-us-ca` is a fork of `HKUDS/Vibe-Trading` slimmed to **US equity
and Canada equity (TSX / TSX-V) only** — see `docs/refactor-plan.md` for the
refactor that produced it and `docs/sync-rules-20261205.md` for the rules used
when re-syncing upstream changes. The scope is enforced in CI by
`tools/ci_us_ca_scope_gate.py` (deny-list in `tools/us-ca-scope-deny.json`).

---

## 1. System overview

A natural-language finance research agent with backtesting, built as one
Python package (`agent/`) exposing three interactive runtime surfaces (CLI,
REST API, MCP) plus an embeddable Python SDK, a web frontend, and an optional
Electron desktop wrapper:

```mermaid
graph TD
    CLI["Interactive CLI<br/>(agent/cli, entry: vibe-trading)"]
    MCP["MCP server<br/>(agent/mcp_server.py, entry: vibe-trading-mcp)"]
    API["FastAPI REST API<br/>(agent/api_server.py + agent/src/api)"]
    SDK["Python SDK<br/>(agent/vibe_trading, embeddable Client)"]
    FE["Web frontend<br/>(frontend/, React + Vite)"]
    DESK["Electron desktop<br/>(desktop/electron)"]
    KERNEL["Kernel + agent runtime<br/>(agent/src/kernel, agent/src/agent)"]
    TOOLS["Tool registry (109 tools; 15 in equity-weekly profile)<br/>(agent/src/tools)"]
    BT["Backtest engine<br/>(agent/backtest)"]
    GW["Market-data gateway<br/>(agent/src/data_gateway)"]
    LD["Loader registry<br/>(agent/backtest/loaders)"]
    TR["Trading connectors<br/>(agent/src/trading)"]
    LIVE["Live-trading gate<br/>(agent/src/live)"]
    CH["Messaging channels<br/>(agent/src/channels)"]

    FE -->|HTTP/SSE proxy| API
    SDK -->|in-process SessionService| KERNEL
    DESK --> FE
    CLI --> KERNEL
    MCP --> TOOLS
    API --> KERNEL
    KERNEL --> TOOLS
    TOOLS --> BT
    TOOLS --> GW
    BT --> LD
    GW --> LD
    TOOLS --> TR
    TR --> LIVE
    API --> CH
    CLI -.->|channel management| API
```

Key properties:

- **One core, many fronts.** The CLI (`agent/cli/main.py`), the MCP server
  (`agent/mcp_server.py`, stdio / legacy SSE / Streamable HTTP transports),
  and the REST API (`agent/api_server.py` → `agent/src/api`) all drive the
  same agent runtime and tool registry. `api_server.py` is a thin assembler;
  shared infrastructure lives in `src/api/{security,models,helpers,state}.py`.
- **Read-only by default.** MCP surfaces research/read-only tools only; no
  order-placing or order-cancelling tool is exposed via MCP. Live-broker
  tools are gated separately (see §4.6).
- **Free data sources.** US/CA research markets work with zero API keys
  (yfinance primary; Eastmoney / Sina / Stooq fallbacks).
- **Tool counts.** The live registry holds 109 tools including the shell
  tools (106 without); the equity-weekly profile exposes 15. The §7
  measurements use the 106-tool figure.

Entry points (`pyproject.toml`): `vibe-trading = "cli:main"`,
`vibe-trading-mcp = "mcp_server:main"`. Python ≥ 3.11; Node ≥ 22.22 for the
frontend.

---

## 2. Repository layout

| Path | Role |
|---|---|
| `agent/` | The `vibe-trading-ai` Python package: runtime, tools, API, CLI, backtest |
| `agent/src/` | Agent source tree (module map in §4) |
| `agent/backtest/` | Backtest engines, loaders, metrics, optimizers |
| `agent/vibe_trading/` | Embeddable Python SDK: typed async `Client` facade over `SessionService` (§3.6) |
| `agent/cli/` | Interactive CLI front door (Rich-based) |
| `agent/evals/` | Eval harnesses (grounding, harness) |
| `agent/tests/` | Pytest suite (large; run against US/CA-only code) |
| `agent/scripts/` | Benchmarks and US/CA pruning utilities |
| `frontend/` | React 19 + Vite + TypeScript web UI (Vitest tests) |
| `desktop/electron` | Electron wrapper (own README, threat model, packaging docs) |
| `tools/` | CI gates (scope, grep, missing-module, private-files, env-var, datetime), gateway probes, README generation |
| `guides/`, `wiki/` | User-facing documentation |
| `docs/` | Internal docs (gitignored): refactor plan, sync rules, this file |
| `docker-compose.yml`, `Dockerfile` | Containerized deployment (port 8899, persistent volumes for runs/sessions/home) |

---

## 3. Runtime surfaces

### 3.1 CLI (`agent/cli/`)

The interactive front door. `cli/main.py` composes onboarding, banner, input,
theme, and a slash-command router (`commands/slash_router.py`,
`commands/dispatch.py`). Command modules cover chat, sessions, data, goals,
portfolio, connectors, providers, research, swarm, memory, live trading, and
updates. The CLI drives the same runtime as the API (§4.2–4.3).

### 3.2 REST API (`agent/api_server.py` + `agent/src/api/`)

FastAPI app assembled from route modules: sessions, runs, goals, options,
alpha, attribution, correlation, portfolio, research lab/artifacts, scheduled
research, swarm, channels, connections, providers, settings, system, uploads.
Cross-cutting concerns live in `src/api/security.py` (API key, CORS,
loopback defaults), `models.py`, `helpers.py`, `state.py`, and
`server_cli.py` (default port 8000). The built SPA is served from
`src/api/spa.py`; the frontend dev server (port 5899) proxies API paths to
the backend (`frontend/vite.config.ts`).

### 3.3 MCP server (`agent/mcp_server.py`)

Exposes the US/CA research tool set to any MCP client (Claude Desktop,
Cursor, OpenClaw, …). Transports: stdio (default), legacy SSE, and
Streamable HTTP (`/mcp`, current MCP spec default; requires `mcp>=1.30`).
Trading-connector tools are profile-scoped and require the connector's own
local app or OAuth setup. Every exposed tool is read-only or research-only
except `refresh_strategy_evidence`, which writes only the disposable
facade-owned evidence cache.

### 3.4 Messaging channels (`agent/src/channels/`)

Chat-platform integrations behind a common base + registry + manager:
Telegram, Discord, Slack, WhatsApp, Microsoft Teams, Matrix, Email,
DingTalk, Feishu, WeCom, Weixin, QQ, Mochat, NapCat, and a WebSocket channel.
Each platform typically has a client module plus a `*_probe.py` diagnostics
module; `pairing/` handles session pairing and `bus/` the event bus.

### 3.5 Data gateway (`agent/src/data_gateway/`)

A unified **local, read-only** market-data service (own README in that
directory). Highlights:

- Historical bars reuse the backtest loader registry and per-market fallback
  chains, with normalization, currency, and provenance rules.
- US option snapshots default to Cboe then Yahoo; `full=true` pages through
  validated standard contracts per expiration.
- Read-only subscriptions (`bars:AAPL.US:1D`, `options:AAPL[:expiry]`) with
  one shared acquisition per topic, fanned out over SSE (`snapshot` /
  `source_error` envelopes; reconnect, never replay).
- Scan jobs (up to 10,000 symbols), cache/status/prune CLI, and a
  loopback-only standalone dev server (`python -m src.data_gateway.dev_server`,
  port 8910). The main API mounts the same routes under its authenticated
  options registration. No account, credential, or trading channel is used.

### 3.6 Python SDK (`agent/vibe_trading/`)

A thin, typed, async facade for embedding the agent in downstream Python
code (`Client`, `RunCompleted`, `TextDelta`, `ToolStarted`, …): one call
opens a session, sends a message, and yields the streamed result. The client
owns its own in-process `SessionService` and reaches the kernel only through
its public methods — the same calls the HTTP session routes make — so the
kernel's guards (session claim, mandate gate, grounding, budgets) apply
unchanged; route-level input checks and the shell-tools opt-in are applied
from the same definitions. A `Client` and `vibe-trading serve` cannot share
one sessions directory at the same time (runtime lock).

### 3.7 Web frontend (`frontend/`)

React 19 + TypeScript + Vite, Tailwind, Zustand stores, ECharts, react-router
v8, i18next (multi-locale). Pages map to product areas: `Home`, `Agent`
(chat), `RunDetail`, `Compare`, `AlphaZoo`, `Correlation`, `OptionsLab`,
`Portfolio`, `Reports`, `ResearchArtifacts`, `ResearchLab`, `Runtime`,
`Scheduled`, `Settings`, `PixelOffice`. Tests run under Vitest
(`src/__tests__`, `src/tests`).

---

## 4. Agent source map (`agent/src/`)

### 4.1 Kernel and runtime

- **`kernel/`** — the synchronous turn-loop core, independent of any UI:
  `contracts.py` (messages, `LoopContext`, `LoopPorts`, `RunLimits`,
  cancellation), `loop.py` (`run_loop`: schedules a prepared turn, returns
  delivered messages + usage), `events.py`, `state.py`, `progress.py`,
  `tool_runner.py`.
- **`agent/`** — composes the runtime on top of the kernel:
  `runtime.py` (thread-managed research runtime), `loop_driver.py`,
  `loop_conversation.py`, `loop_state.py`, `loop_streaming.py`,
  `loop_watchdog.py` (stall detection), `tools.py` (`ToolRegistry`),
  `tuning.py` (timeouts, retry backoff, mid-turn nudges), `grounding/`.
- **`core/`** — `runner.py` / `state.py`: run-level state store shared by CLI
  and API (`RunStateStore`).

### 4.2 Session and memory

- **`session/`** — durable session machinery: event log (`events.py`,
  `event_projection.py`), store/recovery/replay, compaction (with budget
  accounting in `context_budget.py`), checkpointing, migration, model
  selection, runtime locking, cross-session search.
- **`memory/`** — persistent agent memory: hierarchy, consolidation,
  compression, lifecycle, semantic links, search index. User-level state
  lives under `~/.vibe-trading` (Docker: the `vibe-home` volume).

### 4.3 Providers and models

- **`providers/`** — LLM provider layer: registry + discovery,
  OpenAI-compatible chat, Claude CLI and OpenAI Codex adapters, Copilot auth,
  custom provider profiles, context-window catalog
  (`context_windows.json`, `llm_providers.json`), streaming guards, endpoint
  guard, request guards, content filter, diagnostics.

### 4.4 Research stack

- **`goal/`** — research goals: models, policy, store, context.
- **`hypotheses/`** — hypothesis registry + CLI handlers.
- **`strategy_discovery/`** — strategy discovery with an evidence harness and
  store, facade, guard, adaptation workflow, run artifacts.
- **`research_lab/`** — studies, execution, exports.
- **`scheduled_research/`**, **`scheduling/`** — scheduled research runs and
  their guards.
- **`factors/`**, **`strategy_store/`**, **`research_artifacts/`** — factor
  research, strategy persistence, artifact handling.
- **`entities/`** — cashflow/entity ingestion models.
- **`shadow_account/`** — paper/shadow-account tracking.
- **`governance/`** — governance ledger and manifest.
- **`swarm/`** — multi-agent swarm orchestration: node runtime, presets,
  evidence handoff, grounding, task/artifact stores.
- **`skills/`** — packaged markdown skill libraries (technical analysis,
  factor research, macro, valuation, etc.).

### 4.5 Tools and product policy

- **`tools/`** — the 109-entry tool registry (106 excluding shell tools;
  see §1). `build_registry()` lives in `src/tools/__init__.py`;
  `prepare_registry()` in `src/product/tool_loading.py` applies the active
  capability profile (§7). Tools include: bash (with
  `_shell_safety.py`), file edit/read, doc reader, backtest, factor, options,
  alpha-zoo/compare/bench, market data, fundamentals, news, screening,
  background tasks, ask-user, MCP remote tools, result paging, and more.
- **`product/`** — the product layer above raw tools: tool policy and
  invocation, tool loading manifest (`tool_loading.json`), tool replay,
  write targets/directives, verification, artifacts, usage accounting,
  pacing, data windows.
- **`security/`** — network policy, workspace access policy/scanner.

### 4.6 Trading and live execution

- **`trading/`** — broker integration layer: connectors for **Alpaca, IBKR,
  Robinhood, Futu, Longbridge, Tiger** (profile-scoped), credentials,
  accounts, connections, profiles, capability matrix, onboarding, local
  plugin scaffold.
- **`live/`** — the live-trading safety gate. `registry.py` wraps discovered
  broker MCP tools: every WRITE or UNKNOWN tool is re-wrapped in
  `order_guard.LiveOrderGuardTool` so the **mandate gate** (`mandate/`) and
  **kill switch** (`halt.py`) run before any broker call; classification uses
  a 3-tier ladder (annotations → curated map → default-deny) and UNKNOWN is
  treated as WRITE (fail-closed). Also: enforcement, audit, daily counts,
  pending-action handling, and a `runtime/` scheduler (triggers, job store,
  reconcile, decision budget, liveness).

### 4.7 Backtest (`agent/backtest/`)

- **Engines** (`engines/`): `composite`, `global_equity`,
  `options_portfolio`, on a shared `base` with market hooks.
- **Loaders** (`loaders/`): registry-driven fallback chains over surviving
  US/CA-compatible sources — `yahoo`/`yfinance`, `stooq`, `sina`,
  `eastmoney`, `tiingo`, `fmp`, `alphavantage`, `finnhub`, `local`,
  plus `sec_edgar` (filings) and `rsshub_events`. Removed-market loaders are
  gone; the missing-module CI gate prevents re-import.
- **Analytics**: `metrics.py`, `risk_xray.py`, `correlation.py`, `regime.py`,
  `factor_costs.py`, `signal_timing.py`, `options_payoff.py`,
  `rebalance_mask.py`, `optimizers/`, `validation.py`, `frozen.py`,
  `benchmark.py`, `runner.py`, `run_card.py`.

### 4.8 Supporting modules

- **`config/`** — environment configuration: `env_schema.py` (typed
  `EnvConfig`), loader/dotenv/writer, path resolution, migration, limits.
  Read through `accessor.get_env_config()`.
- **`portfolio/`** — read-only multi-broker portfolio aggregation
  (`PortfolioService`): connector payload compatibility, imports/normalization,
  FX, rebalancing, store.
- **`quantlib/`** — tested financial-mathematics primitives (options,
  volatility, risk, fixed income, attribution, …) shared by skills and
  engines instead of LLM-retyped throwaway code.
- **`pixel_agents/`** — shared manual research planning for the PixelOffice
  surface; no task dispatch or trading authority.
- **`channelsui/`** — WebUI compatibility helpers for channel adapters
  (CLI apps API, MCP presets API, transcription WebSocket).
- **`openbb_bridge/`** — exposes `AgentRuntime` as an OpenBB Workspace custom
  agent (optional `openbb` extra; guarded import, removable independently).
- **`utils/`** — small shared helpers (strict-JSON sanitization, media
  decoding, process liveness, quiet yfinance diagnostics).
- **`agent/vibe_trading/`** — the embeddable Python SDK (§3.6), separate from
  the `src/` tree.

---

## 5. Cross-cutting invariants

1. **US/CA-only scope.** No market, loader, engine, broker, tool, or prompt
   surface outside `us_equity` (USD) and `ca_equity` (CAD, `.TO`/`.V`) may
   ship. CI: `tools/ci_us_ca_scope_gate.py` greps the scan roots
   (`agent/src`, `agent/backtest`, `frontend/src`) against
   `tools/us-ca-scope-deny.json`; legitimate mentions inside scanned paths
   need a documented `allow` entry there. `agent/tests`, `agent/cli`, and
   `agent/scripts` are not scanned but must still pass at runtime.
2. **Upstream sync discipline.** When merging upstream (`HKUDS/Vibe-Trading`),
   follow `docs/sync-rules-20261205.md`: adopt upstream behavior, convert or
   remove every region-specific surface using the established conversion
   recipes (test-symbol mapping, source-name mapping, row trimming).
3. **Read-only by default; fail-closed when live.** MCP never exposes order
   placement; live-broker write tools are mandate-gated with default-deny
   classification.
4. **CI gates** in `tools/`: scope gate, grep gates (`ci_grep_gates.sh`),
   missing-module gate, private-files gate, env-var gate, datetime gate
   (`ci_datetime_gate.py`), README generation (`ci_readme.py`). The
   `tools/gateway_*` probes are load/soak/latency harnesses for the data
   gateway.
5. **State is user-level and persisted.** Runs, sessions, memory, skills,
   shadow accounts, and connector config live under `~/.vibe-trading` (or
   `agent/runs`, `agent/sessions` in a plain checkout); Docker maps these to
   named volumes so rebuilds don't wipe state.

## 6. Running the system

| Surface | Command | Notes |
|---|---|---|
| CLI | `vibe-trading` (or `python -m cli` from `agent/`) | onboarding on first run |
| REST API | `vibe-trading serve --port 8000` (or `python api_server.py --port 8000` from `agent/`) | serves built SPA + API |
| Frontend dev | `npm run dev` in `frontend/` | port 5899, proxies to backend |
| MCP | `python mcp_server.py` (from `agent/`) | stdio; `--transport http` for `/mcp` |
| Data gateway dev server | `PYTHONPATH=agent python -m src.data_gateway.dev_server` | loopback-only, port 8910 |
| Docker | `docker compose up` | port 8899, persistent volumes |

## 7. Performance improvement TODOs (proposed 2026-12-20)

> **Re-measured 2026-12-25** (different machine/Python env): the P0 results
> reproduce (equity-weekly prompt 13.1K chars vs the 12,967 recorded; profile
> skills index 1.2K; full skills index 16.6K; `~/.vibe-trading/AGENTS.md`
> now 1.1K). Cold-import timings drifted upward here — `alpha_compare_tool`
> ~6.9 s, `tools/mcp.py` ~3.1 s, `build_registry()` ~9–10 s (109 tools) — so
> treat the P1 saving estimate as a floor and re-run the measurements below
> on the target machine before acting. The full-profile prompt measured
> 31.8K with an empty memory section; the recorded 42,482 predates the
> AGENTS.md slim-down and included a populated memory section.

Measured on this branch with the local Strata Qwen4 setup:

| Measure | Value |
|---|---:|
| System prompt (deferred registry) | 44.6K chars |
| Skills index | 16.7K chars |
| Tool catalog (106 tools) | 10.3K chars |
| Runtime AGENTS.md block | ~3.9K chars |
| Initial exposed tool schemas | 9 tools / 10.8K JSON chars |
| CLI import | ~0.4 s |
| `build_registry()` | ~3.3 s |
| Recent usage (26 sessions, 32 turns) | 850 calls, 15/106 tools used, bash 53% |
| Latest ISRG run | 207 s; one 13,228-token `write_file` took 117 s; 94% input cache reads |

The per-turn bottleneck is model output, not Python import time. These items
mainly cut prompt tokens, tool-selection noise, and one-off startup time.

### P0 — cut the always-on prompt

**Implemented 2026-12-20.** See `agent/src/product/capability_profiles.py`,
`prepare_registry()`, `ContextBuilder.build_system_prompt()` and
`SkillsLoader.get_descriptions()`. Enable with
`VIBE_TRADING_CAPABILITY_PROFILE=equity-weekly`; `full` restores everything.

- [x] Add an optional `equity-weekly` capability profile. Keep the 15 tools
  used by recent runs: `bash`, `search_symbol`, `read_file`, `write_file`,
  `edit_file`, `get_market_data`, `technical_indicators`, `load_skill`,
  `load_tools`, `web_search`, `read_url`, `get_stock_news`, `get_sec_filings`,
  `remember`, `ask_user`. Leave `load_tools` available as the escape hatch.
- [x] Shorten the skills index: use names + one-line hints (or restrict it to
  the plan-relevant skills) instead of the current 16.7K-char descriptions.
- [x] Trim the multi-workflow Task Routing / Guidelines blocks for this
  profile (Output Principles and the data access policy stay intact).
- [x] Slim `~/.vibe-trading/AGENTS.md` to durable rules; it adds ~3.9K chars
  to every prompt right now.
- [x] Target 44.6K → 20–25K system-prompt characters. After: **12,967 chars**
  for equity-weekly (full profile: 42,482 chars), 15 tools, 1.2K skills index
  and 1.3K catalog.

### P1 — defer expensive imports

Measured 2026-12-20; re-measure with `importtime` / `build_registry()` timing
(see "Do not cut blindly") before acting — eager-import costs drift as
optional dependencies change.

- [ ] Stop eager-importing optional tools in `_discover_subclasses()`.
  A profile of `build_registry` attributes ~2.0 s to `alpha_compare_tool` →
  `scipy.stats` and ~1.6 s to `tools/mcp.py` → `fastmcp`.
- [ ] Lazy-import by profile; expected saving is roughly 2 s+ per CLI start.

### P2 — remove or gate unused feature surfaces

- [ ] Options, alpha/factor research, goals/hypotheses, research lab, swarm,
  scheduled research, live/broker trading, messaging channels, and the
  REST/web/Electron surfaces are unused by the weekly-plan sessions. Prefer
  opt-in profiles over deleting code, because upstream syncs reintroduce it.
- [x] Update the architecture overview count: the live registry has 109 tools
  with shell tools (106 without), 15 in the equity-weekly profile.

### Do not cut blindly

- [ ] Preserve the inputs the mutual-fund workflow depends on: `^GSPC`,
  `^GSPTSE`, `^NDX`, `GC=F`, `CL=F`, and `0P…TO` fund codes. A literal
  stock-only cut would break those plans.
- [ ] Validate with: initial prompt chars, `importtime` / `build_registry()`
  timing, tool-call count, and the same prompt run before and after.
