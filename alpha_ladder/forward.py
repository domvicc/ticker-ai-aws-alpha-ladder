"""Forward log: each new signal, tracked against the benchmark from its buy to its sale. It places no orders."""

import csv
from datetime import date, datetime, time, timedelta
from math import prod
from statistics import mean
from zoneinfo import ZoneInfo

from alpha_ladder.backtest import t_stat
from alpha_ladder.strategy import ROOT, fails_check, qualified

FOLDER = ROOT / "forward_log"
FIELDS = ("symbol", "signal_date", "status", "shares", "weight", "buy_date", "buy_price", "sessions", "last_date",
          "last_price", "stock_return", "spy_return", "difference", "volatility", "lookalike", "strength")
ORDER_CUTOFF = time(9, 28)   # Alpaca's deadline for opening-auction orders, New York time


def load(folder=FOLDER):
    """Return (first signal date to log or None, rows)."""
    started, trades = folder / "started.txt", folder / "trades.csv"
    if not started.is_file():
        return None, []
    rows = []
    if trades.is_file():
        with trades.open(newline="", encoding="utf-8") as source:
            rows = list(csv.DictReader(source))
    return started.read_text(encoding="utf-8").strip(), rows


def save(started, rows, folder=FOLDER):
    folder.mkdir(exist_ok=True)
    draft = folder / "trades.tmp"
    with draft.open("w", newline="", encoding="utf-8") as target:
        writer = csv.DictWriter(target, FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    draft.replace(folder / "trades.csv")
    (folder / "started.txt").write_text(started, encoding="utf-8")


def in_time(signal_date, now):
    """Whether an opening order for the next weekday could still be sent. A holiday counts as a weekday."""
    day = date.fromisoformat(signal_date) + timedelta(days=1)
    while day.weekday() >= 5:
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


def update(started, rows, signals, benchmark, equity, fraction, config, now):
    """Add new signals and refresh unfinished trades. Closed and missed trades never change."""
    index = {row["session_date"]: row for row in benchmark.iter_rows(named=True)}
    history = {}
    for row in qualified(signals, config).sort("session").iter_rows(named=True):
        history.setdefault((row["symbol"], row["signal_date"]), []).append(row)
    rows = [dict(row) for row in rows]
    known = {(row["symbol"], row["signal_date"]) for row in rows}
    fresh = sorted((key for key in history if key not in known and key[1] >= started), key=lambda k: (k[1], k[0]))
    caught = [key for key in fresh if in_time(key[1], now)]
    # A trade that sells in the next session, even at the open, still uses its money at that open.
    used = sum(float(row["weight"]) for row in rows if row["status"] in ("pending", "open"))
    weight = min(fraction, max(1 - used, 0) / len(caught)) if caught else 0.0   # never uses margin
    for key in fresh:
        price = history[key][0]["signal_close"]
        ok = key in caught
        rows.append(dict.fromkeys(FIELDS, "") | {
            "symbol": key[0], "signal_date": key[1], "status": "pending" if ok else "missed",
            "shares": int(equity * weight / price) if ok else 0, "weight": round(weight, 6) if ok else 0})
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


def actions(rows, config):
    """What to do in the next session, as text lines."""
    lines = [f"BUY  {r['shares']} {r['symbol']} at the next open (signal {r['signal_date']}{_strength_note(r)})"
             + (" - account too small for one share" if int(r["shares"]) == 0 else "")
             for r in rows if r["status"] == "pending"]
    last = config["exit"]["hold_sessions"] - 1
    for r in rows:
        if r["status"] == "open" and fails_check(int(r["sessions"]), float(r["stock_return"]), config):
            lines.append(f"SELL {r['shares']} {r['symbol']} at the next open (down after {r['sessions']} sessions)")
        elif r["status"] == "open" and int(r["sessions"]) == last:
            lines.append(f"SELL {r['shares']} {r['symbol']} at the next close (session {last + 1})")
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
