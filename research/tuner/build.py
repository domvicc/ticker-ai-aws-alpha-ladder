"""Research only: build tuner.html, one self-contained page for trying other settings. Changes nothing live.

Run from the project root: .venv\\Scripts\\python.exe -B -m research.tuner.build [--refresh]
--refresh queries Synapse first and needs `aws login --profile dgai-ticker-ai`. Without it the saved extract is reused.
"""

import argparse
import base64
import gzip
import json
import sys
from array import array
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date
from pathlib import Path

import polars as pl

from alpha_ladder.backtest import report
from alpha_ladder.extract import FIRST_SIGNAL, connection_string
from alpha_ladder.strategy import ROOT, load_config

HERE = Path(__file__).resolve().parent
SIGNALS, MARKET = (ROOT / "data" / f"tuner_{name}.parquet" for name in ("signals", "market"))
TEXT = ("symbol", "signal_date", "session_date")
WARM_UP = "2017-11-16"   # 60 days before the first signal, as in the extract command
FLOORS = {"min_open_gap": 0.04, "min_relative_volume": 2, "min_surprise_percent": 0, "min_close": 2,
          "min_average_dollar_volume": 1_000_000, "max_hold": 120}   # keep in step with signals.sql
SCALE = 10_000           # prices are stored as whole basis points of log price against the signal close


def query(name, parameters, connection):
    cursor = connection.cursor()
    cursor.execute((HERE / f"{name}.sql").read_text(encoding="utf-8"), parameters)
    names = [column[0] for column in cursor.description]
    schema = {n: pl.String if n in TEXT else pl.Float64 for n in names}
    parts = []
    while rows := cursor.fetchmany(100_000):
        parts.append(pl.DataFrame({n: pl.Series(values, dtype=schema[n], strict=False)
                                   for n, values in zip(names, zip(*rows))}))
    return pl.concat(parts)


def refresh(profile, region):
    import pyodbc

    settings = connection_string(profile, region)

    def pull(name):
        with closing(pyodbc.connect(settings, timeout=15)) as connection:
            return query(name, [WARM_UP, FIRST_SIGNAL.isoformat()], connection)

    with ThreadPoolExecutor(2) as pool:
        market, signals = pool.map(pull, ("market", "signals"))
    if signals.select("symbol", "signal_date", "session").is_duplicated().any():
        raise SystemExit("The source returned duplicate signal rows.")
    SIGNALS.parent.mkdir(exist_ok=True)
    signals.write_parquet(SIGNALS)
    market.write_parquet(MARKET)


def clean(signals):
    """Sorted rows, cut at the first missing session. Highs and lows always contain the open and close."""
    body_low, body_high = pl.min_horizontal("ao", "ac"), pl.max_horizontal("ao", "ac")
    bad_low, bad_high = pl.col("al") < 0.5 * body_low, pl.col("ah") > 2 * body_high   # almost always a bad print
    return (
        signals.sort("signal_date", "symbol", "session", nulls_last=True)
        .with_columns(pl.int_range(1, pl.len() + 1).over("signal_date", "symbol").alias("position"))
        .filter(pl.col("session").is_null() | (pl.col("session") == pl.col("position")))
        .with_columns((bad_low | bad_high).fill_null(False).alias("bad_print"),
                      pl.when(bad_low).then(body_low).otherwise(pl.min_horizontal("al", body_low)).alias("al"),
                      pl.when(bad_high).then(body_high).otherwise(pl.max_horizontal("ah", body_high)).alias("ah"))
    )


def as_backtest(signals, market):
    """The same data in the shape alpha_ladder.backtest expects, to compute the figures the page must reproduce."""
    previous = pl.col("ac").shift(1).over("signal_date", "symbol")
    rows = signals.with_columns(
        (pl.when(pl.col("session") == 1).then(pl.col("ac") / pl.col("ao")).otherwise(pl.col("ac") / previous) - 1)
        .alias("session_return"), pl.col("ao").alias("session_open"), pl.col("ac").alias("session_close"))
    return rows, market.select("session_date", pl.col("spy_return").alias("session_return"))


