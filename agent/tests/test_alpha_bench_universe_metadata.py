"""Universe loaders disclose constituent provenance and degradation."""

from __future__ import annotations

import pytest

from src.factors.universes import sp500


@pytest.mark.parametrize(
    ("codes", "source", "source_date", "degraded"),
    [
        (["AAPL"], "wikipedia", sp500.CONSTITUENT_SOURCE_DATE, False),
        ([], "hand-picked fallback", None, True),
    ],
)
def test_sp500_source_date_matches_the_roster(
    monkeypatch: pytest.MonkeyPatch,
    codes: list[str],
    source: str,
    source_date: str | None,
    degraded: bool,
) -> None:
    """SP500 metadata never assigns Wikipedia's date to a fallback list."""

    class _Loader:
        def fetch(self, *_args, **_kwargs) -> dict:
            return {}

    monkeypatch.setattr(sp500, "fetch_constituents", lambda: (codes, {}))
    monkeypatch.setattr("src.market_data.get_loader", lambda _source: _Loader)

    panel = sp500.load_panel("2024-01-01", "2024-01-31")

    assert panel["_meta"]["constituent_source"] == source
    assert panel["_meta"]["constituent_source_date"] == source_date
    assert panel["_meta"]["degraded"] is degraded
