"""Strength checks on hand-made cases. No connection."""

import argparse
from datetime import date, timedelta

import polars as pl
import pytest

from alpha_ladder import __main__ as cli
from alpha_ladder import extract, forward, sources, state, strength
from alpha_ladder.strategy import ROOT, load_config

STRATEGY = load_config() | {"exit": {"hold_sessions": 3, "early_check": {"after_sessions": 1, "min_gain": 0.0}}}
SETTINGS = load_config("strength") | {"neighbors": 2, "recent_signals": 2}
SIGNAL = {"signal_close": 20.0, "open_gap": 0.15, "relative_volume": 6.0, "surprise_percent": 30.0, "days_to_cover": 2.0,
          "average_dollar_volume": 1e7}


def bars(symbol, days, event_day=None):
    """Flat prices with a daily range of 4%, and a wild bar from the event day onward."""
    start, rows = date(2024, 1, 1), []
    for i in range(days):
        day = (start + timedelta(days=i)).isoformat()
        wild = event_day is not None and day >= event_day
        rows.append((symbol, day, 100.0, 300.0 if wild else 102.0, 98.0, 250.0 if wild else 100.0, 250.0 if wild else 100.0,
                     9e9 if wild else 1e6, 1.0))
    return pl.DataFrame(rows, schema=["symbol", "session_date", *strength.BARS], orient="row")


def test_readings_use_nothing_from_the_event_day_onward():
    pytest.importorskip("ticker_ai_calcs")
    event = "2024-10-01"
    events = pl.DataFrame({"symbol": ["AAA"], "signal_date": [event]})
    quiet = strength.measure(events, pl.concat([bars("AAA", 300), bars("SPY", 300)]), "SPY")
    wild = strength.measure(events, pl.concat([bars("AAA", 300, event), bars("SPY", 300, event)]), "SPY")
    assert quiet.equals(wild)
    assert quiet["volatility"][0] == pytest.approx(0.04) and quiet["volume_5_60"][0] == pytest.approx(1)
    day_before = strength.measure(events, pl.concat([bars("AAA", 300, "2024-09-30"), bars("SPY", 300)]), "SPY")
    assert day_before["volatility"][0] > 0.04   # the last session before the event does count


def test_the_query_stops_before_the_event():
    assert "b.d < e.event" in (ROOT / "sql" / "history.sql").read_text(encoding="utf-8")
    events = pl.DataFrame({"symbol": ["AAA"], "signal_date": ["2026-03-02"]})
    assert strength.windows(events, SETTINGS) == [{"symbol": "AAA", "start": "2025-01-06", "event": "2026-03-02"}]


def trade(symbol, event, returns, opens, closes):
    days = [f"2026-01-{int(event[-2:]) + i:02}" for i in range(1, len(returns) + 1)]
    return [SIGNAL | {"symbol": symbol, "signal_date": event, "session": float(i), "session_date": d, "session_return": r,
                      "session_open": o, "session_close": c}
            for i, (d, r, o, c) in enumerate(zip(days, returns, opens, closes), 1)]


HELD = trade("HELD", "2026-01-05", (0.10, 0.10, 0.10), (20.0, 22.0, 24.2), (22.0, 24.2, 26.62))
SOLD = trade("SOLD", "2026-01-05", (-0.10, 0.20, 0.50), (20.0, 18.9, 21.6), (18.0, 21.6, 32.4))   # sells at 18.9
INDEX = pl.DataFrame({"session_date": ["2026-01-06", "2026-01-07", "2026-01-08"], "session_return": [0.5, 0.04, 0.01],
                      "open_to_close": [0.02, 0.03, 0.5]})


def test_outcomes_follow_the_exits_and_finish_together():
    result = strength.outcomes(pl.DataFrame(HELD + SOLD), INDEX, STRATEGY).sort("symbol")
    assert result["excess"].to_list() == [pytest.approx(1.1 ** 3 - 1.02 * 1.04 * 1.01),
                                          pytest.approx(0.90 * 1.05 - 1.02 * 1.04 / 1.03)]
    assert result["finished"].to_list() == ["2026-01-08"] * 2
    assert strength.outcomes(pl.DataFrame(HELD[:2]), INDEX, STRATEGY).is_empty()


def past(symbol, event, volatility, excess, finished):
    return SIGNAL | dict.fromkeys(strength.READINGS) | {"symbol": symbol, "signal_date": event, "volatility": volatility,
                                                        "excess": excess, "finished": finished}


