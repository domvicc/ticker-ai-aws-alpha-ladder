"""Research only: does the strength factor separate good signals from bad ones? Changes nothing live.

Every signal is rated as it would have been on its own date. The portfolio test skips signals with strength below 1/3
and compares that with skipping the same number at random.
Run from the project root, after the extract command: .venv\\Scripts\\python.exe -B -m research.strength_test [library file]
"""

import random
import sys
from pathlib import Path
from statistics import mean, median

import polars as pl

from alpha_ladder.backtest import daily_returns, performance
from alpha_ladder.extract import BENCHMARK, SIGNALS
from alpha_ladder.strategy import load_config, qualified
from alpha_ladder.strength import KEY, LIBRARY, rate

PERIODS = {"2020-2021": ("2020", "2022"), "2022-2025": ("2022", "2026"), "2026": ("2026", "2027"), "all": ("2020", "2027")}
DRAWS = 200


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    config, settings = load_config(), load_config("strength")
    library = pl.read_parquet(Path(sys.argv[1]) if len(sys.argv) > 1 else LIBRARY)
    signals, benchmark = qualified(pl.read_parquet(SIGNALS), config), pl.read_parquet(BENCHMARK)
    rated = rate(library, config, settings).join(library.select(*KEY, "excess"), on=KEY)
    done = rated.filter(pl.col("strength").is_not_null() & pl.col("excess").is_not_null())
    groups = {"weak": pl.col("strength") < 1 / 3, "middle": pl.col("strength").is_between(1 / 3, 2 / 3, closed="left"),
              "strong": pl.col("strength") >= 2 / 3}

    print("Return above SPY by strength, before costs")
    for period, (start, end) in PERIODS.items():
        for name, group in groups.items():
            x = done.filter(group & (pl.col("signal_date") >= start) & (pl.col("signal_date") < end))["excess"].to_list()
            if x:
                print(f"  {period:10s}{name:7s}{len(x):4d} trades  mean {mean(x):+7.1%}  median {median(x):+7.1%}  "
                      f"up 30%+ {mean(v >= .3 for v in x):4.0%}  down 15%+ {mean(v <= -.15 for v in x):4.0%}")

    def returns(kept):
        days = daily_returns(kept, benchmark, config, config["costs"]["base"])
        return [performance([d[1] for d in days if start <= d[0] < end]) for start, end in PERIODS.values()]

    def show(name, results):
        print(f"  {name:28s}" + "".join(f"{p['annual']:+8.0%} ({p['max_drawdown']:.0%})" for p in results))

    print("\nAnnual return and largest fall, after costs: " + ", ".join(PERIODS))
    weak = rated.filter(groups["weak"]).select(KEY)
    show("version 3", returns(signals))
    ours = returns(signals.join(weak, on=KEY, how="anti"))
    show(f"skipping {weak.height} weak signals", ours)
    choices, rng = rated.filter(pl.col("strength").is_not_null()).select(KEY), random.Random(1)
    luck = [returns(signals.join(choices[rng.sample(range(choices.height), weak.height)], on=KEY, how="anti"))
            for _ in range(DRAWS)]
    print("  Better than skipping at random: " + ", ".join(
        f"{period} {mean(draw[i]['annual'] < ours[i]['annual'] for draw in luck):.0%}" for i, period in enumerate(PERIODS)))


if __name__ == "__main__":
    main()
