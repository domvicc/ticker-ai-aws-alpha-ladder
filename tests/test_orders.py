"""Order checks against a fake Alpaca. No connection."""

from datetime import date, datetime, timedelta
from types import SimpleNamespace as Thing
from zoneinfo import ZoneInfo

import pytest

from alpha_ladder import __main__ as cli
from alpha_ladder import broker, forward, orders, state
from alpha_ladder.strategy import load_config

CONFIG = load_config() | {"exit": {"hold_sessions": 10, "early_check": {"after_sessions": 5, "min_gain": 0.0}}}
TRADING = load_config("trading") | {"starting_money": 10_000, "buying": True}
MONDAY = datetime(2027, 1, 4, 20, tzinfo=ZoneInfo("America/New_York"))
PRICES = {"SPY": 700.0, "AAA": 20.0, "BBB": 50.0}


class Refused(Exception):
    status_code = 403


class FakeAlpaca:
    """Keeps orders until fill() runs the next auctions."""

    mode = "paper"

    def __init__(self, now=MONDAY):
        self.now, self.placed, self.shares, self.problem, self.other_cash = now, {}, {}, {}, 1e6

    def clock(self):
        day = self.now.replace(hour=0, minute=0)
        opens = [day + timedelta(days=i, hours=9, minutes=30) for i in range(5) if (day + timedelta(days=i)).weekday() < 5]
        return Thing(timestamp=self.now, next_open=next(t for t in opens if t > self.now),
                     next_close=next(t for t in (o + timedelta(hours=6, minutes=30) for o in opens) if t > self.now))

    def account(self):
        return Thing(non_marginable_buying_power=str(self.other_cash))

    def positions(self):
        busy = lambda s: sum(float(o.qty) for o in self.placed.values()
                             if o.symbol == s and o.side == "sell" and o.status.value == "accepted")
        return [Thing(symbol=s, qty=str(n), qty_available=str(n - busy(s)), current_price=str(PRICES[s]))
                for s, n in self.shares.items() if n]

    def price(self, symbol):
        return PRICES[symbol]

    def find(self, order_id):
        return self.placed.get(order_id)

    def market(self, symbol, side, qty, *, tif, client_order_id):
        problem = self.problem.pop(symbol, None)
        if problem != "lost reply" and problem:
            raise problem
        if client_order_id in self.placed:
            raise Refused("client_order_id must be unique")
        self.placed[client_order_id] = order = Thing(id=client_order_id, symbol=symbol, side=side, qty=qty, tif=tif,
                                                     status=Thing(value="accepted"), filled_qty="0", filled_avg_price=None)
        if problem:
            raise ConnectionError(problem)
        return order

    def cancel(self, order):
        order.status = Thing(value="canceled")

    def wait(self, order, timeout):
        return order

    def fill(self, part=1.0, skip=()):
        for o in self.placed.values():
            if o.status.value == "accepted":
                done = 0 if o.symbol in skip else int(o.qty * part)
                self.shares[o.symbol] = self.shares.get(o.symbol, 0) + done * (1 if o.side == "buy" else -1)
                o.filled_qty, o.filled_avg_price = str(done), str(PRICES[o.symbol]) if done else None
                o.status = Thing(value="filled" if done == o.qty else "canceled")
        assert min(self.shares.values(), default=0) >= 0, "a short position was opened"


def trade(symbol="AAA", status="pending", shares=25, signal_date="2027-01-04", **changes):
    return dict.fromkeys(forward.FIELDS, "") | {"symbol": symbol, "signal_date": signal_date, "status": status,
                                                "shares": shares} | changes


def held(**changes):
    return trade(status="open", sessions=1, buy_price=20.0, last_price=20.0, stock_return=0.0) | changes


def evening(alpaca, ledger, *rows, days=0, fresh=True, preview=False, **trading):
    alpaca.now += timedelta(days=days)
    orders.reconcile(alpaca, ledger)
    return orders.Desk(alpaca, ledger, CONFIG, TRADING | trading, preview, lambda _: None).run(list(rows), fresh)


