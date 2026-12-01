"""Alpha bench orchestrator: registry → universe panel → IC/IR → HTML report.

W2 scaffold: implements the orchestration shape and HTML rendering. Universe
loaders that need network calls return a clean "not yet implemented" envelope —
the full universe wiring lands in W4. The HTML path is autoescaped via Jinja2,
with manual ``html.escape`` fallback when Jinja2 is absent, plus a strict CSP
``<meta>`` so the report cannot fetch or execute external resources.

Output contract — JSON envelope:
    {"status": "ok"|"error",
     "report_path": str | None,
     "n_alphas_tested": int,
     "n_skipped": int,
     "top": [{"id": ..., "ic_mean": ..., "ir": ..., ...}, ...]}

Cache integrity note: the universe panel cache lives in ``~/.vibe-trading/cache/``
as pickle blobs. Each pickle is paired with a ``<name>.sha256`` sidecar holding a
**keyed HMAC-SHA256 tag** (not a bare digest) computed over the blob. On load we
recompute the tag with the same key and refuse the cache on mismatch before the
``pickle.loads`` call. The key is ``API_AUTH_KEY`` when configured, else a
machine-local random 32-byte secret persisted at ``cache/.hmac_key`` (mode 0600).
Because the tag is keyed, a local attacker who rewrites the pickle cannot forge a
matching sidecar without the secret — so this is an authenticity guard against
local-write RCE via ``pickle.loads``, not merely a corruption check.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import json
import logging
import os
import re
import secrets
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from src.agent.tools import BaseTool, FileBoundTool
from src.config.accessor import get_env_config
from src.config.paths import get_runtime_root
from src.tools.path_utils import OUTSIDE_WRITE_ROOTS, FileRoots, resolve_output_dir

logger = logging.getLogger(__name__)

# Date the SP500 constituent list was sampled from Wikipedia (best-effort label
# for the survivorship-bias warning in the bench summary's ``meta`` block).
_SP500_CONSTITUENT_SOURCE_DATE = "2026-05-17"
# Below this share of named sectors the tag is worse than absent: one
# "unknown" bucket demeans as a single group, which is the global fallback
# the alphas already have, but reported as industry neutralization.
_SP500_MIN_SECTOR_COVERAGE = 0.9

# ---------------------------------------------------------------------------
# Universe + period parsing
# ---------------------------------------------------------------------------

_PERIOD_YEAR = re.compile(r"^(\d{4})-(\d{4})$")
_PERIOD_DATE = re.compile(r"^(\d{4}-\d{2}-\d{2})/(\d{4}-\d{2}-\d{2})$")

# Universe → (market_key, universe_meta_tag). Only the listed universes have a
# defined contract; everything else returns "not yet implemented".
_UNIVERSE_TAG = {
    "sp500": "equity_us",
}


def _parse_period(period: str) -> tuple[str, str]:
    """Return (start_date, end_date) as YYYY-MM-DD strings."""
    if not isinstance(period, str):
        raise ValueError(f"period must be string, got {type(period).__name__}")
    m = _PERIOD_DATE.match(period)
    if m:
        start, end = m.group(1), m.group(2)
    else:
        m = _PERIOD_YEAR.match(period)
        if m:
            start, end = f"{m.group(1)}-01-01", f"{m.group(2)}-12-31"
        else:
            raise ValueError(
                f"period {period!r} must be YYYY-YYYY or YYYY-MM-DD/YYYY-MM-DD"
            )
    # Match backtest loaders.validate_date_range: reject inverted ranges.
    if pd.Timestamp(start) > pd.Timestamp(end):
        raise ValueError(f"start_date ({start}) > end_date ({end})")
    return start, end


def _load_universe_panel(
    universe: str, period: str, *, use_cache: bool = True
) -> dict[str, pd.DataFrame]:
    """Load OHLCV(+amount, +vwap) wide panel for the requested universe.

    Returns a dict keyed by panel column (open/high/low/close/volume/amount/vwap)
    where each value is a wide ``pd.DataFrame`` indexed by date (DatetimeIndex)
    with one column per instrument.

    Args:
        universe: ``sp500``.
        period: ``YYYY-YYYY`` or ``YYYY-MM-DD/YYYY-MM-DD``.
        use_cache: When True (default) reuse a pickle in
            ``~/.vibe-trading/cache/`` if the same universe+period was fetched
            before. Set to False to force a re-fetch.

    Raises:
        ValueError: unknown universe or bad period.
    """
    if universe not in _UNIVERSE_TAG:
        raise ValueError(
            f"universe {universe!r} not recognized; expected one of {sorted(_UNIVERSE_TAG)}"
        )
    start, end = _parse_period(period)

    cache_dir = get_runtime_root() / "cache"
    cache_path = cache_dir / f"{universe}_{start}_{end}.pkl"
    if use_cache and cache_path.is_file():
        cached = _read_pickle_cache(cache_path)
        if cached is not None:
            logger.info("universe %s: loaded from cache %s", universe, cache_path)
            return cached

    if universe == "sp500":
        panel = _load_sp500_panel(start, end)
    else:  # pragma: no cover — guarded above
        raise ValueError(f"unhandled universe {universe!r}")

    if not panel or "close" not in panel or panel["close"].empty:
        raise RuntimeError(
            f"universe {universe!r} produced empty panel for {start}..{end}; "
            "check network / token / date range"
        )

    if use_cache:
        _write_pickle_cache(cache_dir, cache_path, panel)

    return panel


def _sha256_path(cache_path: Path) -> Path:
    return cache_path.with_suffix(cache_path.suffix + ".sha256")


def _cache_hmac_key(cache_dir: Path) -> bytes:
    """Return the secret backing the cache sidecar HMAC.

    Priority: ``API_AUTH_KEY`` (UTF-8) when configured, else a persisted
    machine-local 32-byte random key. The fallback is required because an empty
    HMAC key would let any local attacker forge a matching sidecar for a
    malicious pickle — defeating the whole point of the tag.
    """
    configured = get_env_config().api.api_auth_key.strip()
    if configured:
        return configured.encode("utf-8")

    key_path = cache_dir / ".hmac_key"
    try:
        return bytes.fromhex(key_path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        pass

    key = secrets.token_bytes(32)
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        # O_EXCL + mode 0600 from creation: a concurrent writer can't race us
        # into a world-readable key, and we never widen perms after the fact.
        fd = os.open(str(key_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, key.hex().encode("utf-8"))
        finally:
            os.close(fd)
    except FileExistsError:
        try:
            return bytes.fromhex(key_path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return key
    except OSError as exc:
        logger.warning("hmac key persist failed (%s); using ephemeral key", exc)
    return key


def _cache_mac(key: bytes, blob: bytes) -> str:
    """Keyed HMAC-SHA256 authentication tag (hex) for a cache blob."""
    return hmac.new(key, blob, hashlib.sha256).hexdigest()


def _read_pickle_cache(cache_path: Path) -> dict[str, pd.DataFrame] | None:
    """Load a pickle cache, authenticating its keyed HMAC sidecar. None on failure.

    The HMAC is verified before ``pickle.loads`` so a locally-tampered blob whose
    sidecar was forged without the secret is rejected, never deserialized.
    """
    import pickle

    sidecar = _sha256_path(cache_path)
    try:
        blob = cache_path.read_bytes()
    except OSError as exc:
        logger.warning("cache read failed (%s); refetching", exc)
        return None

    if not sidecar.is_file():
        logger.warning(
            "cache sidecar %s missing; refusing stale cache and refetching",
            sidecar.name,
        )
        return None
    try:
        expected = sidecar.read_text(encoding="utf-8").strip()
    except OSError as exc:
        logger.warning("cache sidecar read failed (%s); refetching", exc)
        return None
    actual = _cache_mac(_cache_hmac_key(cache_path.parent), blob)
    if not _hashes_equal(expected, actual):
        logger.warning(
            "cache integrity mismatch for %s (expected %s..., got %s...); refetching",
            cache_path.name, expected[:12], actual[:12],
        )
        return None

    try:
        cached = pickle.loads(blob)  # noqa: S301 — local cache, HMAC-authenticated above
    except Exception as exc:  # noqa: BLE001 — degrade to fresh fetch
        logger.warning("cache unpickle failed (%s); refetching", exc)
        return None
    if not isinstance(cached, dict) or "close" not in cached:
        logger.warning("cache %s has unexpected shape; refetching", cache_path.name)
        return None
    return cached


def _write_pickle_cache(
    cache_dir: Path, cache_path: Path, panel: dict[str, Any]
) -> None:
    """Pickle ``panel`` + write its keyed HMAC sidecar. Failures are non-fatal."""
    import pickle

    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        blob = pickle.dumps(panel, protocol=pickle.HIGHEST_PROTOCOL)
        cache_path.write_bytes(blob)
        _sha256_path(cache_path).write_text(
            _cache_mac(_cache_hmac_key(cache_dir), blob), encoding="utf-8"
        )
    except Exception as exc:  # noqa: BLE001 — cache miss is non-fatal
        logger.warning("cache write failed: %s", exc)


def _hashes_equal(a: str, b: str) -> bool:
    """Constant-time comparison of two hex authentication tags."""
    return hmac.compare_digest(a.strip().lower(), b.strip().lower())


# ---------------------------------------------------------------------------
# Universe loaders
# ---------------------------------------------------------------------------


_SP500_FALLBACK_CODES = [
    "AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META", "TSLA", "BRK-B",
    "JPM", "JNJ", "V", "PG", "UNH", "MA", "HD", "XOM", "LLY", "MRK",
    "PEP", "KO", "ABBV", "AVGO", "CVX", "WMT", "COST", "ADBE", "MCD",
    "CRM", "ACN", "BAC", "TMO", "ORCL", "CSCO", "ABT", "WFC", "DHR",
    "VZ", "PFE", "INTC", "DIS", "CMCSA", "AMD", "TXN", "PM", "QCOM",
    "NEE", "RTX", "HON", "T", "IBM",
]


def _load_sp500_panel(start: str, end: str) -> dict[str, pd.DataFrame]:
    """SP500 panel via the shared per-symbol loader fallback. Adds vwap = (O+H+L+C)/4 fallback for alpha101.

    Survivorship-bias warning: ``_fetch_sp500_constituents`` returns Wikipedia's
    *current* member list, not a point-in-time snapshot. Names that dropped out
    of the index during ``start..end`` (delistings, mergers, downgrades) are
    silently excluded — so IC stats are biased upward. The caller (bench
    runner) surfaces this in the bench summary's ``meta`` block via the
    ``_meta`` panel key set below.
    """
    codes, sectors = _fetch_sp500_constituents()
    constituent_source = "wikipedia"
    constituent_source_date: str | None = _SP500_CONSTITUENT_SOURCE_DATE
    if not codes:
        codes = list(_SP500_FALLBACK_CODES)
        sectors = {}
        constituent_source = "hand-picked fallback"
        constituent_source_date = None
        logger.warning("sp500: using %d-name fallback (degraded run)", len(codes))

    logger.warning(
        "SP500 universe uses current constituents (%s @ %s) → survivorship-biased",
        constituent_source,
        constituent_source_date,
    )

    # yfinance loader expects project-style symbols (``AAPL.US``).
    project_codes = [f"{c}.US" for c in codes]
    from src.market_data import fetch_market_data, get_loader

    response = fetch_market_data(
        codes=project_codes, start_date=start, end_date=end, source="auto",
        include_provenance=True, as_frames=True, loader_resolver=get_loader,
    )
    fetched = {code: frame for code, frame in response.items() if not code.startswith("_")}
    missing = response.get("_unresolved", [])

    panel = _wide_from_fetched(fetched, include_amount=False)
    # Synthetic vwap for alpha101 alphas that require it on US universe
    if all(k in panel for k in ("open", "high", "low", "close")):
        panel["vwap"] = (panel["open"] + panel["high"] + panel["low"] + panel["close"]) / 4.0

    # 19 alpha101 alphas are industry-neutralized and the registry refuses them
    # outright when the panel carries no ``sector`` tag, so the bench reported
    # n_skipped=19 on every SP500 run. The labels come from the same Wikipedia
    # table the constituents do — no extra request, no per-name lookup.
    sector_coverage = 0.0
    if sectors and "close" in panel and not panel["close"].empty:
        columns = panel["close"].columns
        labels = [sectors.get(str(code).removesuffix(".US"), "") for code in columns]
        sector_coverage = sum(1 for label in labels if label) / len(labels)
        # A mostly-unlabelled panel would demean one big "unknown" bucket, which
        # is the global-demean fallback wearing a sector tag. Say so instead.
        if sector_coverage >= _SP500_MIN_SECTOR_COVERAGE:
            panel["sector"] = pd.DataFrame(
                np.repeat(
                    np.array([label or "UNKNOWN" for label in labels], dtype=object)[None, :],
                    len(panel["close"].index),
                    axis=0,
                ),
                index=panel["close"].index,
                columns=columns,
            )
        else:
            logger.warning(
                "sp500: sector coverage %.1f%% below %.0f%% — leaving the tag off "
                "so industry-neutralized alphas skip rather than demean one bucket",
                sector_coverage * 100,
                _SP500_MIN_SECTOR_COVERAGE * 100,
            )

    # Attach a non-DataFrame metadata blob. Registry.compute() only iterates
    # required column names, so this extra key is ignored by the compute path.
    panel["_meta"] = {
        "universe": "sp500",
        "requested_instruments": len(project_codes),
        "fetched_instruments": len(fetched),
        "missing_instruments": missing,
        "data_diagnostics": response.get("_diagnostics", {}),
        "price_sources": sorted({item["source"] for item in response.get("_provenance", {}).values()}),
        "survivorship_bias": True,
        "degraded": constituent_source == "hand-picked fallback",
        "constituent_source": constituent_source,
        "constituent_source_date": constituent_source_date,
        "constituent_count": len(codes),
        "sector_source": "wikipedia GICS" if "sector" in panel else None,
        "sector_coverage": round(sector_coverage, 4),
    }
    return panel


def _fetch_sp500_constituents() -> tuple[list[str], dict[str, str]]:
    """Pull current S&P 500 tickers and GICS sectors from Wikipedia.

    The sector labels ride along in the table we already request, so the 19
    industry-neutralized alpha101 alphas cost no extra call. Returns
    ``([], {})`` on any failure.
    """
    url = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
    try:
        import io

        from src.data_gateway.reads import public_http_get

        resp = public_http_get(
            url,
            headers={
                "User-Agent": (
                    "Vibe-Trading/0.1 (research bench; "
                    "https://github.com/HKUDS/Vibe-Trading)"
                )
            },
            timeout=20,
        )
        resp.raise_for_status()
        tables = pd.read_html(io.StringIO(resp.text))
        for tbl in tables:
            if "Symbol" in tbl.columns:
                # yfinance prefers ``BRK-B`` over ``BRK.B`` — normalise
                symbols = tbl["Symbol"].astype(str).str.strip().str.replace(".", "-", regex=False)
                keep = symbols.ne("") & symbols.ne("nan")
                tickers = symbols[keep].tolist()
                sectors: dict[str, str] = {}
                if "GICS Sector" in tbl.columns:
                    labels = tbl["GICS Sector"].astype(str).str.strip()
                    sectors = {
                        symbol: label
                        for symbol, label in zip(symbols[keep], labels[keep])
                        if label and label != "nan"
                    }
                logger.info(
                    "sp500: %d tickers from Wikipedia (%d with a GICS sector)",
                    len(tickers),
                    len(sectors),
                )
                return tickers, sectors
    except Exception as exc:  # noqa: BLE001
        logger.warning("sp500 Wikipedia fetch failed: %s", exc)
    return [], {}


def _wide_from_fetched(
    fetched: dict[str, pd.DataFrame], *, include_amount: bool
) -> dict[str, pd.DataFrame]:
    """Stack per-code OHLCV frames into wide panels keyed by field."""
    if not fetched:
        return {}
    all_dates = sorted(set().union(*(df.index for df in fetched.values())))
    if not all_dates:
        return {}
    all_codes = sorted(fetched.keys())
    date_index = pd.DatetimeIndex(all_dates)
    fields = ["open", "high", "low", "close", "volume"]
    if include_amount:
        fields.append("amount")

    panel: dict[str, pd.DataFrame] = {}
    for field in fields:
        present = {
            code: df[field] for code, df in fetched.items() if field in df.columns
        }
        if not present:
            continue
        # pd.concat over a dict of Series gives a wide frame with codes as
        # columns in one pass — avoids the per-code reindex+DataFrame build.
        wide = pd.concat(present, axis=1)
        wide = wide.reindex(index=date_index, columns=all_codes)
        panel[field] = wide.astype(float)
    return panel


def _retry(fn, *, tries: int = 3, base_delay: float = 1.0):
    """Call ``fn`` up to ``tries`` times with exponential backoff."""
    import time

    last_exc: Exception | None = None
    for attempt in range(tries):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 — recoverable network errors
            last_exc = exc
            if attempt == tries - 1:
                break
            delay = base_delay * (2 ** attempt)
            logger.debug("retry %d/%d after %.1fs: %s", attempt + 1, tries, delay, exc)
            time.sleep(delay)
    if last_exc is not None:
        logger.warning("retry exhausted: %s", last_exc)
    return None


# ---------------------------------------------------------------------------
# Per-alpha IC bench
# ---------------------------------------------------------------------------


def _validate_bench_data_requirements(registry: Any, alpha_ids: list[str], universe: str) -> list[str]:
    """Validate known universe constraints before making data requests.

    Args:
        registry: Registry holding the selected factors.
        alpha_ids: Factors to evaluate.
        universe: Requested stock universe.

    Returns:
        Required fundamental column names.

    Raises:
        ValueError: If US-only SEC inputs are requested from another universe.
    """
    columns = sorted({column for aid in alpha_ids
                      for column in (registry.get(aid).meta or {}).get("columns_required", [])
                      if column.startswith("fund:")})
    if columns and universe != "sp500":
        raise ValueError("Fundamental factor evaluation currently uses SEC US filings. Choose the S&P 500 universe.")
    return columns


def _split_alphas_by_universe_support(
    registry: Any, alpha_ids: list[str], universe: str
) -> tuple[list[str], list[str]]:
    """Split the selection into (benchable, excluded) for this universe.

    ``fund:*`` inputs are served from SEC US filings, which only the sp500
    panel carries; on any other universe the declaring alphas are excluded
    with disclosure instead of failing the whole bench — the mirror of the
    sp500 path, where CN ``val:*`` alphas SkipAlpha cleanly on missing
    columns. ``_validate_bench_data_requirements`` remains the backstop for
    callers that bypass this split.

    Args:
        registry: Registry holding the selected factors.
        alpha_ids: Factors selected for the bench.
        universe: Requested stock universe.

    Returns:
        ``(kept, excluded)`` — alphas benchable on this universe, and alphas
        excluded because they declare ``fund:*`` columns off sp500.
    """
    if universe == "sp500":
        return list(alpha_ids), []
    kept: list[str] = []
    excluded: list[str] = []
    for aid in alpha_ids:
        columns = (registry.get(aid).meta or {}).get("columns_required", [])
        if any(str(column).startswith("fund:") for column in columns):
            excluded.append(aid)
        else:
            kept.append(aid)
    return kept, excluded


def _prepare_bench_panel(registry: Any, alpha_ids: list[str], panel: dict, universe: str, period: str) -> dict:
    """Load only the declared PIT fundamental inputs for the selected factors.

    Args:
        registry: Registry holding the factors being evaluated.
        alpha_ids: Selected factor identifiers.
        panel: Observed price panel; never mutated or filled with invented values.
        universe: Stock universe; SEC fundamentals cover US stocks. A factor
            declaring a column this universe has no supplier for SkipAlpha.
        period: Requested historical period.

    Returns:
        A panel including the required fundamental columns.

    Raises:
        ValueError: If SEC inputs are requested for a non-US universe.
        RuntimeError: If fewer than two stocks have the required financial inputs.
    """
    columns = [column for column in _validate_bench_data_requirements(registry, alpha_ids, universe) if column not in panel]
    if not columns:
        return panel

    start, end = _parse_period(period)
    close = panel["close"]
    enriched = dict(panel)
    if columns:
        from backtest.loaders.fundamentals_loader import load_fundamental_panel

        fields = [column.removeprefix("fund:") for column in columns]
        loaded = load_fundamental_panel(symbols=list(close.columns), fields=fields, start=start, end=end, pit=True, index=close.index)
        for column, field in zip(columns, fields):
            frame = loaded.get(field)
            if frame is None or frame.notna().any().sum() < 2:
                raise RuntimeError(f"SEC field {field!r} has data for fewer than two stocks. Check SEC connectivity and filing coverage for this period.")
            # Date-only SEC filings can arrive after close(t). IC uses them
            # on t+1; the engine's separate next-bar execution is unchanged.
            enriched[column] = frame.reindex(index=close.index, columns=close.columns).shift(1)
        enriched["_meta"] = {**enriched.get("_meta", {}), "fundamental_source": "sec", "fundamental_pit": True, "fundamental_pit_lag_bars": 1}
    return enriched


# Cap for the tool-level bench horizon parameter: 252 bars ≈ one trading year.
# Beyond that a typical bench period leaves almost no non-overlapping IC
# samples, so the t-stat stops meaning anything.
_MAX_HORIZON = 252


def _validate_horizon(value: Any) -> int:
    """Validate the bench ``horizon`` parameter (integer, 1.._MAX_HORIZON).

    ``None`` is treated as "not supplied" and defaults to 1, matching how
    ``run_alpha_bench`` tolerates absent optional kwargs.
    """
    if value is None:
        return 1
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(
            f"horizon must be an integer between 1 and {_MAX_HORIZON}, got {value!r}"
        )
    if not 1 <= value <= _MAX_HORIZON:
        raise ValueError(
            f"horizon must be an integer between 1 and {_MAX_HORIZON}, got {value}"
        )
    return value


def _compute_forward_returns(panel: dict[str, pd.DataFrame], horizon: int = 1) -> pd.DataFrame:
    """Forward simple returns over ``horizon`` bars, aligned to the factor timestamp.

    ``horizon=1`` keeps the historical next-bar formula byte-for-byte. For
    ``horizon=h > 1`` the return at row t is ``close[t+h]/close[t] - 1``,
    sampled non-overlapping and end-anchored (see the inline comment) so the
    naive-iid t-stat downstream stays honest.
    """
    if isinstance(horizon, bool) or not isinstance(horizon, int) or horizon < 1:
        raise ValueError(f"horizon must be an integer >= 1, got {horizon!r}")
    close = panel.get("close")
    if close is None:
        raise ValueError("panel missing 'close' — cannot derive forward returns")
    if horizon == 1:
        # Next-period return aligned to current row (use t+1 close, shift back).
        fwd = close.pct_change(fill_method=None).shift(-1)
        return fwd
    # h-bar return aligned to row t: close[t+h]/close[t] - 1. Deliberately no
    # pct_change/ffill anywhere: a NaN close at t or t+h must yield a NaN
    # return, so halted names never bridge a return across a missing bar.
    fwd = (close.shift(-horizon) / close) - 1
    # Sample non-overlapping windows anchored to the END of the frame: keep
    # row t iff (n_rows - 1 - t) % h == 0, so the most recent complete window
    # is always sampled. Overlapping h-bar windows share h-1 bars of price
    # data, which autocorrelates consecutive ICs and inflates the naive-iid
    # t-stat by ~sqrt(h); keeping every h-th row removes that dominant
    # mechanical inflation, so the existing t_stat/categorise math is a
    # defensible approximation (standard monthly-IC practice). Residual
    # autocorrelation from persistent factor exposures is not modeled.
    n_rows = len(fwd.index)
    if n_rows:
        positions = np.arange(n_rows)
        drop = ((n_rows - 1 - positions) % horizon) != 0
        if drop.any():
            fwd.iloc[drop] = np.nan
    return fwd


def _bench_one_alpha(
    registry: Any,
    alpha_id: str,
    panel: dict[str, pd.DataFrame],
    return_df: pd.DataFrame,
) -> dict[str, Any]:
    """Compute IC stats for one alpha. Returns a dict, may raise SkipAlpha / RegistryError."""
    from src.factors.factor_analysis_core import compute_ic_series  # local import

    factor_df = registry.compute(alpha_id, panel)
    ic_series = compute_ic_series(factor_df, return_df)
    if len(ic_series) < 2:
        raise RuntimeError(
            f"{alpha_id}: insufficient IC observations (need at least 2)"
        )
    ic_mean = float(ic_series.mean())
    ic_std = float(ic_series.std())
    ir = ic_mean / ic_std if ic_std > 0 else 0.0
    ic_pos = float((ic_series > 0).mean())
    alpha = registry.get(alpha_id)
    meta = alpha.meta or {}
    return {
        "id": alpha_id,
        "zoo": alpha.zoo,
        "theme": meta.get("theme", []),
        "formula_latex": meta.get("formula_latex", ""),
        "ic_mean": round(ic_mean, 6),
        "ic_std": round(ic_std, 6),
        "ir": round(ir, 4),
        "ic_positive_ratio": round(ic_pos, 4),
        "ic_count": int(len(ic_series)),
    }


def _select_alpha_ids(
    registry: Any, *, alpha_id: str | None, zoo: str | None
) -> list[str]:
    if alpha_id and zoo:
        raise ValueError("alpha_id and zoo are mutually exclusive")
    if alpha_id:
        registry.get(alpha_id)  # raises KeyError if unknown
        return [alpha_id]
    if zoo:
        return registry.list(zoo=zoo)
    return registry.list()


# ---------------------------------------------------------------------------
# HTML rendering
# ---------------------------------------------------------------------------

_CSP = (
    "<meta http-equiv=\"Content-Security-Policy\" "
    "content=\"default-src 'none'; style-src 'unsafe-inline'; script-src 'none'\">"
)

_REPORT_CSS = """
body { font-family: -apple-system, BlinkMacSystemFont, sans-serif; margin: 2em;
       color: #222; background: #fafafa; }
h1, h2 { color: #111; }
table { border-collapse: collapse; width: 100%; background: #fff; }
th, td { padding: .5em .75em; border-bottom: 1px solid #e5e5e5; text-align: left; }
th { background: #f0f0f0; }
.meta { color: #666; font-size: .9em; margin-bottom: 1.5em; }
.formula { font-family: monospace; background: #f4f4f4; padding: .25em .5em; }
.skipped { color: #a33; font-size: .9em; }
.bias-warning { background: #fff4e5; border: 1px solid #e0a800; border-left-width: 4px;
       color: #7a4d00; padding: .75em 1em; margin-bottom: 1.5em; font-size: .95em; }
"""

_JINJA_TEMPLATE = """<!doctype html>
<html lang="en"><head>
<meta charset="utf-8">
{{ csp | safe }}
<title>Alpha Bench Report</title>
<style>{{ css }}</style>
</head><body>
<h1>Alpha Bench Report</h1>
<div class="meta">
  Generated {{ generated_at }} &middot; Universe {{ universe }} &middot;
  Period {{ period }} &middot; {{ n_alphas_tested }} tested, {{ n_skipped }} skipped
</div>
{% if meta and meta.survivorship_bias %}
<div class="bias-warning">
  <strong>Survivorship bias:</strong> universe membership is the current constituent
  list{% if meta.constituent_source %} ({{ meta.constituent_source }}{% if meta.constituent_source_date %}, as of {{ meta.constituent_source_date }}{% endif %}){% endif %},
  so delisted and removed names are absent. IC statistics in this report are biased upward.
</div>
{% endif %}

<h2>Top {{ top|length }} by IR</h2>
<table>
<tr><th>#</th><th>Alpha ID</th><th>Zoo</th><th>Theme</th>
    <th>IC mean</th><th>IC std</th><th>IR</th><th>IC+ ratio</th><th>N</th></tr>
{% for row in top %}
<tr>
  <td>{{ loop.index }}</td>
  <td>{{ row.id }}</td>
  <td>{{ row.zoo }}</td>
  <td>{{ row.theme | join(", ") }}</td>
  <td>{{ "%.4f"|format(row.ic_mean) }}</td>
  <td>{{ "%.4f"|format(row.ic_std) }}</td>
  <td>{{ "%.4f"|format(row.ir) }}</td>
  <td>{{ "%.4f"|format(row.ic_positive_ratio) }}</td>
  <td>{{ row.ic_count }}</td>
</tr>
{% endfor %}
</table>

{% if strict %}
<h2>Strict gate</h2>
<div class="meta">
  Alpha t-stats against the same-universe random control. The strict gate
  decides on these, not on IC.
</div>
<table>
<tr><th>Alpha ID</th><th>alpha_t full</th><th>alpha_t train</th>
    <th>alpha_t test</th><th>random IC mean</th><th>Category</th></tr>
{% for row in top %}
<tr>
  <td>{{ row.id }}</td>
  <td>{{ "%.4f"|format(row.get('alpha_t_full')) if row.get('alpha_t_full') is not none else "n/a" }}</td>
  <td>{{ "%.4f"|format(row.get('alpha_t_train')) if row.get('alpha_t_train') is not none else "n/a" }}</td>
  <td>{{ "%.4f"|format(row.get('alpha_t_test')) if row.get('alpha_t_test') is not none else "n/a" }}</td>
  <td>{{ "%.6f"|format(row.get('random_ic_mean')) if row.get('random_ic_mean') is not none else "n/a" }}</td>
  <td>{{ row.category }}</td>
</tr>
{% endfor %}
</table>
{% endif %}

<h2>Formulas</h2>
<table>
<tr><th>Alpha ID</th><th>Formula (LaTeX source)</th></tr>
{% for row in top %}
<tr><td>{{ row.id }}</td><td class="formula">{{ row.formula_latex }}</td></tr>
{% endfor %}
</table>

{% if failures %}
<h2 class="skipped">Skipped / Failed ({{ failures|length }} shown)</h2>
<table>
<tr><th>Alpha ID</th><th>Reason</th></tr>
{% for f in failures %}
<tr><td>{{ f.alpha_id }}</td><td>{{ f.reason }}</td></tr>
{% endfor %}
</table>
{% endif %}
</body></html>
"""


def _render_html(context: dict[str, Any]) -> str:
    """Render with Jinja2 autoescape if available; else manual ``html.escape``."""
    try:
        from jinja2 import Environment, select_autoescape

        env = Environment(autoescape=select_autoescape(["html", "xml"]))
        return env.from_string(_JINJA_TEMPLATE).render(**context)
    except ImportError:
        return _render_html_manual(context)


def _esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _render_html_manual(ctx: dict[str, Any]) -> str:
    """Hand-rolled fallback. Every interpolated value goes through html.escape."""
    parts: list[str] = [
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">",
        _CSP,
        f"<title>Alpha Bench Report</title><style>{_REPORT_CSS}</style></head><body>",
        "<h1>Alpha Bench Report</h1>",
        "<div class=\"meta\">Generated ",
        _esc(ctx["generated_at"]),
        " &middot; Universe ",
        _esc(ctx["universe"]),
        " &middot; Period ",
        _esc(ctx["period"]),
        f" &middot; {int(ctx['n_alphas_tested'])} tested, {int(ctx['n_skipped'])} skipped",
        "</div>",
    ]
    _meta = ctx.get("meta") or {}
    if _meta.get("survivorship_bias"):
        source = _meta.get("constituent_source")
        as_of = _meta.get("constituent_source_date")
        provenance = ""
        if source:
            provenance = f" ({_esc(source)}"
            provenance += f", as of {_esc(as_of)})" if as_of else ")"
        parts.append(
            "<div class=\"bias-warning\"><strong>Survivorship bias:</strong> universe "
            f"membership is the current constituent list{provenance}, so delisted and "
            "removed names are absent. IC statistics in this report are biased upward."
            "</div>"
        )
    parts += [
        f"<h2>Top {len(ctx['top'])} by IR</h2><table>",
        "<tr><th>#</th><th>Alpha ID</th><th>Zoo</th><th>Theme</th>"
        "<th>IC mean</th><th>IC std</th><th>IR</th><th>IC+ ratio</th><th>N</th></tr>",
    ]
    for i, row in enumerate(ctx["top"], start=1):
        ic_mean = _esc(f"{row['ic_mean']:.4f}")
        ic_std = _esc(f"{row['ic_std']:.4f}")
        ir = _esc(f"{row['ir']:.4f}")
        ic_pos = _esc(f"{row['ic_positive_ratio']:.4f}")
        parts.append(
            f"<tr><td>{i}</td>"
            f"<td>{_esc(row['id'])}</td>"
            f"<td>{_esc(row['zoo'])}</td>"
            f"<td>{_esc(', '.join(row['theme']))}</td>"
            f"<td>{ic_mean}</td>"
            f"<td>{ic_std}</td>"
            f"<td>{ir}</td>"
            f"<td>{ic_pos}</td>"
            f"<td>{_esc(row['ic_count'])}</td></tr>"
        )
    parts.append("</table>")
    if ctx.get("strict"):
        parts.append(
            "<h2>Strict gate</h2>"
            "<div class=\"meta\">Alpha t-stats against the same-universe random "
            "control. The strict gate decides on these, not on IC.</div><table>"
            "<tr><th>Alpha ID</th><th>alpha_t full</th><th>alpha_t train</th>"
            "<th>alpha_t test</th><th>random IC mean</th><th>Category</th></tr>"
        )

        def _fmt(value: Any, places: int = 4) -> str:
            return "n/a" if value is None else _esc(f"{value:.{places}f}")

        for row in ctx["top"]:
            parts.append(
                f"<tr><td>{_esc(row['id'])}</td>"
                f"<td>{_fmt(row.get('alpha_t_full'))}</td>"
                f"<td>{_fmt(row.get('alpha_t_train'))}</td>"
                f"<td>{_fmt(row.get('alpha_t_test'))}</td>"
                f"<td>{_fmt(row.get('random_ic_mean'), 6)}</td>"
                f"<td>{_esc(row.get('category'))}</td></tr>"
            )
        parts.append("</table>")
    parts.append("<h2>Formulas</h2><table>")
    parts.append("<tr><th>Alpha ID</th><th>Formula (LaTeX source)</th></tr>")
    for row in ctx["top"]:
        parts.append(
            f"<tr><td>{_esc(row['id'])}</td>"
            f"<td class=\"formula\">{_esc(row['formula_latex'])}</td></tr>"
        )
    parts.append("</table>")
    failures = ctx.get("failures") or []
    if failures:
        parts.append(
            f"<h2 class=\"skipped\">Skipped / Failed ({len(failures)} shown)</h2><table>"
        )
        parts.append("<tr><th>Alpha ID</th><th>Reason</th></tr>")
        for f in failures:
            parts.append(
                f"<tr><td>{_esc(f['alpha_id'])}</td><td>{_esc(f['reason'])}</td></tr>"
            )
        parts.append("</table>")
    parts.append("</body></html>")
    return "".join(parts)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def _default_output_dir() -> Path:
    return get_runtime_root() / "reports"


def resolve_report_dir(output_dir: str, run_dir: str | None, *, roots: FileRoots) -> Path:
    """Resolve a caller-chosen report directory inside the authorized write roots.

    Args:
        output_dir: Relative (to ``run_dir``) or absolute report directory.
        run_dir: The run directory of the call, if it has one.
        roots: File roots authorized by the host; the report roots
            ``~/.vibe-trading/reports`` are added unless writes are confined.

    Returns:
        The resolved report directory.

    Raises:
        ValueError: The directory is outside ``run_dir`` and every allowed root.
    """
    report_roots = (roots.home / ".vibe-trading" / "reports", roots.runtime_root / "reports")
    return resolve_output_dir(output_dir, run_dir, roots=roots, tool_roots=report_roots)


def run_alpha_bench(**kwargs: Any) -> dict[str, Any]:
    """Run the bench and return a parsed envelope (dict, not JSON string)."""
    universe = kwargs.get("universe")
    period = kwargs.get("period")
    if not universe or not isinstance(universe, str):
        return {"status": "error", "error": "universe is required (string)"}
    if not period or not isinstance(period, str):
        return {"status": "error", "error": "period is required (string)"}

    try:
        _parse_period(period)
    except ValueError as exc:
        return {"status": "error", "error": str(exc)}

    top_raw = kwargs.get("top")
    if top_raw is None:
        top_n = 20
    else:
        try:
            if isinstance(top_raw, bool) or (isinstance(top_raw, float) and not top_raw.is_integer()):
                raise ValueError
            top_n = int(top_raw)
        except (TypeError, ValueError, OverflowError):
            return {"status": "error", "error": "top must be an integer > 0"}
        if top_n <= 0:
            return {"status": "error", "error": "top must be > 0"}

    try:
        horizon = _validate_horizon(kwargs.get("horizon", 1))
    except ValueError as exc:
        return {"status": "error", "error": str(exc)}

    output_dir_raw = kwargs.get("output_dir") or str(_default_output_dir())
    output_dir = Path(output_dir_raw).expanduser().resolve()

    try:
        from src.factors.registry import (
            RegistryError,
            SkipAlpha,
            get_default_registry,
        )
    except Exception as exc:
        return {"status": "error", "error": f"registry import failed: {exc}"}

    try:
        registry = get_default_registry()
    except Exception as exc:
        logger.exception("Registry construction failed")
        return {"status": "error", "error": f"registry init failed: {exc}"}

    try:
        alpha_ids = _select_alpha_ids(
            registry, alpha_id=kwargs.get("alpha_id"), zoo=kwargs.get("zoo")
        )
    except (KeyError, ValueError) as exc:
        return {"status": "error", "error": str(exc)}

    if not alpha_ids:
        return {
            "status": "error",
            "error": "no alphas matched the selection (registry empty or filters too narrow)",
        }

    alpha_ids, universe_excluded = _split_alphas_by_universe_support(registry, alpha_ids, universe)
    if not alpha_ids:
        return {
            "status": "error",
            "error": (
                f"all {len(universe_excluded)} selected alphas require SEC US filings "
                f"(fund:* inputs); the {universe!r} universe cannot serve them. "
                "Choose the S&P 500 universe."
            ),
            "universe_excluded": universe_excluded,
        }
    if universe_excluded:
        logger.info(
            "alpha_bench: %d alpha(s) excluded on %s — fund:* inputs need SEC US filings (sp500): %s",
            len(universe_excluded),
            universe,
            ", ".join(universe_excluded[:10]),
        )

    # Load panel — W4 universe loader fetches constituents + OHLCV (+ amount, vwap).
    try:
        _validate_bench_data_requirements(registry, alpha_ids, universe)
        panel = _load_universe_panel(universe, period)
    except (ValueError, NotImplementedError, RuntimeError) as exc:
        return {
            "status": "error",
            "error": str(exc),
            "n_alphas_tested": 0,
            "n_skipped": 0,
            "selected_alphas": alpha_ids[:50],
            "selected_total": len(alpha_ids),
        }

    try:
        panel = _prepare_bench_panel(registry, alpha_ids, panel, universe, period)
        return_df = _compute_forward_returns(panel, horizon=horizon)
    except Exception as exc:
        return {"status": "error", "error": f"forward returns failed: {exc}"}

    results: list[dict[str, Any]] = []
    failures: list[dict[str, str]] = []
    for aid in alpha_ids:
        try:
            results.append(_bench_one_alpha(registry, aid, panel, return_df))
        except (SkipAlpha, RegistryError, RuntimeError, KeyError, ValueError) as exc:
            failures.append({"alpha_id": aid, "reason": str(exc)})
        except Exception as exc:  # noqa: BLE001 — isolate per-alpha failure
            logger.exception("alpha_bench unexpected failure on %s", aid)
            failures.append({"alpha_id": aid, "reason": f"unexpected: {exc}"})

    results.sort(key=lambda r: r["ir"], reverse=True)
    top = results[:top_n]

    output_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report_path = output_dir / f"alpha_bench_{ts}_{secrets.token_hex(16)}.html"

    context = {
        "csp": _CSP,
        "css": _REPORT_CSS,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "universe": universe,
        "period": period,
        "n_alphas_tested": len(results),
        "n_skipped": len(failures),
        "top": top,
        "failures": failures[:10],
    }

    try:
        report_html = _render_html(context)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        report_fd = os.open(report_path, flags, 0o666)
        with os.fdopen(report_fd, "w", encoding="utf-8") as report_file:
            report_file.write(report_html)
    except OSError as exc:
        return {"status": "error", "error": f"failed to write report: {exc}"}

    envelope: dict[str, Any] = {
        "status": "ok",
        "report_path": str(report_path),
        "n_alphas_tested": len(results),
        "n_skipped": len(failures),
        "horizon": horizon,
        "forward_return_sampling": "non_overlapping" if horizon > 1 else "daily",
        "top": top,
    }
    if universe_excluded:
        envelope["universe_excluded"] = universe_excluded
    return envelope


class AlphaBenchTool(FileBoundTool, BaseTool):
    """Bench one alpha or a whole zoo on a universe and emit an HTML IC report."""

    name = "alpha_bench"
    description = (
        "Bench a single alpha (alpha_id) or a whole zoo (zoo) on a universe over "
        "a period; computes IC mean/std/IR/positive-ratio per alpha and writes an "
        "HTML report. Returns aggregate stats only — no per-stock per-date payloads."
    )
    parameters = {
        "type": "object",
        "properties": {
            "alpha_id": {
                "type": "string",
                "description": "Bench a single alpha (mutually exclusive with zoo).",
            },
            "zoo": {
                "type": "string",
                "description": "Bench every alpha in a zoo (mutually exclusive with alpha_id).",
            },
            "universe": {
                "type": "string",
                "description": "sp500 (resolved via existing data tools).",
            },
            "period": {
                "type": "string",
                "description": "YYYY-YYYY or YYYY-MM-DD/YYYY-MM-DD.",
            },
            "top": {
                "type": "integer",
                "default": 20,
                "description": "Report the top-N alphas ranked by IR.",
            },
            "horizon": {
                "type": "integer",
                "default": 1,
                "description": (
                    "Forward-return horizon in bars. 1 = next-bar (default). "
                    "h>1 computes h-bar forward returns and samples IC rows "
                    "non-overlapping (end-anchored); 21 ≈ monthly, the "
                    "conventional horizon for fundamental factors. Range 1-252."
                ),
            },
            "output_dir": {
                "type": "string",
                "description": (
                    "Where to write the HTML report, relative to run_dir; it must stay inside run_dir, "
                    "~/.vibe-trading/reports/ or the write roots. Default ~/.vibe-trading/reports/."
                ),
            },
        },
        "required": ["universe", "period"],
    }
    repeatable = True
    is_readonly = False

    def execute(self, **kwargs: Any) -> str:
        """Run the bench with its report held to the authorized write roots.

        Args:
            **kwargs: The parameters above, plus the injected run_dir.

        Returns:
            The bench envelope as JSON, or an ``outside_write_roots`` error
            naming the allowed roots when output_dir resolves outside them.
            A confined child without output_dir writes into its workspace.
        """
        if kwargs.get("output_dir"):
            try:
                output_dir = resolve_report_dir(str(kwargs["output_dir"]), kwargs.get("run_dir"), roots=self.roots)
            except ValueError as exc:
                return json.dumps(
                    {"status": "error", "error_code": OUTSIDE_WRITE_ROOTS, "error": str(exc)}, ensure_ascii=False,
                )
            kwargs = {**kwargs, "output_dir": str(output_dir)}
        elif self.roots.confined_writes is not None:
            kwargs = {**kwargs, "output_dir": str(self.roots.confined_writes)}
        envelope = run_alpha_bench(**kwargs)
        return json.dumps(envelope, ensure_ascii=False)
