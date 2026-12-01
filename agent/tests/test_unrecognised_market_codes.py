"""A backtest refuses a code no market rule recognises.

The engine applies one market's trading rules, picked from the code. A code no
routing rule matched (``BHP.AX``, ``BRK.B``, a bare ``0700``) used to fall
through to a default: a local dataset ran under that market's T+1, band and lot
rules while the same code ran on US rules under ``yfinance``. Both runs
succeeded, so nothing told the user.

This branch carries only US/Canada markets, so the refusal message offers the
US/CA spellings (``AAPL`` / ``BRK-B.US``, ``TD.TO`` / ``SHOP.TO`` / ``PNG.V``,
and the ``^GSPC`` index). Foreign suffixes such as ``.AX`` or ``.HK`` are simply
unrecognised here.
"""

from __future__ import annotations

import json

import pandas as pd
import pytest

from backtest.runner import BacktestConfigSchema

_DATES = {"start_date": "2026-01-01", "end_date": "2026-03-01"}

# Every example the refusal message offers must itself be accepted.
_MESSAGE_EXAMPLES = (
    "AAPL", "BRK-B.US", "TD.TO", "SHOP.TO", "PNG.V", "^GSPC",
)


@pytest.mark.parametrize(
    "codes, refused",
    [
        (["BHP.AX"], "BHP.AX"),
        (["local:BHP.AX"], "local:BHP.AX"),
        (["AAPL.US", "BRK.B"], "BRK.B"),
        (["0700"], "0700"),
    ],
)
def test_an_unrecognised_code_is_refused(codes: list[str], refused: str) -> None:
    with pytest.raises(ValueError, match="no market rule recognises") as caught:
        BacktestConfigSchema(codes=codes, **_DATES)
    assert refused in str(caught.value)


@pytest.mark.parametrize(
    "code", ["AAPL.US", "local:SHOP.TO", "  TD.TO ", "BRK-B.US", "local:^GSPC"]
)
def test_supported_spellings_and_padded_codes_are_accepted(code: str) -> None:
    assert BacktestConfigSchema(codes=[code], **_DATES).codes == [code]


@pytest.mark.parametrize("code", ["600519.SH", "00700.HK", "VOD.L", "BTC-USDT"])
def test_a_foreign_market_code_is_refused(code: str) -> None:
    """Markets outside US/Canada have no rule here, so they are refused."""
    with pytest.raises(ValueError, match=f"no market rule recognises {code}"):
        BacktestConfigSchema(codes=[code], **_DATES)


def test_every_example_in_the_refusal_is_accepted() -> None:
    with pytest.raises(ValueError) as caught:
        BacktestConfigSchema(codes=["BHP.AX"], **_DATES)
    for code in _MESSAGE_EXAMPLES:
        assert code in str(caught.value), code
        BacktestConfigSchema(codes=[code], **_DATES)


def test_a_local_dataset_under_an_unrecognised_code_is_refused_before_any_run(
    tmp_path, monkeypatch, capsys
) -> None:
    """End to end: this dataset used to load and run under a foreign market's rules."""
    import dotenv

    import backtest.loaders.local_loader as local_loader
    from backtest import runner

    dates = pd.date_range("2026-01-01", periods=40, freq="B")
    prices = tmp_path / "prices.csv"
    pd.DataFrame(
        {"date": dates, "open": 10.0, "high": 10.1, "low": 9.9, "close": 10.0, "volume": 1e9}
    ).to_csv(prices, index=False)
    bridge = tmp_path / "bridge.json"
    bridge.write_text(json.dumps({"sources": [{"symbol": "BHP.AX", "type": "csv", "path": str(prices)}]}))
    monkeypatch.setattr(local_loader, "_CONFIG_PATH", bridge)
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *args, **kwargs: False)
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(tmp_path))
    run = tmp_path / "run"
    (run / "code").mkdir(parents=True)
    (run / "code" / "signal_engine.py").write_text(
        "import pandas as pd\nclass SignalEngine:\n"
        "    def generate(self, data_map):\n"
        "        return {code: pd.Series(1.0, index=frame.index) for code, frame in data_map.items()}\n"
    )
    (run / "config.json").write_text(
        json.dumps(
            {
                "source": "local",
                "codes": ["local:BHP.AX"],
                "start_date": str(dates[0].date()),
                "end_date": str(dates[-1].date()),
            }
        )
    )

    with pytest.raises(SystemExit) as exited:
        runner.main(run)

    assert exited.value.code == 1
    error = json.loads(capsys.readouterr().out.strip().splitlines()[-1])["error"]
    assert "no market rule recognises local:BHP.AX" in error
    assert not (run / "artifacts").exists()