def sent(alpaca):
    return [(o.side, o.qty, o.symbol, o.tif) for o in alpaca.placed.values()]


def bought():
    """25 AAA bought on Tuesday morning. The rest of the money is in SPY."""
    alpaca, ledger = FakeAlpaca(), []
    evening(alpaca, ledger, trade())
    alpaca.fill()
    return alpaca, ledger


def test_first_evening_buys_the_signal_and_puts_the_rest_in_spy():
    alpaca, ledger = bought()
    assert sent(alpaca) == [("buy", 25, "AAA", "opg"), ("buy", 13, "SPY", "opg")]
    orders.reconcile(alpaca, ledger)
    assert orders.holdings(ledger) == {("AAA", "2027-01-04"): 25, ("SPY", ""): 13}
    assert orders.cash(ledger, TRADING) == 10_000 - 500 - 9_100
    assert orders.value(ledger, {p.symbol: p for p in alpaca.positions()}, TRADING) == 10_000


def test_running_twice_sends_nothing_twice():
    alpaca, ledger = FakeAlpaca(), []
    evening(alpaca, ledger, trade())
    before = sent(alpaca)
    assert evening(alpaca, ledger, trade()) == ["No orders to send."] and sent(alpaca) == before


def test_spy_is_sold_to_pay_for_a_new_signal():
    alpaca, ledger = bought()
    evening(alpaca, ledger, held(), trade("BBB", shares=15, signal_date="2027-01-05"), days=1)
    assert sent(alpaca)[2:] == [("sell", 1, "SPY", "opg"), ("buy", 15, "BBB", "opg")]
    alpaca.fill()
    orders.reconcile(alpaca, ledger)
    assert orders.cash(ledger, TRADING) == 400 + 700 - 750


def test_new_signal_replaces_a_waiting_spy_purchase():
    alpaca, ledger = FakeAlpaca(), []
    evening(alpaca, ledger)
    assert sent(alpaca) == [("buy", 13, "SPY", "opg")]
    evening(alpaca, ledger, trade())
    assert sent(alpaca)[1:] == [("buy", 25, "AAA", "opg"), ("buy", 13, "SPY", "opg")]
    assert [r["status"] for r in ledger] == ["canceled", "accepted", "accepted"]


@pytest.mark.parametrize("row, tif", [(held(sessions=5, stock_return=-0.1), "opg"), (held(sessions=9, stock_return=0.1), "cls")])
def test_scheduled_sales(row, tif):
    alpaca, ledger = bought()
    evening(alpaca, ledger, row, days=1)
    assert sent(alpaca)[2:] == [("sell", 25, "AAA", tif)]
    alpaca.fill()
    evening(alpaca, ledger, row | {"status": "closed"}, days=1)
    assert ("AAA", "2027-01-04") not in orders.holdings(ledger)
    assert [s for s in sent(alpaca) if s[2] == "AAA"] == [("buy", 25, "AAA", "opg"), ("sell", 25, "AAA", tif)]


def test_a_sale_missed_on_an_earlier_evening_is_sent_at_the_next_open():
    alpaca, ledger = bought()
    evening(alpaca, ledger, held(status="closed", sessions=6), days=3)
    assert sent(alpaca)[2:] == [("sell", 25, "AAA", "opg")]


def test_an_unfilled_or_partly_filled_sale_is_sent_again_for_the_rest():
    alpaca, ledger = bought()
    row = held(sessions=9, stock_return=0.1)
    evening(alpaca, ledger, row, days=1)
    alpaca.fill(part=0.4)
    evening(alpaca, ledger, row | {"status": "closed"}, days=1)
    assert sent(alpaca)[3:] == [("sell", 15, "AAA", "opg")]


def test_shares_of_other_projects_are_never_sold():
    alpaca, ledger = bought()
    alpaca.shares["AAA"] += 100
    alpaca.shares["BBB"] = 40
    evening(alpaca, ledger, held(status="closed"), trade("BBB", "closed", 40), days=1)
    assert [s for s in sent(alpaca)[2:] if s[0] == "sell"] == [("sell", 25, "AAA", "opg")]


