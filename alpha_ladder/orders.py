"""Turn the forward log into Alpaca paper orders, and keep this project's own record of them.

The account is shared with other projects. So this project's money and shares come from its own record,
orders.csv, and never from the account's totals. Money that is not in a signal is held in the idle symbol.
Long only: a sale can never exceed what the record says this project bought, or what the account holds.
"""

from math import ceil, floor

from alpha_ladder import forward
from alpha_ladder.broker import TIME_IN_FORCE, session_for

FIELDS = ("order_id", "symbol", "signal_date", "side", "at", "session", "shares", "estimate", "status", "filled", "price",
          "sent_at", "note")
FINISHED = {"filled", "canceled", "expired", "rejected", "replaced"}
NEVER_PLACED = {"refused", "not sent"}
BUFFER = 0.03   # room for the price to move before the open
LATER = "not sent, because Alpaca is not taking these orders now. Run daily again after 7:00 PM ET"


def load(store):
    """`store` comes from state.py."""
    return [row | {name: float(row[name] or 0) for name in ("shares", "estimate", "filled", "price")}
            for row in forward.read_csv(store, "orders.csv")]


def save(ledger, store):
    forward.write_csv(store, "orders.csv", FIELDS, ledger)


def _record(row, order):
    row.update(status=order.status.value, filled=float(order.filled_qty or 0), price=float(order.filled_avg_price or 0))


def reconcile(broker, ledger):
    """Bring every unfinished order up to date with Alpaca."""
    for row in ledger:
        if row["status"] not in FINISHED | NEVER_PLACED:
            order = broker.find(row["order_id"])
            if order:
                _record(row, order)
            elif row["status"] in ("sending", "unconfirmed"):
                row["status"] = "not sent"


def _waiting(ledger, side, key=None):
    """Orders that may still fill."""
    return [r for r in ledger if r["side"] == side and r["status"] not in FINISHED | NEVER_PLACED
            and key in (None, (r["symbol"], r["signal_date"]))]


def cash(ledger, trading):
    return trading["starting_money"] + sum(r["filled"] * r["price"] * (1 if r["side"] == "sell" else -1) for r in ledger)


def holdings(ledger):
    """Shares this project holds, by (symbol, signal date). The idle symbol has a blank signal date."""
    held = {}
    for r in ledger:
        key = r["symbol"], r["signal_date"]
        held[key] = held.get(key, 0) + r["filled"] * (1 if r["side"] == "buy" else -1)
    return {key: shares for key, shares in held.items() if shares > 0}


def value(ledger, positions, trading):
    """This project's money: its cash, and its shares at current prices. Shares the account no longer has count as zero."""
    return cash(ledger, trading) + sum(shares * float(positions[symbol].current_price or 0)
                                       for (symbol, _), shares in holdings(ledger).items() if symbol in positions)


