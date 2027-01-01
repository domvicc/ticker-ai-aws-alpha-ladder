"""Rule, portfolio and sizing checks on hand-computed cases."""

import csv
import inspect
import re

import polars as pl
import pytest

from alpha_ladder import broker, orders
from alpha_ladder.backtest import daily_returns, performance, report, trade_returns
from alpha_ladder.ladder import next_rung
from alpha_ladder.strategy import ROOT, load_config, plan, position_weight, qualified

CONFIG = load_config()
FREE = {"cost_per_side": 0.0, "margin_rate": 0.0}
SHORT_HOLD = CONFIG | {"exit": {"hold_sessions": 2}}
CHECKED = CONFIG | {"exit": {"hold_sessions": 4, "early_check": {"after_sessions": 2, "min_gain": 0.0}}}


def signal(symbol="AAA", returns=(0.10, 0.20), **changes):
    row = {"symbol": symbol, "signal_date": "2020-01-02", "signal_close": 20.0, "open_gap": 0.15,
           "relative_volume": 6.0, "average_dollar_volume": 1e7, "surprise_percent": 30.0,
           "days_to_cover": 2.0} | changes
    if not returns:
        return [row | {"session": None, "session_date": None, "session_return": None}]
    return [row | {"session": float(i), "session_date": f"2020-01-{2 + i:02}", "session_return": r}
            for i, r in enumerate(returns, 1)]


def frame(*groups):
    return pl.DataFrame([row for group in groups for row in group], infer_schema_length=None)


def index(*returns):
    dates = [f"2020-01-{3 + i:02}" for i in range(len(returns))]
    return pl.DataFrame({"session_date": dates, "session_return": returns})


@pytest.mark.parametrize("changes", [
    {"surprise_percent": 19.9}, {"open_gap": 0.12}, {"relative_volume": 4.9}, {"days_to_cover": 5.0},
    {"days_to_cover": None}, {"signal_close": 3.99}, {"average_dollar_volume": 1.9e6},
])
def test_rejected_signals(changes):
    assert qualified(frame(signal(), signal("BBB", **changes)), CONFIG)["symbol"].unique().to_list() == ["AAA"]


def test_trade_compounds_and_incomplete_trades_are_left_out():
    rows = frame(signal(), signal("BBB", returns=(0.5,)))
    assert trade_returns(rows, SHORT_HOLD) == [("2020-01-02", "AAA", pytest.approx(0.32))]


def test_query_floors_do_not_hide_signals_the_rule_wants():
    sql, rule = (ROOT / "sql" / "signals.sql").read_text(encoding="utf-8"), CONFIG["signal"]
    for pattern, key in ((r"s\.prev_ac - 1 >= ([\d.]+)", "min_open_gap"), (r"s\.v >= ([\d.]+) \*", "min_relative_volume"),
                         (r"surprisePercentage >= ([\d.]+)", "min_surprise_percent"), (r"s\.c >= ([\d.]+)", "min_close"),
                         (r"s\.dv20 >= ([\d.]+)", "min_average_dollar_volume")):
        assert float(re.search(pattern, sql).group(1)) <= rule[key], key


def priced(symbol, returns, opens, closes):
    """A signal with prices, needed when a trade can sell at an open."""
    return [row | {"session_open": o, "session_close": c}
            for row, o, c in zip(signal(symbol, returns), opens, closes)]


# Down 10% after two sessions, then opens 5% higher and closes 20% higher in the third.
WEAK = priced("BAD", (0.0, -0.10, 0.20, 0.50), (20.0, 20.0, 18.9, 21.6), (20.0, 18.0, 21.6, 32.4))
FLAT = priced("FLAT", (0.10, 1 / 1.1 - 1, 0.20, 0.0), (20.0, 22.0, 20.0, 24.0), (22.0, 20.0, 24.0, 24.0))


def test_early_check_sells_a_losing_trade_at_the_next_open():
    results = {symbol: result for _, symbol, result in trade_returns(frame(WEAK, FLAT), CHECKED)}
    assert results == {"BAD": pytest.approx(0.90 * 1.05 - 1), "FLAT": pytest.approx(0.20)}   # unchanged is not weak
    assert trade_returns(frame(WEAK[:3], FLAT), CHECKED) == [("2020-01-02", "FLAT", pytest.approx(0.20))]


