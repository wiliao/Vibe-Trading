"""Replayable US/CA deletion set (docs/refactor-plan.md, Phase 1 step 3).

After an upstream sync re-introduces region-only files, re-run this script to
re-apply the deletions:

    python agent/scripts/us_ca_prune.py --check            # list + verify (default)
    python agent/scripts/us_ca_prune.py --apply            # delete the listed paths
    python agent/scripts/us_ca_prune.py --check-preserved  # verify PRESERVED exists

``DELETIONS`` records what this branch must *not* carry. ``PRESERVED`` records
the mirror-image decision: files that a sync must carry even when the upstream
change looked region-scoped, because shipped code imports them. ``--check``
reports both; ``--check-preserved`` is the CI gate (tools/ci_grep_gates.sh gate
(i)) and exits non-zero if a preserved path is missing.

Each entry is ``(path, kind, phase, reason)`` where ``kind`` is ``"file"`` or
``"dir"`` and ``path`` is relative to the repository root. Phases map to the
workstreams in the refactor plan; files deleted in Phase 1 itself (the trim of
``registry.py`` / ``_market_hooks.py`` / ``market_data.py`` tables) are data
edits, not file deletions, so they do not appear here.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

# (path, kind, phase, reason)
DELETIONS: list[tuple[str, str, str, str]] = [
    # --- Phase 2: data loaders -------------------------------------------------
    ("agent/backtest/loaders/tushare.py", "file", "2", "A-share/fund loader"),
    ("agent/backtest/loaders/tushare_fundamentals.py", "file", "2", "A-share fundamentals"),
    ("agent/backtest/loaders/baostock_loader.py", "file", "2", "A-share BaoStock source"),
    ("agent/backtest/loaders/mootdx_loader.py", "file", "2", "A-share TDX source"),
    ("agent/backtest/loaders/tencent_loader.py", "file", "2", "A-share/HK Tencent source"),
    ("agent/backtest/loaders/gildata_loader.py", "file", "2", "A-share key-gated vendor"),
    ("agent/backtest/loaders/futu.py", "file", "2", "HK Futu broker feed"),
    ("agent/backtest/loaders/india_broker_loader.py", "file", "2", "India broker feed"),
    ("agent/backtest/loaders/pykrx_loader.py", "file", "2", "Korea KRX source"),
    ("agent/backtest/loaders/okx.py", "file", "2", "crypto OKX exchange"),
    ("agent/backtest/loaders/binance_loader.py", "file", "2", "crypto Binance exchange"),
    ("agent/backtest/loaders/ccxt_loader.py", "file", "2", "crypto generic CCXT"),
    ("agent/backtest/loaders/nobitex.py", "file", "2", "Iran Toman crypto"),
    ("agent/backtest/loaders/wallex.py", "file", "2", "Iran Toman crypto"),
    ("agent/backtest/loaders/mt5_loader.py", "file", "2", "forex/futures MetaTrader bridge"),
    ("agent/backtest/loaders/tickerall_loader.py", "file", "2", "premium aggregator"),
    ("agent/backtest/loaders/qveris_loader.py", "file", "2", "premium aggregator"),
    ("agent/backtest/loaders/cn_adjust.py", "file", "2", "A-share adjustment factors"),
    ("agent/backtest/loaders/akshare_loader.py", "file", "2", "A-share source (D2: drop)"),
    ("agent/backtest/loaders/longbridge.py", "file", "2", "HK/US broker feed (D2: drop)"),
    # eastmoney_client.py is conditional (kept if the US eastmoney path uses it).

    # --- Phase 3: backtest engines + crypto evidence --------------------------
    ("agent/backtest/engines/china_a.py", "file", "3", "A-share engine"),
    ("agent/backtest/engines/china_futures.py", "file", "3", "China futures engine"),
    ("agent/backtest/engines/india_equity.py", "file", "3", "India engine"),
    ("agent/backtest/engines/korea_equity.py", "file", "3", "Korea engine"),
    ("agent/backtest/engines/vietnam_equity.py", "file", "3", "Vietnam engine"),
    ("agent/backtest/engines/argentina_equity.py", "file", "3", "Argentina engine"),
    ("agent/backtest/engines/crypto.py", "file", "3", "crypto engine"),
    ("agent/backtest/engines/forex.py", "file", "3", "forex engine"),
    ("agent/backtest/engines/futures_base.py", "file", "3", "futures base"),
    ("agent/backtest/engines/global_futures.py", "file", "3", "global futures engine"),
    ("agent/backtest/binance_account_reconciliation.py", "file", "3", "crypto-only"),
    ("agent/backtest/binance_shadow_evidence.py", "file", "3", "crypto-only"),
    ("agent/backtest/binance_tolerance_calibration.py", "file", "3", "crypto-only"),
    ("agent/backtest/perpetual_evidence.py", "file", "3", "crypto-only"),
    ("agent/backtest/perpetual_risk.py", "file", "3", "crypto-only"),

    # --- Phase 4: factor zoo ---------------------------------------------------
    ("agent/src/factors/zoo/gtja191", "dir", "4", "192 A-share-only alphas"),
    ("wiki/research-lab/posts/alpha-191-in-2026.html", "file", "4", "GTJA191 post"),
    ("agent/scripts/w4a_patch_blog.py", "file", "4", "GTJA191 blog patcher"),

    # --- Phase 5: agent tools --------------------------------------------------
    ("agent/src/tools/block_trades_tool.py", "file", "5", "A-share block trades"),
    ("agent/src/tools/dragon_tiger_tool.py", "file", "5", "A-share dragon/tiger"),
    ("agent/src/tools/margin_trading_tool.py", "file", "5", "A-share margin"),
    ("agent/src/tools/northbound_tool.py", "file", "5", "A-share northbound flow"),
    ("agent/src/tools/shareholder_count_tool.py", "file", "5", "A-share holders"),
    ("agent/src/tools/lockup_expiry_tool.py", "file", "5", "A-share lockup"),
    ("agent/src/tools/sector_tool.py", "file", "5", "A-share sector info"),
    ("agent/src/tools/research_reports_tool.py", "file", "5", "A-share reports"),
    ("agent/src/tools/iwencai_tool.py", "file", "5", "A-share iwencai search"),
    ("agent/src/tools/taiwan_stock_data_tool.py", "file", "5", "Taiwan market"),
    ("agent/src/tools/tushare_fallbacks.py", "file", "5", "A-share fallback support"),
    ("agent/src/tools/fund_nav_tool.py", "file", "5", "mutual-fund NAV tool"),
    ("agent/src/tools/gildata_fin_query_tool.py", "file", "5", "A-share Gildata research tool"),
    ("agent/src/tools/gildata_identity.py", "file", "5", "A-share Gildata identity"),
    ("agent/src/tools/gildata_research_tools.py", "file", "5", "A-share Gildata research tools"),
    ("agent/src/tools/gildata_srv.py", "file", "5", "A-share Gildata service"),
    ("agent/src/tools/gildata_stock_selection_tool.py", "file", "5", "A-share Gildata screening"),
    ("agent/src/config/gildata_features.py", "file", "5", "A-share Gildata feature flags"),
    ("agent/src/tools/orderbook_depth_tool.py", "file", "5", "crypto orderbook tool (ccxt)"),
    # market_screener_tool.py is ported to SP500 (decision D5), not deleted.

    # --- Phase 6: broker connectors -------------------------------------------
    ("agent/src/trading/connectors/okx", "dir", "6", "crypto connector"),
    ("agent/src/trading/connectors/binance", "dir", "6", "crypto connector"),
    ("agent/src/trading/connectors/upbit", "dir", "6", "Korea crypto connector"),
    ("agent/src/trading/connectors/dhan", "dir", "6", "India connector"),
    ("agent/src/trading/connectors/shoonya", "dir", "6", "India connector"),
    ("agent/src/trading/connectors/zerodha", "dir", "6", "India connector"),
    ("agent/src/trading/connectors/kis", "dir", "6", "Korea connector"),
    ("agent/src/trading/connectors/toss", "dir", "6", "Korea connector"),
    ("agent/src/trading/connectors/scalable", "dir", "6", "EU connector"),
    ("agent/src/trading/connectors/trading212", "dir", "6", "EU connector"),
    ("agent/src/trading/connectors/mt5", "dir", "6", "MetaTrader connector"),
    ("agent/src/trading/connectors/etoro", "dir", "6", "global multi-asset connector (D4: drop)"),

    # --- Phase 7: bundled skills ----------------------------------------------
    # China / HK
    ("agent/src/skills/akshare", "dir", "7", "A-share skill"),
    ("agent/src/skills/tushare", "dir", "7", "A-share skill"),
    ("agent/src/skills/eastmoney", "dir", "7", "A-share skill"),
    ("agent/src/skills/mootdx", "dir", "7", "A-share skill"),
    ("agent/src/skills/ashare-pre-st-filter", "dir", "7", "A-share skill"),
    ("agent/src/skills/hk-connect-flow", "dir", "7", "HK skill"),
    ("agent/src/skills/adr-hshare", "dir", "7", "HK/ADR skill"),
    ("agent/src/skills/convertible-bond", "dir", "7", "A-share skill"),
    ("agent/src/skills/regulatory-knowledge", "dir", "7", "A-share skill"),
    ("agent/src/skills/sector-rotation", "dir", "7", "A-share skill"),
    ("agent/src/skills/sentiment-analysis", "dir", "7", "A-share skill"),
    ("agent/src/skills/earnings-forecast", "dir", "7", "A-share skill"),
    ("agent/src/skills/financial-statement", "dir", "7", "A-share skill"),
    ("agent/src/skills/fund-analysis", "dir", "7", "A-share skill"),
    ("agent/src/skills/etf-analysis", "dir", "7", "A-share skill"),
    ("agent/src/skills/trade-journal", "dir", "7", "A-share skill"),
    ("agent/src/skills/fundamental-filter", "dir", "7", "A-share skill"),
    ("agent/src/skills/chanlun", "dir", "7", "A-share skill"),
    ("agent/src/skills/pine-script", "dir", "7", "A-share skill"),
    ("agent/src/skills/corporate-events", "dir", "7", "A-share skill"),
    # Crypto
    ("agent/src/skills/ccxt", "dir", "7", "crypto skill"),
    ("agent/src/skills/okx-market", "dir", "7", "crypto skill"),
    ("agent/src/skills/crypto-derivatives", "dir", "7", "crypto skill"),
    ("agent/src/skills/defi-yield", "dir", "7", "crypto skill"),
    ("agent/src/skills/onchain-analysis", "dir", "7", "crypto skill"),
    ("agent/src/skills/stablecoin-flow", "dir", "7", "crypto skill"),
    ("agent/src/skills/token-unlock-treasury", "dir", "7", "crypto skill"),
    ("agent/src/skills/perp-funding-basis", "dir", "7", "crypto skill"),
    ("agent/src/skills/liquidation-heatmap", "dir", "7", "crypto skill"),
    # Futures / FX
    ("agent/src/skills/commodity-analysis", "dir", "7", "futures skill"),
    ("agent/src/skills/vnpy-export", "dir", "7", "futures skill"),
    ("agent/src/skills/global-macro", "dir", "7", "macro/FX skill"),
    # Orphan (no SKILL.md, no references)
    ("agent/skills/ashare-mootdx", "dir", "7", "orphan A-share skill"),

    # --- Phase 14: upstream-sync tests for removed markets ---------------------
    ("agent/tests/test_equity_crypto_suffix_regressions.py", "file", "14", "crypto/forex suffix tests"),
    ("agent/tests/test_crypto_usdc_busd_separated_pairs.py", "file", "14", "crypto pair tests"),
    ("agent/tests/test_global_equity_hk_lot_sizes.py", "file", "14", "HK board-lot tests"),
    ("agent/tests/test_extraetf_integration.py", "file", "14", "EU broker import tests"),
    ("agent/tests/test_benchmark_exchange_suffix_regressions.py", "file", "14", "A-share benchmark suffix tests"),
    ("agent/tests/scheduling/test_br_sync_outcomes.py", "file", "14", "Brazil dataset sync tests"),
    ("agent/tests/factors/test_gtja191_alpha017_power.py", "file", "14", "A-share factor test"),
    ("agent/tests/factors/test_gtja191_alpha055_swing_index.py", "file", "14", "A-share factor test"),
    ("agent/tests/factors/test_gtja191_alpha101_formula.py", "file", "14", "A-share factor test"),
    ("agent/tests/factors/test_gtja191_alpha140_formula.py", "file", "14", "A-share factor test"),
    ("agent/tests/factors/test_gtja191_alpha170_high_mean.py", "file", "14", "A-share factor test"),
    ("agent/tests/factors/test_gtja191_vwap_scale.py", "file", "14", "A-share factor test"),
    ("agent/tests/test_akshare_loader.py", "file", "14", "A-share loader test"),
    ("agent/tests/test_akshare_nona_share_interval.py", "file", "14", "A-share loader test"),
    ("agent/tests/test_argentina_backtests.py", "file", "14", "Argentina backtest test"),
    ("agent/tests/test_argentina_equity_engine.py", "file", "14", "Argentina engine test"),
    ("agent/tests/test_argentina_market_routing.py", "file", "14", "Argentina routing test"),
    ("agent/tests/test_benchmark_hk_ticker.py", "file", "14", "Hong Kong benchmark test"),
    ("agent/tests/test_binance_open_orders.py", "file", "14", "crypto connector test"),
    ("agent/tests/test_ccxt_loader_bounded.py", "file", "14", "crypto loader test"),
    ("agent/tests/test_china_a_board_order_grid.py", "file", "14", "A-share engine test"),
    ("agent/tests/test_china_futures_engine.py", "file", "14", "China futures test"),
    ("agent/tests/test_crypto_spot_costs.py", "file", "14", "crypto cost test"),
    ("agent/tests/test_forex_engine.py", "file", "14", "forex engine test"),
    ("agent/tests/test_fund_nav_tool.py", "file", "14", "mutual-fund NAV test"),
    ("agent/tests/test_futu_loader.py", "file", "14", "Hong Kong Futu loader test"),
    ("agent/tests/test_gildata_boundaries.py", "file", "14", "A-share Gildata test"),
    ("agent/tests/test_gildata_fin_query.py", "file", "14", "A-share Gildata test"),
    ("agent/tests/test_gildata_identity.py", "file", "14", "A-share Gildata test"),
    ("agent/tests/test_gildata_loader.py", "file", "14", "A-share Gildata test"),
    ("agent/tests/test_gildata_research_tools.py", "file", "14", "A-share Gildata test"),
    ("agent/tests/test_gildata_stock_selection.py", "file", "14", "A-share Gildata test"),
    ("agent/tests/test_global_futures_engine.py", "file", "14", "global futures test"),
    ("agent/tests/test_india_equity_engine.py", "file", "14", "India engine test"),
    ("agent/tests/test_mt5_connector.py", "file", "14", "forex/futures connector test"),
    ("agent/tests/test_nobitex_loader.py", "file", "14", "Iran crypto loader test"),
    ("agent/tests/test_taiwan_stock_data_tool.py", "file", "14", "Taiwan market test"),
    ("agent/tests/test_tushare_loader.py", "file", "14", "A-share loader test"),
    ("agent/tests/test_zerodha_sdk.py", "file", "14", "India connector test"),
    ("agent/tests/test_data_availability.py", "file", "14", "removed-market factor coverage test"),
    ("agent/src/api/shannon_routes.py", "file", "14", "Gildata-dependent A-share portfolio route"),
    ("agent/tests/test_shannon_routes.py", "file", "14", "Gildata-dependent portfolio route test"),
    ("schema/tool_contracts/paper_trade_step-v1.2.json", "file", "14", "excluded paper-trading tool contract"),
    ("frontend/src/lib/shannon.ts", "file", "14", "Gildata-dependent portfolio diagnostic"),
    ("frontend/src/lib/__tests__/shannon.test.ts", "file", "14", "Gildata-dependent portfolio diagnostic test"),
    # --- Phase 15: upstream-sync modules/tests for removed markets -------------
    ("agent/src/data_gateway/history_source.py", "file", "15", "BaoStock A-share minute-chunk history reader"),
    ("agent/tests/test_history_source.py", "file", "15", "BaoStock history-source test"),
    ("agent/tests/test_alpha_bench_nifty100.py", "file", "15", "India Nifty-100 benchmark test"),
    ("agent/tests/test_nifty100_api_cli.py", "file", "15", "India Nifty-100 API/CLI test"),
    ("agent/tests/test_nifty100_sector_vwap.py", "file", "15", "India Nifty-100 sector VWAP test"),
    ("agent/tests/test_gateway_japan_routing.py", "file", "15", "Japan market routing test"),
    ("agent/tests/test_europe_market_routing.py", "file", "15", "Europe market routing test"),
    # Cross-connector SDK registry test: imports the pruned longbridge loader
    # plus okx/binance/mt5/dhan/shoonya/etoro connectors, so it cannot import on
    # this branch (already broken before the sync). The surviving US/CA brokers
    # keep their own focused connector tests.
    ("agent/tests/test_sdk_connectors.py", "file", "15", "Multi-region SDK connector registry test"),
    # --- Phase 16: upstream-sync tests that only exercise removed markets ------
    # Both were added by the sync and are wholly about A-share / multi-market
    # machinery this branch does not carry, so there is nothing to convert.
    ("agent/tests/factors/test_reconciled_contracts.py", "file", "16", "gtja191 A-share factor window/contract test"),
    ("agent/tests/test_equity_execution_band.py", "file", "16", "Korea/Taiwan/Vietnam intraday price-band + cash-equity guard test"),
    ('agent/backtest/loaders/additive_conversion.py', 'file', '17', 'A-share additive→multiplicative price conversion'),
    ('agent/backtest/loaders/akshare_compat.py', 'file', '17', 'AKShare endpoint-compat shim'),
    ('agent/backtest/loaders/b3_cotahist_loader.py', 'file', '17', 'Brazil B3 COTAHIST source'),
    ('agent/backtest/loaders/gildata_codes.py', 'file', '17', 'Gildata A-share/HK code mapping'),
    ('agent/backtest/loaders/industry_loader.py', 'file', '17', 'tushare SW2021 industry labels'),
    ('agent/backtest/loaders/valuation_loader.py', 'file', '17', 'tushare daily_basic valuation panel'),
    ('agent/backtest/engines/brazil_equity.py', 'file', '17', 'Brazil equity engine'),
    ('agent/backtest/engines/taiwan_equity.py', 'file', '17', 'Taiwan equity engine'),
    ('agent/src/br_data', 'dir', '17', 'Brazil official-dataset sync package'),
    ('agent/src/tools/br_market_data_tool.py', 'file', '17', 'Brazil market-data tool'),
    ('agent/src/tools/southbound_tool.py', 'file', '17', 'HK Stock-Connect southbound flow tool'),
    ('agent/src/tools/paper_trade', 'dir', '17', 'CN A-share paper-trading engine (5m/daily, CH calendar)'),
    ('agent/src/tools/paper_trade_reconcile_tool.py', 'file', '17', 'paper-trade reconcile tool'),
    ('agent/cli/commands/paper_trade.py', 'file', '17', 'paper-trade CLI command'),
    ('agent/src/api/paper_trade_routes.py', 'file', '17', 'paper-trade REST routes'),
    ('agent/src/factors/universes/csi300.py', 'file', '17', 'CSI 300 benchmark universe'),
    ('agent/src/factors/universes/nifty100.py', 'file', '17', 'NIFTY 100 benchmark universe'),
    ('agent/src/factors/zoo/fundamental/dividend_yield.py', 'file', '17', 'CN dividend-yield factor'),
    ('agent/src/factors/zoo/fundamental/dividend_yield_ind_neutral.py', 'file', '17', 'CN dividend-yield industry-neutral factor'),
    ('agent/src/factors/zoo/fundamental/pb.py', 'file', '17', 'CN price-to-book factor'),
    ('agent/src/factors/zoo/fundamental/pb_ind_neutral.py', 'file', '17', 'CN price-to-book industry-neutral factor'),
    ('agent/src/factors/zoo/fundamental/ps_ttm.py', 'file', '17', 'CN price-to-sales factor'),
    ('agent/src/factors/zoo/fundamental/ps_ttm_ind_neutral.py', 'file', '17', 'CN price-to-sales industry-neutral factor'),
    ('agent/src/trading/connectors/mstock', 'dir', '17', 'India mStock broker connector'),
    ('agent/src/trading/connectors/openalgo', 'dir', '17', 'India OpenAlgo broker connector'),
    ('agent/evals/harness/cases/research/a_share_fees.json', 'file', '17', 'A-share fee-model eval case'),
    ('agent/evals/harness/cases/research/china_futures.json', 'file', '17', 'China futures eval case'),
    ('agent/evals/harness/cases/research/hk_counter.json', 'file', '17', 'HK counter eval case'),
    ('schema/tool_contracts/paper_trade_step-v1.1.json', 'file', '17', 'paper-trade step contract'),
    ('schema/tool_contracts/paper_trade_step-v1.3.json', 'file', '17', 'paper-trade step contract'),
    ('schema/tool_contracts/paper_trade_step-v1.4.json', 'file', '17', 'paper-trade step contract'),
    ('frontend/src/components/charts/ShannonPortfolio.tsx', 'file', '17', 'Gildata Shannon A-share portfolio panel'),
    ('frontend/src/components/charts/__tests__/ShannonPortfolio.test.tsx', 'file', '17', 'Shannon panel test'),
    ('frontend/src/pages/PaperTrading.tsx', 'file', '17', 'paper-trading UI (CN markets)'),
    ('frontend/src/pages/__tests__/PaperTrading.test.tsx', 'file', '17', 'paper-trading UI test'),
    ('agent/tests/fixtures/paper_trade', 'dir', '17', 'paper-trade CN/HK fixtures'),
    ('agent/tests/fixtures/openalgo', 'dir', '17', 'OpenAlgo fixture responses'),
    ('agent/tests/paper_trade_5m_fixtures.py', 'file', '17', 'paper-trade 5m fixture helpers'),
    ('agent/tests/test_additive_conversion.py', 'file', '17', 'A-share conversion test'),
    ('agent/tests/test_akshare_endpoint_renames.py', 'file', '17', 'AKShare endpoint test'),
    ('agent/tests/test_gildata_codes.py', 'file', '17', 'Gildata code test'),
    ('agent/tests/test_industry_loader.py', 'file', '17', 'tushare industry label test'),
    ('agent/tests/test_br_data.py', 'file', '17', 'Brazil dataset test'),
    ('agent/tests/test_brazil_market_routing.py', 'file', '17', 'Brazil routing test'),
    ('agent/tests/test_kis_recovery.py', 'file', '17', 'Korea KIS recovery test'),
    ('agent/tests/test_southbound_tool.py', 'file', '17', 'southbound flow test'),
    ('agent/tests/test_taiwan_backtest_smoke.py', 'file', '17', 'Taiwan backtest smoke test'),
    ('agent/tests/test_taiwan_equity_engine.py', 'file', '17', 'Taiwan engine test'),
    ('agent/tests/test_taiwan_market_coexistence.py', 'file', '17', 'Taiwan coexistence test'),
    ('agent/tests/test_taiwan_market_routing.py', 'file', '17', 'Taiwan routing test'),
    ('agent/tests/test_global_futures_digit_routing.py', 'file', '17', 'global futures routing test'),
    ('agent/tests/test_global_futures_pricing_assumptions.py', 'file', '17', 'global futures pricing test'),
    ('agent/tests/test_crypto_digit_leading_symbols.py', 'file', '17', 'crypto symbol test'),
    ('agent/tests/test_mstock_connector.py', 'file', '17', 'mStock connector test'),
    ('agent/tests/test_openalgo_connector.py', 'file', '17', 'OpenAlgo connector test'),
    ('agent/tests/factors/test_universe_registry.py', 'file', '17', 'bench universe registry test (csi300)'),
    ('agent/tests/test_alpha_bench_csi300_sector.py', 'file', '17', 'CSI 300 sector-attach bench test'),
    ('agent/tests/test_swarm_tool_variables.py', 'file', '17', 'upstream desk-preset variable test (crypto/commodity/FX presets not carried)'),
    ('agent/tests/test_etoro_edit_stops_tool_flags.py', 'file', '17', 'eToro edit-stops tool test (connector removed)'),
    ('agent/tests/factors/test_fundamental_valuation_samples.py', 'file', '17', 'CN valuation factor test'),
    ('agent/tests/factors/test_fundamental_ind_neutral_samples.py', 'file', '17', 'CN industry-neutral factor test'),
    ('agent/tests/factors/test_valuation_baostock_fallback.py', 'file', '17', 'BaoStock valuation fallback test'),
    ('agent/tests/test_paper_accounts.py', 'file', '17', 'paper-trade accounts test'),
    ('agent/tests/test_paper_order_lifecycle.py', 'file', '17', 'paper-trade order lifecycle test'),
    ('agent/tests/test_paper_trade_1d_fingerprint.py', 'file', '17', 'paper-trade fingerprint test'),
    ('agent/tests/test_paper_trade_calendar.py', 'file', '17', 'paper-trade CH calendar test'),
    ('agent/tests/test_paper_trade_cancellation.py', 'file', '17', 'paper-trade cancellation test'),
    ('agent/tests/test_paper_trade_cancellation_contract.py', 'file', '17', 'paper-trade cancellation contract test'),
    ('agent/tests/test_paper_trade_cancellation_session.py', 'file', '17', 'paper-trade cancellation session test'),
    ('agent/tests/test_paper_trade_cancellation_surfaces.py', 'file', '17', 'paper-trade cancellation surface test'),
    ('agent/tests/test_paper_trade_corporate_actions.py', 'file', '17', 'paper-trade corporate actions test'),
    ('agent/tests/test_paper_trade_determinism.py', 'file', '17', 'paper-trade determinism test'),
    ('agent/tests/test_paper_trade_fixtures.py', 'file', '17', 'paper-trade fixture test'),
    ('agent/tests/test_paper_trade_golden_cn_a.py', 'file', '17', 'paper-trade CN golden test'),
    ('agent/tests/test_paper_trade_golden_hk.py', 'file', '17', 'paper-trade HK golden test'),
    ('agent/tests/test_paper_trade_golden_us.py', 'file', '17', 'paper-trade golden test'),
    ('agent/tests/test_paper_trade_jcs.py', 'file', '17', 'paper-trade JCS vector test'),
    ('agent/tests/test_paper_trade_limits.py', 'file', '17', 'paper-trade limits test'),
    ('agent/tests/test_paper_trade_limits_cn_a.py', 'file', '17', 'paper-trade CN limit test'),
    ('agent/tests/test_paper_trade_multiday.py', 'file', '17', 'paper-trade multi-day test'),
    ('agent/tests/test_paper_trade_nonfinite_prices.py', 'file', '17', 'paper-trade non-finite price test'),
    ('agent/tests/test_paper_trade_order_status.py', 'file', '17', 'paper-trade order status test'),
    ('agent/tests/test_paper_trade_perf.py', 'file', '17', 'paper-trade perf test'),
    ('agent/tests/test_paper_trade_process_transport.py', 'file', '17', 'paper-trade process transport test'),
    ('agent/tests/test_paper_trade_production_caliber.py', 'file', '17', 'paper-trade caliber test'),
    ('agent/tests/test_paper_trade_purity.py', 'file', '17', 'paper-trade purity test'),
    ('agent/tests/test_paper_trade_readiness.py', 'file', '17', 'paper-trade readiness test'),
    ('agent/tests/test_paper_trade_reconcile.py', 'file', '17', 'paper-trade reconcile test'),
    ('agent/tests/test_paper_trade_rejections.py', 'file', '17', 'paper-trade rejection test'),
    ('agent/tests/test_paper_trade_schema.py', 'file', '17', 'paper-trade schema test'),
    ('agent/tests/test_paper_trade_strategy_path.py', 'file', '17', 'paper-trade strategy path test'),
    ('agent/tests/test_paper_trade_tool.py', 'file', '17', 'paper-trade tool test'),
    ('agent/tests/test_paper_trade_v12_schema.py', 'file', '17', 'paper-trade v1.2 schema test'),
    ('agent/tests/test_paper_trade_v13_request.py', 'file', '17', 'paper-trade v1.3 request test'),
    ('agent/tests/test_paper_trade_v13_schema.py', 'file', '17', 'paper-trade v1.3 schema test'),
    ('agent/tests/test_paper_trade_validation.py', 'file', '17', 'paper-trade validation test'),
    ('agent/tests/test_paper_trade_volume_ratio.py', 'file', '17', 'paper-trade volume ratio test'),
]


# Files this branch must always carry, even when a sync did not adopt them.
# (path, policy, reason)
#
# ``policy`` is how a future sync should treat the path:
#   "adopt-then-trim"  - take the upstream file, then re-apply the US/CA trim
#                        (shared shape kept, removed-market rows dropped), which
#                        is the same rule used for `bench_runner.py`'s docstrings.
#   "adopt-verbatim"   - take the upstream file unchanged.
PRESERVED: list[tuple[str, str, str]] = [
    (
        "agent/src/factors/data_availability.py",
        "adopt-then-trim",
        "Shared alpha-bench availability contract: bench_runner.py and "
        "bench_runner_strict.py import build_availability_contract from it, so "
        "without the file alpha_compare drops out of the tool registry and the "
        "bench meta loses data_availability. The upstream file also carries "
        "removed-market adapter rows (csi300 / btc-usdt), so it is adopted and "
        "trimmed to sp500 + the generic fallback rather than dropped.",
    ),
]


def _resolve(path: str) -> Path:
    return REPO_ROOT / path


def check() -> int:
    """Report each deletion and whether the path currently exists."""
    missing = 0
    for path, kind, phase, reason in DELETIONS:
        p = _resolve(path)
        marker = "PRESENT" if p.exists() else "gone   "
        if not p.exists():
            missing += 1
        print(f"[{marker}] ({phase}) {kind:<4} {path:<55} {reason}")
    print(f"\n{len(DELETIONS)} deletions, {missing} already absent.")
    return 0


def check_preserved() -> int:
    """Verify every PRESERVED path is present; non-zero if one is missing."""
    missing = 0
    for path, policy, reason in PRESERVED:
        p = _resolve(path)
        if p.exists():
            print(f"[PRESENT] {path}  # {policy}")
            continue
        missing += 1
        print(f"[MISSING] {path}  # {policy}")
        print(f"          {reason}")
    if missing:
        print(
            f"\n{missing} of {len(PRESERVED)} preserved path(s) missing. "
            "Adopt them from upstream (policy above) before shipping."
        )
        return 1
    print(f"\n{len(PRESERVED)} preserved path(s) present.")
    return 0


def apply_deletions() -> int:
    """Delete every listed path that still exists."""
    removed = 0
    for path, kind, _phase, reason in DELETIONS:
        p = _resolve(path)
        if not p.exists():
            continue
        if kind == "dir":
            shutil.rmtree(p)
        else:
            p.unlink()
        removed += 1
        print(f"removed ({kind}) {path}  # {reason}")
    print(f"\n{removed} paths removed.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Replay the US/CA deletion set.")
    parser.add_argument("--apply", action="store_true", help="delete listed paths (default: check only)")
    parser.add_argument(
        "--check-preserved",
        action="store_true",
        help="verify every PRESERVED path exists (CI gate; ignores DELETIONS)",
    )
    args = parser.parse_args(argv)
    if args.check_preserved:
        return check_preserved()
    return apply_deletions() if args.apply else check()


if __name__ == "__main__":
    sys.exit(main())
