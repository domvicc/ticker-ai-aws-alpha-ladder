"""Forward log: each new signal, tracked against the benchmark from its buy to its sale. It places no orders itself: orders.py does."""

import csv
import io
from datetime import date, datetime, time, timedelta
from math import prod
from statistics import mean
from zoneinfo import ZoneInfo

from alpha_ladder.backtest import t_stat
from alpha_ladder.strategy import fails_check, qualified

FIELDS = ("symbol", "signal_date", "status", "shares", "weight", "buy_date", "buy_price", "sessions", "last_date",
          "last_price", "stock_return", "spy_return", "difference", "volatility", "lookalike", "strength")
ORDER_CUTOFF = time(9, 28)   # Alpaca's deadline for opening-auction orders, New York time


def read_csv(store, name):
    content = store.read(name)
    return [] if content is None else list(csv.DictReader(io.StringIO(content.decode("utf-8"), newline="")))


def write_csv(store, name, fields, rows):
    target = io.StringIO(newline="")
    writer = csv.DictWriter(target, fields)
    writer.writeheader()
    writer.writerows(rows)
    store.write(name, target.getvalue().encode("utf-8"))


def load(store):
    """Return (first signal date to log or None, rows). `store` comes from state.py."""
    started, rows = store.read("started.txt"), read_csv(store, "trades.csv")
    if started is None and rows:
        raise RuntimeError(f"started.txt is missing from {store}, but trades.csv is there. Restore it before running again.")
    return started and started.decode("utf-8").strip(), rows


def save(started, rows, store):
    store.write("started.txt", started.encode("utf-8"))   # first, so that trades.csv never exists without it
    write_csv(store, "trades.csv", FIELDS, rows)


def in_time(signal_date, now, closed=()):
    """Whether an order for the first open after the signal could still be sent. `closed` holds the market holidays."""
    day = date.fromisoformat(signal_date) + timedelta(days=1)
    while day.weekday() >= 5 or day.isoformat() in closed:
        day += timedelta(days=1)
    return now < datetime.combine(day, ORDER_CUTOFF, ZoneInfo("America/New_York"))


def _track(row, sessions, index, config):
    """Update one trade from its price history. Returns are before costs."""
    hold, after = config["exit"]["hold_sessions"], config["exit"].get("early_check", {}).get("after_sessions", 0)
    sessions = sessions[:hold]
    # A trade that failed the early check sold at the open of the session after it.
    early = 0 < after < len(sessions) and fails_check(
        after, prod(1 + s["session_return"] for s in sessions[:after]) - 1, config)
    if early:
        sessions = sessions[:after + 1]
    first, last = sessions[0], sessions[-1]
    if last["session_date"] not in index or first["session_date"] not in index:
        return   # the benchmark has not caught up yet
    stock = prod(1 + s["session_return"] for s in sessions) - 1
    days = [d for d in sorted(index) if first["session_date"] < d <= last["session_date"]]
    spy = (1 + index[first["session_date"]]["open_to_close"]) * prod(1 + index[d]["session_return"] for d in days) - 1
    if early:   # take back what happened after that open
        stock = (1 + stock) * last["session_open"] / last["session_close"] - 1
        spy = (1 + spy) / (1 + index[last["session_date"]]["open_to_close"]) - 1
    row.update(status="closed" if early or len(sessions) >= hold else "open", buy_date=first["session_date"],
               buy_price=round(first["session_open"], 4), sessions=len(sessions), last_date=last["session_date"],
               last_price=round(last["session_open" if early else "session_close"], 4), stock_return=round(stock, 6), spy_return=round(spy, 6),
               difference=round(stock - spy, 6))


