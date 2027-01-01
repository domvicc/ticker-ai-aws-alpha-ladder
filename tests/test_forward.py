"""Forward log checks with hand-computed trades. No connection."""

from datetime import datetime
from zoneinfo import ZoneInfo

import polars as pl
import pytest

from alpha_ladder import forward, state
from alpha_ladder.strategy import load_config

CONFIG = load_config() | {"exit": {"hold_sessions": 2}}
EVENING = datetime(2027, 1, 4, 20, tzinfo=ZoneInfo("America/New_York"))   # a Monday
INDEX = pl.DataFrame({"session_date": ["2027-01-04", "2027-01-05", "2027-01-06"],
                      "session_return": [0.5, 0.5, 0.10], "open_to_close": [0.5, 0.02, 0.5]})


def signals(symbol="AAA", sessions=0, signal_date="2027-01-04"):
    base = {"symbol": symbol, "signal_date": signal_date, "signal_close": 20.0, "open_gap": 0.15,
            "relative_volume": 6.0, "average_dollar_volume": 1e7, "surprise_percent": 30.0, "days_to_cover": 2.0}
    path = [(1.0, "2027-01-05", 0.10, 21.0, 23.1), (2.0, "2027-01-06", 0.20, 24.0, 27.72)][:sessions]
    names = ("session", "session_date", "session_return", "session_open", "session_close")
    return [base | dict(zip(names, values)) for values in path or [(None,) * 5]]


def run(rows, found, now=EVENING, fraction=0.05, config=CONFIG):
    return forward.update("2027-01-04", rows, pl.DataFrame(found, infer_schema_length=None), INDEX, 10_000, fraction,
                          config, now)


def test_full_life_of_a_trade():
    rows = run([], signals())
    assert (rows[0]["status"], rows[0]["shares"]) == ("pending", 25)
    assert forward.actions(rows, CONFIG)[0].startswith("BUY  25 AAA")
    rows = run(rows, signals(sessions=1))
    assert rows[0]["status"] == "open" and rows[0]["buy_price"] == 21.0
    assert rows[0]["difference"] == pytest.approx(0.10 - 0.02)
    assert forward.actions(rows, CONFIG)[0].startswith("SELL 25 AAA")
    rows = run(rows, signals(sessions=2))
    assert rows[0]["status"] == "closed"
    assert rows[0]["difference"] == pytest.approx(1.1 * 1.2 - 1.02 * 1.10)
    assert run(rows, signals("BBB"))[0] == rows[0]


def test_trade_that_fails_the_early_check_sells_at_the_next_open(tmp_path):
    config = CONFIG | {"exit": {"hold_sessions": 3, "early_check": {"after_sessions": 1, "min_gain": 0.0}}}
    first = signals(sessions=1)[0] | {"session_return": -0.10, "session_close": 18.9}
    second = signals(sessions=2)[1] | {"session_return": 0.20, "session_open": 19.845, "session_close": 22.68}
    rows = run(run([], signals(), config=config), [first], config=config)
    assert rows[0]["status"] == "open"
    assert forward.actions(rows, config) == ["SELL 25 AAA at the next open (down after 1 sessions)"]
    forward.save("2027-01-04", rows, state.Folder(tmp_path))
    rows = run(forward.load(state.Folder(tmp_path))[1], [first, second], config=config)
    assert (rows[0]["status"], rows[0]["sessions"], rows[0]["last_price"]) == ("closed", 2, 19.845)
    assert rows[0]["stock_return"] == pytest.approx(0.90 * 1.05 - 1)
    assert rows[0]["spy_return"] == pytest.approx(1.02 * 1.10 / 1.5 - 1, abs=1e-6)   # to the same open
    assert forward.actions(rows, config) == ["Nothing to buy or sell in the next session."]


def test_trade_that_passes_the_early_check_is_held():
    config = CONFIG | {"exit": {"hold_sessions": 3, "early_check": {"after_sessions": 1, "min_gain": 0.0}}}
    rows = run(run([], signals(), config=config), signals(sessions=2), config=config)
    assert rows[0]["status"] == "open" and rows[0]["stock_return"] == pytest.approx(0.32)
    assert forward.actions(rows, config)[0].startswith("SELL 25 AAA at the next close")


def test_late_signals_are_missed_and_old_ones_ignored():
    late = datetime(2027, 1, 5, 9, 28, tzinfo=ZoneInfo("America/New_York"))
    assert run([], signals(), now=late)[0]["status"] == "missed"
    assert run([], signals(signal_date="2026-12-31")) == []


def test_friday_signal_can_be_bought_on_monday():
    now = datetime(2027, 1, 10, 12, tzinfo=ZoneInfo("America/New_York"))
    assert forward.in_time("2027-01-08", now)


def test_a_holiday_is_not_a_missed_open():
    monday = datetime(2027, 1, 4, 8, tzinfo=ZoneInfo("America/New_York"))
    assert forward.in_time("2026-12-31", monday, {"2027-01-01"}) and not forward.in_time("2026-12-31", monday)
    assert not forward.in_time("2026-12-31", monday.replace(hour=10), {"2027-01-01"})


def test_total_stays_within_equity():
    rows = run([], [row for i in range(30) for row in signals(f"S{i:02}")])
    assert sum(r["weight"] for r in rows) == pytest.approx(1, abs=1e-4)
    assert run(rows, signals("NEW"))[-1]["shares"] == 0


def test_save_and_load_keep_progress(tmp_path):
    rows = run(run([], signals()), signals(sessions=1))
    forward.save("2027-01-04", rows, state.Folder(tmp_path))
    started, loaded = forward.load(state.Folder(tmp_path))
    assert started == "2027-01-04"
    closed = run(loaded, signals(sessions=2))
    assert closed[0]["status"] == "closed" and "1 closed" in forward.progress(closed, CONFIG, load_config("ladder"))


def test_stalled_prices_are_flagged():
    rows = run(run([], signals()), signals(sessions=1))
    assert forward.warnings(rows, "2027-01-20") and not forward.warnings(rows, "2027-01-06")


def test_strength_moves_the_size_and_a_missing_one_leaves_it():
    found = [row for name in ("LOW", "MID", "TOP", "NEW") for row in signals(name)]
    strengths = {(name, "2027-01-04"): value for name, value in (("LOW", 0.0), ("MID", 0.5), ("TOP", 1.0), ("NEW", None))}
    rows = forward.update("2027-01-04", [], pl.DataFrame(found, infer_schema_length=None), INDEX, 10_000, 0.05, CONFIG, EVENING,
                          strengths, 0.5)
    assert {r["symbol"]: (r["weight"], r["shares"]) for r in rows} == {
        "LOW": (0.025, 12), "MID": (0.05, 25), "TOP": (0.075, 37), "NEW": (0.05, 25)}