def test_a_sale_never_exceeds_what_the_account_holds():
    alpaca, ledger = bought()
    alpaca.shares["AAA"] = 10
    lines = evening(alpaca, ledger, held(status="closed"), days=1)
    assert ("sell", 10, "AAA", "opg") in sent(alpaca) and any(line.startswith("CHECK AAA") for line in lines)
    alpaca.fill()


def test_a_missed_buy_is_never_made_later():
    alpaca, ledger = FakeAlpaca(), []
    evening(alpaca, ledger, trade())
    alpaca.fill(skip=["AAA"])
    evening(alpaca, ledger, trade(), days=1)   # prices are late, so the log still says pending
    evening(FakeAlpaca(MONDAY + timedelta(days=1)), late := [], trade())
    assert [s for s in sent(alpaca) if s[2] == "AAA"] == [("buy", 25, "AAA", "opg")]
    assert not [r for r in late if r["symbol"] == "AAA"]


def test_a_signal_before_a_holiday_is_bought_at_the_next_real_open():
    thursday = trade(signal_date="2026-12-31")   # the market is closed on Friday 1 January
    for closed, count in ((set(), 0), ({"2027-01-01"}, 1)):
        alpaca = FakeAlpaca(datetime(2027, 1, 4, 8, tzinfo=ZoneInfo("America/New_York")))
        orders.Desk(alpaca, ledger := [], CONFIG, TRADING, False, lambda _: None, closed).run([thursday], True)
        assert [r["session"] for r in ledger if r["symbol"] == "AAA"] == ["2027-01-04"] * count


def test_holidays_come_from_the_calendar():
    sessions = [date(2026, 12, 31), *(date(2027, 1, d) for d in (4, 5, 6, 7, 8, 11, 12, 13)), *(date(2026, 12, d) for d in range(22, 31) if d != 25)]
    fake = Thing(client=Thing(get_calendar=lambda request: [Thing(date=d) for d in sessions]))
    assert broker.holidays(fake, date(2027, 1, 3)) == {"2026-12-25", "2027-01-01"}


def test_nothing_is_sent_while_alpaca_would_refuse_it():
    alpaca, ledger = FakeAlpaca(MONDAY.replace(hour=17)), []
    assert "after 7:00 PM ET" in evening(alpaca, ledger, trade())[0] and not ledger and not alpaca.placed


@pytest.mark.parametrize("day, clock_time, at, expected", [
    (4, (9, 27), "open", "2027-01-04"), (4, (9, 28), "open", None), (4, (18, 59), "open", None), (4, (19, 0), "open", "2027-01-05"),
    (4, (15, 49), "close", "2027-01-04"), (4, (15, 50), "close", None), (8, (19, 0), "open", "2027-01-11"), (9, (12, 0), "open", None)])
def test_order_windows(day, clock_time, at, expected):
    now = datetime(2027, 1, day, *clock_time, tzinfo=ZoneInfo("America/New_York"))
    assert broker.session_for(FakeAlpaca(now).clock(), at) == expected


def test_a_refused_order_does_not_stop_the_others_and_can_be_retried():
    alpaca, ledger = FakeAlpaca(), []
    alpaca.problem["AAA"] = Refused("not allowed")
    lines = evening(alpaca, ledger, trade(), trade("BBB", shares=10))
    assert "REFUSED" in lines[0] and ("buy", 10, "BBB", "opg") in sent(alpaca)
    evening(alpaca, ledger, trade(), trade("BBB", shares=10))
    assert ("buy", 25, "AAA", "opg") in sent(alpaca) and len([s for s in sent(alpaca) if s[2] == "BBB"]) == 1


def test_a_lost_reply_never_leads_to_a_second_order():
    alpaca, ledger = FakeAlpaca(), []
    alpaca.problem["AAA"] = "lost reply"
    assert "UNCONFIRMED" in evening(alpaca, ledger, trade())[0]
    evening(alpaca, ledger, trade())
    assert len([s for s in sent(alpaca) if s[2] == "AAA"]) == 1 and ledger[0]["status"] == "accepted"