def test_early_sale_is_charged_once_and_then_earns_the_index():
    cost = {"cost_per_side": 0.01, "margin_rate": 0.0}
    days = daily_returns(frame(WEAK), index(0.0, 0.0, 0.0, 0.03), CHECKED, cost)
    assert [d[1] for d in days] == pytest.approx([-0.002, 0.2 * -0.10, 0.2 * (0.05 - 0.01), 0.03])


def test_plan_sells_at_the_open_after_a_failed_check():
    def actions(rows):
        return dict(plan(frame(*rows), 10_000, CHECKED).select("symbol", "action").rows())
    assert actions([WEAK[:1], FLAT[:1]]) == {"BAD": "hold", "FLAT": "hold"}
    assert actions([WEAK[:2], FLAT[:2]]) == {"BAD": "SELL at open", "FLAT": "hold"}
    assert actions([WEAK[:3], FLAT[:3]]) == {"FLAT": "SELL at close"}


def test_idle_cash_earns_the_index():
    days = daily_returns(frame(signal()), index(0.01, 0.01, 0.01), SHORT_HOLD, FREE)
    assert [d[1] for d in days] == pytest.approx([0.2 * 0.10 + 0.8 * 0.01, 0.2 * 0.20 + 0.8 * 0.01, 0.01])


def test_costs_are_charged_on_entry_and_exit():
    cost = {"cost_per_side": 0.01, "margin_rate": 0.0}
    days = daily_returns(frame(signal(returns=(0.0, 0.0))), index(0.0, 0.0), SHORT_HOLD, cost)
    assert [d[1] for d in days] == pytest.approx([-0.002, -0.002])


def test_exposure_limit_and_margin_interest():
    assert position_weight(0, CONFIG["sizing"]) == 0
    assert position_weight(3, CONFIG["sizing"]) == 0.20
    assert position_weight(10, CONFIG["sizing"]) == pytest.approx(0.10)
    levered = SHORT_HOLD | {"sizing": CONFIG["sizing"] | {"fraction_per_position": 1.5, "max_gross_exposure": 1.5}}
    days = daily_returns(frame(signal(returns=(0.0, 0.0))), index(0.0, 0.0), levered, FREE | {"margin_rate": 0.252})
    assert days[0][1] == pytest.approx(-0.5 * 0.001)


def test_performance():
    result = performance([0.5, -0.5, 0.2])
    assert result["growth"] == pytest.approx(0.9)
    assert result["max_drawdown"] == pytest.approx(-0.5)


def test_report_covers_only_periods_with_data():
    rows = report(frame(signal()), index(0.01, 0.01, 0.01), SHORT_HOLD)
    assert {row["period"] for row in rows} == {"2018-2021"} and rows[0]["completed_trades"] == 1


def test_plan_actions():
    hold = CONFIG["exit"]["hold_sessions"]
    rows = frame(signal("NEW", returns=()), signal("MID"), signal("END", returns=(0.0,) * (hold - 1)),
                 signal("OLD", returns=(0.0,) * hold))
    result = plan(rows, 10_000, CONFIG)
    assert dict(result.select("symbol", "action").rows()) == {
        "NEW": "BUY at open", "MID": "hold", "END": "SELL at close"}
    assert result["target_dollars"].to_list() == [2000.0] * 3


def test_ladder():
    ladder = load_config("ladder")
    good = [0.15, -0.05] * 25
    assert next_rung(0, good, [0.001] * 60, ladder) == 1
    assert next_rung(0, good[:39], [0.001] * 60, ladder) == 0
    assert next_rung(3, good, [0.001] * 60, ladder) == 3
    assert next_rung(2, good, [-0.1] * 3, ladder) == 1


def test_2026_result_would_not_be_promoted():
    with (ROOT / "research" / "holdout_2026_trades.csv").open(encoding="utf-8") as source:
        rows = list(csv.DictReader(source))
    done = [float(r["excess_return"]) for r in rows if r["status"] == "complete"]
    assert (len(rows), len(done)) == (63, 53)
    assert sum(done) / len(done) == pytest.approx(-0.0365, abs=0.002)   # source values are rounded to 1%
    assert next_rung(0, done, [0.0], load_config("ladder")) == 0


def test_strategy_is_long_only():
    assert CONFIG["direction"] == "long"
    source = inspect.getsource(broker) + inspect.getsource(orders)
    assert '"live"' not in source and 'alpaca("paper")' in source
    assert source.count(".market(") == 1   # every order goes through _send, and every sale through the check in _sell
    assert inspect.getsource(orders.Desk._sell).count('"sell"') == source.count('_send(key, "sell"') == 1