def test_score_uses_only_similar_trades_that_had_finished():
    library = pl.DataFrame([
        past("A", "2025-01-01", 0.10, 0.50, "2025-04-01"), past("B", "2025-01-02", 0.11, 0.40, "2025-04-01"),
        past("C", "2025-01-03", 0.50, 0.00, "2025-04-01"), past("D", "2025-01-04", 0.51, -0.20, "2025-04-01"),
        past("LATE", "2025-04-20", 0.10, -0.90, "2025-07-01"),   # still open when the next signals arrive
        past("CALM", "2025-05-01", 0.10, None, None), past("WILD", "2025-05-02", 0.52, None, None),
        past("LAST", "2025-05-03", 0.10, None, None)], infer_schema_length=None)
    rated = {r["symbol"]: r for r in strength.rate(library, STRATEGY, SETTINGS).iter_rows(named=True)}
    assert rated["A"]["lookalike"] is None   # nothing had finished yet
    assert (rated["CALM"]["lookalike"], rated["WILD"]["lookalike"]) == (1.0, 0.0)
    assert rated["LATE"]["strength"] is None and rated["WILD"]["strength"] == 0.0
    assert rated["LAST"]["strength"] == 0.75   # above WILD and level with CALM


def test_refresh_measures_only_new_events_and_keeps_old_ones(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(strength, "measure", lambda events, history, symbol: events.select(strength.KEY).with_columns(
        *[pl.lit(0.5).alias(name) for name in strength.READINGS]))

    store = state.Folder(tmp_path)

    def update(rows):
        library = strength.refresh(pl.DataFrame(rows), INDEX, lambda new: asked.append(new["symbol"].to_list()), STRATEGY,
                                   SETTINGS, strength.load(store))
        strength.save(library, store)
        return library
    assert update(HELD[:2])["excess"].to_list() == [None]
    assert update(HELD)["excess"].null_count() == 0
    later = [row | {"symbol": "NEW", "signal_date": "2026-01-06"} for row in HELD]
    assert update(later)["symbol"].to_list() == ["HELD", "NEW"]
    assert asked == [["HELD"], ["NEW"]]


def test_logged_strength_never_changes(tmp_path):
    old = dict.fromkeys(forward.FIELDS[:-3], "") | {"symbol": "AAA", "signal_date": "2027-01-04", "status": "pending",
                                                  "shares": 5}
    ratings = pl.DataFrame({"symbol": ["AAA"], "signal_date": ["2027-01-04"], "volatility": [0.06], "lookalike": [0.0],
                            "strength": [0.8]})
    rows = forward.add_strength([old], ratings)   # a log from before these columns existed
    forward.save("2027-01-04", rows, state.Folder(tmp_path))
    loaded = forward.load(state.Folder(tmp_path))[1]
    changed = ratings.with_columns(pl.lit(0.9).alias("volatility"), pl.lit(0.9).alias("lookalike"))
    again = forward.add_strength(loaded, changed)[0]
    assert (again["volatility"], again["lookalike"], again["strength"]) == ("0.06", "0.0", "0.8")
    assert "strength 0.80 of 1" in forward.actions(loaded, STRATEGY)[0]
    assert "strength" not in forward.actions([old], STRATEGY)[0]


@pytest.mark.parametrize("problem", [RuntimeError("no connection"), SystemExit("no library")])
def test_a_strength_problem_never_hides_a_buy(monkeypatch, capsys, tmp_path, problem):
    def fail(*_):
        raise problem
    today = date.today().isoformat()
    signals = pl.DataFrame([SIGNAL | {"symbol": "AAA", "signal_date": today} | dict.fromkeys(
        ("session", "session_date", "session_return", "session_open", "session_close"))])
    saved = []
    monkeypatch.setattr(sources, "S3", lambda *_: argparse.Namespace(session=None))
    monkeypatch.setattr(extract, "query_signals", lambda *_: signals)
    monkeypatch.setattr(extract, "query_benchmark", lambda *_: INDEX.with_columns(pl.lit(today).alias("session_date")))
    monkeypatch.setattr(forward, "load", lambda store: (today, []))
    monkeypatch.setattr(forward, "save", lambda started, rows, store: saved.extend(rows))
    monkeypatch.setattr(forward, "in_time", lambda *_: True)
    monkeypatch.setattr(strength, "load", lambda store: INDEX)
    monkeypatch.setattr(cli, "refresh_strength", fail)
    monkeypatch.setattr(cli, "open_account", lambda *_: (None, [], {}, set()))
    monkeypatch.setattr(cli, "send_orders", lambda *_: [])
    monkeypatch.setattr(cli.orders, "save", lambda *_: None)
    problems = cli.run_daily(argparse.Namespace(profile="", region="", preview=False, state=str(tmp_path)), load_config())
    output = capsys.readouterr().out
    assert "BUY  25 AAA" in output and "WARNING: strength" in output and saved[0]["lookalike"] == ""
    assert len(problems) == 1 and "strength is not available" in problems[0]   # so the scheduler hears of it