def update(started, rows, signals, benchmark, equity, fraction, config, now, strengths=None, tilt=0.0,
           closed=()):
    """Add new signals and refresh unfinished trades. Closed and missed trades never change.

    `strengths` maps (symbol, signal date) to a strength from 0 to 1. A tilt of 0.5 moves the size from half of `fraction`
    at 0 to one and a half times `fraction` at 1. A signal without a strength gets `fraction`.
    """
    index = {row["session_date"]: row for row in benchmark.iter_rows(named=True)}
    history = {}
    for row in qualified(signals, config).sort("session").iter_rows(named=True):
        history.setdefault((row["symbol"], row["signal_date"]), []).append(row)
    rows = [dict(row) for row in rows]
    known = {(row["symbol"], row["signal_date"]) for row in rows}
    fresh = sorted((key for key in history if key not in known and key[1] >= started), key=lambda k: (k[1], k[0]))
    caught = [key for key in fresh if in_time(key[1], now, closed)]
    # A trade that sells in the next session, even at the open, still uses its money at that open.
    used = sum(float(row["weight"]) for row in rows if row["status"] in ("pending", "open"))
    strengths = {key: value for key, value in (strengths or {}).items() if value is not None}
    wanted = {key: fraction * (1 + tilt * (2 * strengths.get(key, 0.5) - 1)) for key in caught}
    shrink = min(1, max(1 - used, 0) / sum(wanted.values())) if caught else 0.0   # never uses margin
    for key in fresh:
        price = history[key][0]["signal_close"]
        ok = key in caught
        weight = wanted[key] * shrink if ok else 0
        rows.append(dict.fromkeys(FIELDS, "") | {
            "symbol": key[0], "signal_date": key[1], "status": "pending" if ok else "missed",
            "shares": int(equity * weight / price), "weight": round(weight, 6)})
    for row in rows:
        if row["status"] in ("pending", "open"):
            found = history.get((row["symbol"], row["signal_date"]), [])
            sessions = [s for s in found if s["session"] is not None]
            if sessions:
                _track(row, sessions, index, config)
    return rows


def add_strength(rows, ratings):
    """Fill in blank strength columns. They describe the time before the event, so a value never changes once logged."""
    found = {(r["symbol"], r["signal_date"]): r for r in ratings.iter_rows(named=True)}
    rows = [dict(row) for row in rows]
    for row in rows:
        for name in ("volatility", "lookalike", "strength"):
            value = found.get((row["symbol"], row["signal_date"]), {}).get(name)
            if value is not None and row.get(name) in (None, ""):
                row[name] = round(value, 4)
    return rows


def _strength_note(row):
    return f", strength {float(row['strength']):.2f} of 1" if row.get("strength") not in (None, "") else ""


def sale_due(row, config):
    """When an open trade must be sold: at the next "open" or "close", or None to keep holding it."""
    if row["status"] != "open":
        return None
    if fails_check(int(row["sessions"]), float(row["stock_return"]), config):
        return "open"
    return "close" if int(row["sessions"]) == config["exit"]["hold_sessions"] - 1 else None


def actions(rows, config):
    """What to do in the next session, as text lines."""
    lines = [f"BUY  {r['shares']} {r['symbol']} at the next open (signal {r['signal_date']}{_strength_note(r)})"
             + (" - account too small for one share" if int(r["shares"]) == 0 else "")
             for r in rows if r["status"] == "pending"]
    for r in rows:
        at = sale_due(r, config)
        if at:
            reason = f"down after {r['sessions']} sessions" if at == "open" else f"session {config['exit']['hold_sessions']}"
            lines.append(f"SELL {r['shares']} {r['symbol']} at the next {at} ({reason})")
    return lines or ["Nothing to buy or sell in the next session."]


def warnings(rows, latest):
    """Open trades whose prices stopped, which can mean a halt, delisting or buyout."""
    limit = (date.fromisoformat(latest) - timedelta(days=7)).isoformat()
    return [f"CHECK {r['symbol']}: no price since {r['last_date'] or r['signal_date']}. "
            "It may be halted, renamed or bought out."
            for r in rows if r["status"] in ("pending", "open") and (r["last_date"] or r["signal_date"]) < limit]


def progress(rows, config, ladder):
    """Progress towards the first real-money step, using closed trades after costs."""
    cost = 2 * config["costs"]["base"]["cost_per_side"]
    done = [float(r["difference"]) - cost for r in rows if r["status"] == "closed"]
    need = ladder["promote"]
    counts = {s: sum(r["status"] == s for r in rows) for s in ("pending", "open", "closed", "missed")}
    text = ", ".join(f"{n} {s}" for s, n in counts.items())
    if done:
        text += f". Closed trades vs SPY after costs: {mean(done):+.1%} on average, t {t_stat(done):.1f}"
    return (f"{text}. Target: {need['min_trades']} closed, average {need['min_mean_excess']:+.0%}, "
            f"t {need['min_t_stat']}.")
