"""Research only: does sizing by strength help, and is SPY a good place for spare money? Changes nothing live.

Trades the way `daily` does: the size is set at the buy and never changed, and nothing is borrowed. Costs are 0.25% per
side for stocks and 0.02% for SPY. "Luck" is the share of 200 random shuffles of the strengths that returned less.
Run from the project root, after the extract command: .venv\\Scripts\\python.exe -B -m research.sizing_test
"""

import random
import sys
from collections import defaultdict
from statistics import mean

import polars as pl

from alpha_ladder.backtest import performance
from alpha_ladder.extract import BENCHMARK, SIGNALS
from alpha_ladder.strategy import holdings, load_config
from alpha_ladder.strength import KEY, LIBRARY, rate

COST, SPY_COST, FIRST, DRAWS = 0.0025, 0.0002, "2020", 200
PERIODS = {"2020-2021": ("2020", "2022"), "2022": ("2022", "2023"), "2022-2025": ("2022", "2026"), "2026": ("2026", "2027"),
           "all": ("2020", "2027")}


def sessions(signals, config):
    """Rows by date, and each trade's last date."""
    by_day, last = defaultdict(list), {}
    rows = holdings(signals, config).filter((pl.col("signal_date") >= FIRST) & pl.col("session").is_not_null())
    for r in rows.sort("signal_date", "symbol", "session").iter_rows(named=True):
        key = r["symbol"], r["signal_date"]
        early = r["sold"] and r["session"] < config["exit"]["hold_sessions"]   # sold at the open
        by_day[r["session_date"]].append((key, r["session"] == 1, r["sold"], early, 1 + r["session_return"]))
        last[key] = r["session_date"]
    return by_day, last


def simulate(by_day, last, market, size, spy):
    """Daily returns and the average share of spare money. size(key, equity, spare) is the amount to buy."""
    fee = SPY_COST * spy
    spare, held, before, days, shares = 1.0, {}, 1.0, [], []
    for day, total, intraday in market:
        rows = by_day.get(day, ())
        spare *= (1 + total) / (1 + intraday) if spy else 1
        free = spare   # money from a sale at this open is not used again at this open
        for key, first, *_ in rows:
            amount = min(size(key, before, free), free / (1 + fee)) if first else 0
            if amount > 0:
                free, spare, held[key] = free - amount * (1 + fee), spare - amount * (1 + fee), amount * (1 - COST)
        for key, _, _, early, move in rows:
            if early and key in held:
                spare += held.pop(key) * move * (1 - COST) * (1 - fee)
        spare *= 1 + intraday if spy else 1
        for key, _, sold, _, move in rows:
            if key in held:
                held[key] *= move
                if sold or (last[key] == day and day < market[-1][0]):
                    spare += held.pop(key) * (1 - COST) * (1 - fee)
        now = spare + sum(held.values())
        days.append((day, now / before - 1))
        shares.append(spare / now)
        before = now
    return days, mean(shares)


def by_period(days):
    return {name: performance([r for d, r in days if start <= d < end]) for name, (start, end) in PERIODS.items()}


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    config, trading, library = load_config(), load_config("trading"), pl.read_parquet(LIBRARY)
    base, tilt = trading["fraction_per_position"], trading["strength_tilt"]
    by_day, last = sessions(pl.read_parquet(SIGNALS), config)
    market = [r for r in pl.read_parquet(BENCHMARK).drop_nulls().sort("session_date")
              .select("session_date", "session_return", "open_to_close").iter_rows() if r[0] >= FIRST]
    rated = rate(library, config, load_config("strength")).join(library.select(*KEY, "signal_close"), on=KEY)
    strength = {(s, d): x for s, d, x in rated.select(*KEY, "strength").iter_rows() if (s, d) in last and x is not None}

    def tilted(scores, tilt=tilt):
        return lambda key, equity, spare: base * equity * (1 + tilt * (2 * scores.get(key, 0.5) - 1))

    def show(name, days, note=""):
        print(f"{name:36s}" + "".join(f"{p['annual']:+6.0%} ({p['max_drawdown']:4.0%})" for p in by_period(days).values()) + note)

    print(f"{len(last)} trades, {len(strength)} with a strength, to {market[-1][0]}. Annual return (largest fall)")
    print(" " * 36 + "".join(f"{name:>13s}" for name in PERIODS))
    show("SPY only", [(day, total) for day, total, _ in market])
    for name, size in {f"{base:.0%} each": tilted({}), f"{base * (1 - tilt):.1%} to {base * (1 + tilt):.1%} by strength": tilted(strength),
                       "strength x spare money": lambda key, equity, spare: strength.get(key, 0.5) * spare}.items():
        for spy in (False, True):
            days, share = simulate(by_day, last, market, size, spy)
            show(f"{name}, {'SPY' if spy else 'cash'}", days, f"  spare {share:.0%}")
    ours, rng, luck = by_period(simulate(by_day, last, market, tilted(strength), False)[0]), random.Random(1), []
    for _ in range(DRAWS):
        scores = list(strength.values())
        rng.shuffle(scores)
        luck.append(by_period(simulate(by_day, last, market, tilted(dict(zip(strength, scores))), False)[0]))
    print("Sizing by strength beats luck: " + ", ".join(
        f"{name} {mean(x[name]['annual'] < ours[name]['annual'] for x in luck):.0%}" for name in PERIODS))

    recent = rated.filter(pl.col("signal_date") >= "2026").with_columns(
        wanted=trading["starting_money"] * base * (1 + tilt * (2 * pl.col("strength").fill_null(0.5) - 1)))
    recent = recent.with_columns(spent=(pl.col("wanted") / pl.col("signal_close")).floor() * pl.col("signal_close"))
    print(f"Whole shares with ${trading['starting_money']:,}: {recent['spent'].sum() / recent['wanted'].sum():.0%} of the 2026 amounts "
          f"are used, and {recent.filter(pl.col('spent') == 0).height} of {recent.height} signals cost too much for one share.")


if __name__ == "__main__":
    main()