class Desk:
    """Sends one evening's orders. With preview=True it only describes them.

    `store(ledger)` saves the record. `problems` holds the lines about orders that should have gone out and did not.
    """

    def __init__(self, broker, ledger, config, trading, preview, store, closed=()):
        self.broker, self.ledger, self.config, self.trading = broker, ledger, config, trading
        self.preview, self.store, self.closed, self.problems = preview, store, closed, []
        self.idle = config["sizing"]["idle_symbol"], ""
        self.clock = broker.clock()
        self.positions = {p.symbol: p for p in broker.positions()}
        self.free = {symbol: float(p.qty_available or 0) for symbol, p in self.positions.items()}
        self.lines = []

    def _problem(self, line):
        self.lines.append(line)
        self.problems.append(line)

    def run(self, rows, fresh):
        """`rows` is the forward log. `fresh` says whether its prices are up to date."""
        log = {(r["symbol"], r["signal_date"]): r for r in rows}
        self._sell_what_is_due(log)
        wanted = self._new_buys(rows)
        if not self.trading["buying"]:
            self.lines.append("Buying is off in config/trading.json. Scheduled sales continue.")
            wanted = []
        self._buy(wanted, fresh)
        return self.lines or ["No orders to send."]

    def _sell_what_is_due(self, log):
        for key, shares in holdings(self.ledger).items():
            if key == self.idle:
                continue
            row = log.get(key)
            if row is None:
                self._problem(f"CHECK {key[0]}: this project holds {shares:g}, but the log has no such trade.")
                continue
            # Compare actual holdings with the log, so that a sale missed on an earlier evening is still sent.
            at = "open" if row["status"] == "closed" else forward.sale_due(row, self.config)
            if row["last_price"] and abs(_split(row) - 1) > 0.2:
                self.lines.append(f"CHECK {key[0]}: it may have split since the purchase. Compare its shares with Alpaca.")
            if at:
                self._sell(key, shares - sum(r["shares"] - r["filled"] for r in _waiting(self.ledger, "sell", key)), at)

    def _sell(self, key, shares, at):
        """Sell up to `shares`. Returns whether all of them are on their way."""
        if shares <= 0:
            return True
        symbol, can = key[0], floor(min(shares, self.free.get(key[0], 0)))
        if can < shares:
            self._problem(f"CHECK {symbol}: {shares:g} to sell, but the account has only {can} free.")
        if can < 1:
            return False
        self.free[symbol] -= can
        return self._send(key, "sell", at, can, float(self.positions[symbol].current_price or 0)) and can >= shares

    def _new_buys(self, rows):
        """Logged signals whose open is still ahead and that have no order yet. A missed buy is never made later."""
        ordered = {(r["symbol"], r["signal_date"]) for r in self.ledger
                   if r["side"] == "buy" and r["status"] not in NEVER_PLACED}
        return [r for r in rows if r["status"] == "pending" and int(r["shares"]) > 0
                and (r["symbol"], r["signal_date"]) not in ordered
                and forward.in_time(r["signal_date"], self.clock.timestamp, self.closed)]

    def _buy(self, wanted, fresh):
        if not session_for(self.clock, "open"):
            for r in wanted:
                self._problem(f"BUY  {r['shares']} {r['symbol']}: {LATER}.")
            return
        if wanted:
            self._release_idle_order()
        price = float(self.positions[self.idle[0]].current_price) if self.idle[0] in self.positions \
            else self.broker.price(self.idle[0])
        held = min(holdings(self.ledger).get(self.idle, 0)
                   - sum(r["shares"] - r["filled"] for r in _waiting(self.ledger, "sell", self.idle)),
                   self.free.get(self.idle[0], 0))
        spare = cash(self.ledger, self.trading) - sum((r["shares"] - r["filled"]) * r["estimate"] * (1 + BUFFER)
                                                      for r in _waiting(self.ledger, "buy"))
        # Other projects may have used the account's cash. This keeps the shared account from borrowing.
        spare = min(spare, float(self.broker.account().non_marginable_buying_power))
        offers = []
        for r in wanted:
            try:
                offers.append((r, self.broker.price(r["symbol"])))
            except Exception as error:
                self._problem(f"CHECK {r['symbol']}: not bought, because Alpaca gave no price. Run daily again. {error}")
        buys = self._fit(offers, spare + max(held, 0) * price * (1 - BUFFER))
        short = _cost(buys) - spare
        if short > 0 and held >= 1:
            if not self._sell(self.idle, min(ceil(short / (price * (1 - BUFFER))), floor(held)), "open"):
                buys = self._fit(offers, spare)
        for row, count, each in buys:
            if count < 1:
                self.lines.append(f"SKIP {row['symbol']}: not enough money for one share.")
            else:
                self._send((row["symbol"], row["signal_date"]), "buy", "open", count, each)
        count = floor((spare - _cost(buys)) / (price * (1 + BUFFER)))
        if count >= 1 and self.trading["buying"] and not _waiting(self.ledger, "sell", self.idle):
            if fresh:
                self._send(self.idle, "buy", "open", count, price)
            else:   # a signal may still turn up that needs the money
                self.lines.append(f"WAIT {count} {self.idle[0]} not bought yet, because prices are out of date. Run daily again later.")

    def _fit(self, offers, money):
        """Reduce buys to what the money covers, in log order."""
        buys = []
        for row, each in offers:
            count = max(min(int(row["shares"]), floor(money / (each * (1 + BUFFER)))), 0)
            money -= count * each * (1 + BUFFER)
            buys.append((row, count, each))
        return buys

    def _release_idle_order(self):
        """A new signal comes before the idle symbol, so cancel any purchase of it that is still waiting."""
        for row in _waiting(self.ledger, "buy", self.idle):
            what = f"CANCEL the waiting purchase of {row['shares']:g} {row['symbol']}, to pay for a new signal"
            if self.preview:
                self.lines.append(f"{what}: preview, not sent.")
                continue
            try:
                order = self.broker.find(row["order_id"])
                self.broker.cancel(order)
                _record(row, self.broker.wait(order, timeout=15))
                self.store(self.ledger)
                self.lines.append(f"{what}: {row['status']}.")
            except Exception as error:   # the money then stays reserved, and the new buy is reduced or skipped
                self._problem(f"{what}: FAILED. {error}")

    def _send(self, key, side, at, shares, estimate):
        """Place one order. The record is saved first, so that a crash can never lead to a second order."""
        symbol, signal_date = key
        what = f"{side.upper():4} {shares} {symbol} at the next {at}"
        session = session_for(self.clock, at)
        if not session:
            self._problem(f"{what}: {LATER}.")
            return False
        if self.preview:
            self.lines.append(f"{what} ({session}), about ${shares * estimate:,.0f}: preview, not sent.")
            return True
        name = f"alpha-ladder-{symbol}-{signal_date or 'idle'}-{side}-{session}"
        row = dict.fromkeys(FIELDS, "") | {
            "order_id": f"{name}-{1 + sum(r['order_id'].startswith(name + '-') for r in self.ledger)}", "symbol": symbol,
            "signal_date": signal_date, "side": side, "at": at, "session": session, "shares": shares,
            "estimate": round(estimate, 4), "status": "sending", "filled": 0.0, "price": 0.0,
            "sent_at": self.clock.timestamp.isoformat(timespec="seconds")}
        self.ledger.append(row)
        self.store(self.ledger)
        try:
            _record(row, self.broker.market(symbol, side, shares, tif=TIME_IN_FORCE[at], client_order_id=row["order_id"]))
        except Exception as error:   # keep going: one refused order must not stop the others
            refused = 400 <= (getattr(error, "status_code", None) or 0) < 500
            row.update(status="refused" if refused else "unconfirmed", note=str(error)[:200])
            if refused:   # Alpaca also refuses an order it already has, which happens if orders.csv was lost
                self._adopt(row)
        self.store(self.ledger)
        placed = row["status"] not in NEVER_PLACED | {"unconfirmed", "rejected"}
        line = f"{what} ({session}), about ${shares * estimate:,.0f}: "
        if placed:
            self.lines.append(line + "sent.")
        else:
            self._problem(line + f"{row['status'].upper()}. {row['note']}")
        return placed

    def _adopt(self, row):
        try:
            order = self.broker.find(row["order_id"])
        except Exception:
            row["status"] = "unconfirmed"
            return
        if order:
            _record(row, order)


def rejected(ledger, since):
    """Orders for the session of `since` or later that Alpaca turned down after taking them, and that no newer order replaced."""
    last = {(r["symbol"], r["signal_date"], r["side"], r["at"], r["session"]): r for r in ledger if r["session"] >= since}
    return [f"CHECK {r['symbol']}: Alpaca rejected order {r['order_id']}." for r in last.values() if r["status"] == "rejected"]


def _cost(buys):
    return sum(count * each * (1 + BUFFER) for _, count, each in buys)


def _split(row):
    """How far the adjusted return has moved away from the plain price change. About 1 unless the shares split."""
    return (1 + float(row["stock_return"])) * float(row["buy_price"]) / float(row["last_price"])


def summary(ledger, positions, trading):
    held = holdings(ledger)
    text = ", ".join(f"{shares:g} {symbol}" for (symbol, _), shares in sorted(held.items())) or "no shares"
    return (f"This project's paper money: ${value(ledger, positions, trading):,.2f} "
            f"(started with ${trading['starting_money']:,}). Cash ${cash(ledger, trading):,.2f}, {text}.")
