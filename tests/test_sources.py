"""The DuckDB queries, run on small Parquet files in the layout of the bucket. No connection."""

import argparse
from datetime import date, timedelta

import polars as pl
import pytest

from alpha_ladder import __main__ as cli
from alpha_ladder import extract, sources
from alpha_ladder.strategy import load_config

START = date(2024, 1, 1)
EVENT = (START + timedelta(days=30)).isoformat()
GOOD = {"usable": True, "session": "2026-12-31"}


def prices(symbol, days=40):
    """Flat at 10 until a gap to 12 on ten times the volume on the event day, then up 1 a day. Newest first, as loaded."""
    rows = []
    for i in range(days):
        close = 10.0 if i < 30 else 12.0 + i - 30
        rows.append({"timestamp": (START + timedelta(days=i)).isoformat(), "symbol": symbol, "open": close, "high": close,
                     "low": close, "close": close, "adjusted_close": close / 2, "volume": 10_000_000 if i == 30 else 1_000_000,
                     "dividend_amount": 0.0, "split_coefficient": 1.0})
    return pl.DataFrame(rows[::-1])


@pytest.fixture
def bucket(tmp_path):
    def save(dataset, name, frame):
        (tmp_path / dataset).mkdir(exist_ok=True)
        frame.write_parquet(tmp_path / dataset / f"{dataset}_{name}_data.parquet")

    names = {"AAA": "Alpha Inc", "AEHR": "Aehr Test Systems", "BC/PB": "Slash Corp", "SPY": None}
    for symbol, name in names.items():
        file = symbol.replace("/", "_")
        save("time_series_adjusted", file, prices(symbol))
        if name:
            save("company_overview", file, pl.DataFrame({"Symbol": [symbol], "AssetType": ["Common Stock"], "Name": [name]}))
            save("earnings_history", file, pl.DataFrame({
                "symbol": [symbol] * 2, "period_type": ["quarterly", "annual"], "reportedDate": [EVENT, None],
                "surprisePercentage": [30.0, None]}))
    for day, cover in (("2024-01-15", 2.5), ("2024-01-31", 9.0)):   # the second is less than 14 days old at the event
        save("finra_short_interest", day, pl.DataFrame({
            "settlementDate": [day] * 3, "symbolCode": ["AAA", "AEHR", "BC/PB"], "daysToCoverQuantity": [cover] * 3}))
    return sources.S3(root=tmp_path.as_posix())


def test_signals(bucket):
    rows = extract.query_signals(START, date(2024, 3, 1), bucket).sort("symbol", "session")
    assert rows["symbol"].unique().sort().to_list() == ["AAA", "BC/PB"]   # a name with "Test" in any case stays out
    first = rows.row(0, named=True)
    assert first == {
        "symbol": "AAA", "signal_date": EVENT, "signal_close": 12.0, "open_gap": pytest.approx(0.2), "relative_volume": 10.0,
        "average_dollar_volume": 1e7, "surprise_percent": 30.0, "short_settlement_date": "2024-01-15", "days_to_cover": 2.5,
        "session": 1.0, "session_date": "2024-02-01", "session_return": 0.0, "session_open": 13.0, "session_close": 13.0}
    assert rows.filter(pl.col("symbol") == "AAA")["session_return"][1] == pytest.approx(14 / 13 - 1)
    assert rows.schema["session"] == pl.Float64 and rows.schema["session_date"] == pl.String


def test_a_signal_without_a_later_session_has_one_blank_row(bucket):
    rows = extract.query_signals(START, date.fromisoformat(EVENT) + timedelta(days=1), bucket)
    assert rows["session"].to_list() == [None, None]


def test_benchmark_and_history(bucket):
    index = extract.query_benchmark("SPY", START, bucket).sort("session_date")
    assert index.height == 40 and index["session_return"][30] == pytest.approx(0.2)
    events = pl.DataFrame({"symbol": ["BC/PB"], "signal_date": [EVENT]})
    bars = extract.query_history(events, load_config("strength"), "SPY", bucket)
    assert set(bars["symbol"]) == {"BC/PB", "SPY"} and bars["session_date"].max() < EVENT
    assert bars.columns == ["symbol", "session_date", "o", "h", "l", "c", "ac", "v", "sc"] and bars.height == 60


def test_volume_keeps_every_digit(bucket, tmp_path):
    prices("SPY").with_columns(pl.lit(123_456_789).alias("volume")).write_parquet(
        tmp_path / "time_series_adjusted" / "time_series_adjusted_SPY_data.parquet")   # a 32-bit float would round this
    bars = extract.query_history(pl.DataFrame({"symbol": ["AAA"], "signal_date": [EVENT]}), load_config("strength"), "SPY", bucket)
    assert set(bars.filter(pl.col("symbol") == "SPY")["v"]) == {123_456_789.0}


def test_unfinished_loads_are_refused():
    records = dict.fromkeys(sources.DATASETS, GOOD)
    assert sources.loaded_session(records) == "2026-12-31"
    for bad in (None, GOOD | {"usable": False}):
        with pytest.raises(SystemExit, match="earnings_history"):
            sources.loaded_session(records | {"earnings_history": bad})


def test_daily_stops_while_prices_are_loading(monkeypatch):
    index = pl.DataFrame({"session_date": ["2027-01-04"]})
    monkeypatch.setattr(sources, "S3", lambda *_: argparse.Namespace(session="2026-12-31"))
    monkeypatch.setattr(extract, "query_signals", lambda *_: None)
    monkeypatch.setattr(extract, "query_benchmark", lambda *_: index)
    monkeypatch.setattr(cli, "open_account", lambda *_: (None, [], {}, set()))
    monkeypatch.setattr(cli.forward, "load", lambda store: (None, []))
    with pytest.raises(SystemExit, match="still being loaded"):
        cli.run_daily(argparse.Namespace(profile="", region="", preview=True, state="unused"), load_config())