def test_a_lost_connection_is_retried_once_alpaca_has_no_such_order():
    alpaca, ledger = FakeAlpaca(), []
    alpaca.problem["AAA"] = ConnectionError("down")
    evening(alpaca, ledger, trade())
    assert ledger[0]["status"] == "unconfirmed"
    evening(alpaca, ledger, trade())
    assert ledger[0]["status"] == "not sent" and len([s for s in sent(alpaca) if s[2] == "AAA"]) == 1


def test_a_lost_record_does_not_buy_again():
    alpaca = FakeAlpaca()
    evening(alpaca, [], trade())
    evening(alpaca, found := [], trade())
    evening(alpaca, found, trade())
    assert len([s for s in sent(alpaca) if s[2] == "AAA"]) == 1


def test_orders_are_saved_before_they_are_sent():
    alpaca, seen = FakeAlpaca(), []
    orders.Desk(alpaca, [], CONFIG, TRADING, False, lambda ledger: seen.append((ledger[-1]["status"], len(alpaca.placed)))).run([trade()], True)
    assert seen[0] == ("sending", 0)


def test_buys_stay_within_this_projects_money_and_the_accounts_cash():
    alpaca, ledger = FakeAlpaca(), []
    evening(alpaca, ledger, trade(shares=10_000), trade("BBB", shares=10_000))
    assert sent(alpaca) == [("buy", 485, "AAA", "opg")]
    alpaca, ledger = FakeAlpaca(), []
    alpaca.other_cash = 300
    evening(alpaca, ledger, trade())
    assert sent(alpaca) == [("buy", 14, "AAA", "opg")]


def test_buying_switch_and_stale_prices():
    alpaca, ledger = bought()
    lines = evening(alpaca, ledger, held(status="closed"), trade("BBB", signal_date="2027-01-05"), days=1, buying=False)
    assert sent(alpaca)[2:] == [("sell", 25, "AAA", "opg")] and any("Buying is off" in line for line in lines)
    alpaca = FakeAlpaca()
    assert evening(alpaca, [], fresh=False)[0].startswith("WAIT 13 SPY") and not alpaca.placed


def test_preview_changes_nothing():
    alpaca, ledger = FakeAlpaca(), []
    lines = evening(alpaca, ledger, trade(), preview=True)
    assert len(lines) == 2 and all("preview" in line for line in lines) and not ledger and not alpaca.placed


def test_a_split_is_flagged():
    alpaca, ledger = bought()
    lines = evening(alpaca, ledger, held(last_price=10.0, stock_return=0.0), days=1)
    assert any("split" in line for line in lines)


def test_record_survives_a_restart(tmp_path):
    alpaca, ledger = bought()
    orders.reconcile(alpaca, ledger)
    orders.save(ledger, state.Folder(tmp_path))
    loaded = orders.load(state.Folder(tmp_path))
    assert orders.holdings(loaded) == orders.holdings(ledger) and orders.cash(loaded, TRADING) == orders.cash(ledger, TRADING)
    assert orders.load(state.Folder(tmp_path / "none")) == []


def test_a_problem_midway_still_shows_what_was_sent(capsys):
    alpaca, ledger = bought()
    orders.reconcile(alpaca, ledger)
    alpaca.now += timedelta(days=1)
    alpaca.account = lambda: 1 / 0
    problems = cli.send_orders(alpaca, ledger, [held(status="closed")], True, CONFIG, TRADING, True, None)
    output = capsys.readouterr().out
    assert "SELL 25 AAA" in output and "STOPPED: ZeroDivisionError" in output and "STOPPED" in problems[0]


def test_without_alpaca_nothing_is_logged(monkeypatch, tmp_path):
    def fail(*_):
        raise ConnectionError("no login")
    monkeypatch.setattr(broker, "connect", fail)
    monkeypatch.setattr(forward, "save", lambda *_: pytest.fail("saved"))
    with pytest.raises(SystemExit, match="nothing was logged or sent"):
        cli.run_daily(Thing(profile="", region="", preview=False, state=str(tmp_path)), CONFIG)