def pack(values):
    data = array("i", values.to_list())
    if sys.byteorder == "big":
        data.byteswap()
    return base64.b64encode(gzip.compress(data.tobytes(), 6, mtime=0)).decode("ascii")


def payload(signals, market, config):
    market = market.drop_nulls("spy_return").sort("session_date")   # a few holidays have stray prints
    key = ["signal_date", "symbol"]
    calendar = market.select("session_date").with_row_index("day").with_columns(pl.col("day").cast(pl.Int64))
    heads = signals.group_by(key, maintain_order=True).agg(
        pl.col("signal_close", "open_gap", "relative_volume", "average_dollar_volume", "surprise_percent",
               "days_to_cover").first(),
        pl.col("session").count().alias("sessions"))
    whole = [(SCALE * (pl.col(column) / pl.col("signal_adjusted")).log()).round().cast(pl.Int64).alias(name)
             for name, column in (("o", "ao"), ("h", "ah"), ("l", "al"), ("c", "ac"))]
    prices = (signals.drop_nulls("session").select(*key, "session_date", *whole)
              .join(calendar, on="session_date", how="left", maintain_order="left").with_columns(pl.col("day").fill_null(-1)))
    # Differences are small numbers, which compress well: close against prior close, the rest against the close.
    planes = prices.select(
        pl.col("day").diff().fill_null(pl.col("day")),
        *[(pl.col(n) - pl.col("c")).alias(n) for n in "ohl"],
        pl.col("c") - pl.col("c").shift(1).over(key).fill_null(0))
    with ThreadPoolExecutor(5) as pool:
        packed = dict(zip(planes.columns, pool.map(pack, planes.get_columns())))
    fields = {"symbol": "symbol", "date": "signal_date", "close": "signal_close", "gap": "open_gap",
              "volume": "relative_volume", "dollars": "average_dollar_volume", "surprise": "surprise_percent",
              "cover": "days_to_cover"}
    returns = ("spy_return", "spy_open_to_close", "stock_return", "stock_open_to_close")
    rows, index = as_backtest(signals, market)
    print(f"{heads.height:,} signals and {prices.height:,} sessions. {int(signals['bad_print'].sum())} highs or lows "
          f"ignored as bad prints, {(prices['day'] < 0).sum()} sessions on days SPY did not trade.")
    return {
        "built": date.today().isoformat(), "last": market["session_date"][-1], "config": config, "floors": FLOORS,
        "scale": SCALE, "expected": report(rows, index, config),
        "days": market["session_date"].to_list(), "market": {n: market[n].to_list() for n in returns},
        "signals": {name: heads[column].to_list() for name, column in fields.items()},
        "lengths": heads["sessions"].to_list(), "planes": packed,
    }


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="research.tuner.build", description=__doc__)
    parser.add_argument("--refresh", action="store_true", help="Query Synapse and replace data/tuner_*.parquet first")
    parser.add_argument("--profile", default="dgai-ticker-ai")
    parser.add_argument("--region", default="us-east-2")
    args = parser.parse_args()
    if args.refresh:
        refresh(args.profile, args.region)
    if not (SIGNALS.is_file() and MARKET.is_file()):
        raise SystemExit("There is no saved extract yet. Add --refresh.")
    data = payload(clean(pl.read_parquet(SIGNALS)), pl.read_parquet(MARKET), load_config())
    text = json.dumps(data, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")
    page = (HERE / "template.html").read_text(encoding="utf-8").replace("__DATA__", text, 1)
    target = HERE / "tuner.html"
    target.write_text(page, encoding="utf-8", newline="\n")
    print(f"Saved {target} ({target.stat().st_size / 1e6:.1f} MB), prices to {data['last']}.")


if __name__ == "__main__":
    main()
