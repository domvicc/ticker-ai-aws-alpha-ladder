"""Research only: would stop losses or profit targets have improved rule version 2? Changes nothing live.

A stop or target triggers on a closing price against the buy price, and sells at the next open. Proceeds go to SPY.
Run from the project root, after the extract command: .venv\\Scripts\\python.exe -B -m research.exit_test [data folder]
"""

import sys
from collections import defaultdict
from math import prod
from pathlib import Path
from statistics import mean

import polars as pl

from alpha_ladder.backtest import daily_returns, performance, t_stat
from alpha_ladder.extract import BENCHMARK
from alpha_ladder.strategy import load_config, qualified

# name: (stop loss, profit target, trailing stop)
EXITS = {"none (current rule)": (None, None, None)}
EXITS |= {f"stop {x:.0%}": (x, None, None) for x in (.10, .15, .20, .25, .30)}
EXITS |= {f"target {x:.0%}": (None, x, None) for x in (.20, .30, .50, 1.0)}
EXITS |= {f"trailing {x:.0%}": (None, None, x) for x in (.15, .25)}
EXITS |= {f"stop {s:.0%} + target {t:.0%}": (s, t, None) for s, t in ((.10, .20), (.15, .30), (.20, .50), (.25, 1.0))}
PERIODS = {"2018-2021": ("2018-01-16", "2022-01-01"), "2022-2025": ("2022-01-01", "2026-01-01"),
           "2018-2025": ("2018-01-16", "2026-01-01"), "2026": ("2026-01-01", "2027-01-01")}


def apply_exit(rows, stop, target, trail, hold):
    """Cut one trade's sessions at its exit. The exit row is numbered `hold` so that its cost is charged."""
    value = peak = 1.0
    kept, triggered = [], False
    for row in rows:
        if triggered:
            overnight = (1 + row["session_return"]) * row["session_open"] / row["session_close"] - 1
            return kept + [row | {"session": float(hold), "session_return": overnight}], True
        kept.append(row)
        value *= 1 + row["session_return"]
        peak = max(peak, value)
        triggered = ((stop is not None and value <= 1 - stop) or (target is not None and value >= 1 + target)
                     or (trail is not None and value <= peak * (1 - trail)))
    return kept, False


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    config = load_config("strategy_v2")
    hold, cost = config["exit"]["hold_sessions"], config["costs"]["base"]
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else BENCHMARK.parent
    signals, benchmark = (pl.read_parquet(folder / f"{n}.parquet") for n in ("signals", "benchmark"))
    spy = {d: r or 0.0 for d, r in benchmark.select("session_date", "session_return").iter_rows()}
    usable = qualified(signals, config).filter(pl.col("session") <= hold).sort("signal_date", "symbol", "session")
    trades = defaultdict(list)
    for row in usable.iter_rows(named=True):
        trades[row["signal_date"], row["symbol"]].append(row)

    base, daily, table = {}, {}, []
    for name, rule in EXITS.items():
        frame, results, early = [], {}, set()
        for key, rows in trades.items():
            kept, cut = apply_exit(rows, *rule, hold)
            frame += kept
            if len(rows) == hold:   # completed trades only; after an early exit the money earns SPY to session 60
                rest = prod(1 + spy.get(r["session_date"], 0.0) for r in rows[len(kept):])
                results[key] = prod(1 + r["session_return"] for r in kept) * rest - 1
                early |= {key} if cut else set()
        base = base or results
        days = daily_returns(pl.DataFrame(frame, schema=usable.schema), benchmark, config, cost)
        daily[name] = days
        for period, (start, end) in PERIODS.items():
            keys = [k for k in results if start <= k[0] < end]
            months = defaultdict(list)
            for k in keys:
                months[k[0][:7]].append(results[k] - base[k])
            perf = performance([d[1] for d in days if start <= d[0] < end])
            no_2020 = performance([d[1] for d in days if start <= d[0] < end and d[0][:4] != "2020"])
            table.append({"period": period, "exit": name, "trades": len(keys),
                          "early": sum(k in early for k in keys) / len(keys),
                          "mean": mean(results[k] for k in keys), "worst": min(results[k] for k in keys),
                          "vs_base": mean(results[k] - base[k] for k in keys),
                          "t_month": t_stat([mean(v) for v in months.values()]),
                          "annual": perf["annual"], "drawdown": perf["max_drawdown"], "annual_ex2020": no_2020["annual"]})
    assert daily["none (current rule)"] == daily_returns(signals, benchmark, config, cost), "baseline must reproduce"
    with pl.Config(tbl_rows=-1, tbl_cols=-1, tbl_width_chars=180, float_precision=3, tbl_hide_column_data_types=True):
        for period in PERIODS:
            print(pl.DataFrame([r for r in table if r["period"] == period]).drop("period"), period)
    print("Priced rows with a missing or bad open:",
          usable.filter(pl.col("session_open").is_null() | (pl.col("session_open") <= 0)).height)


if __name__ == "__main__":
    main()
