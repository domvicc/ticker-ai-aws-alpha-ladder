"""Commands: extract, backtest, scan, daily."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
import sys
from zoneinfo import ZoneInfo

import polars as pl

from alpha_ladder import extract, forward, strength
from alpha_ladder.backtest import report
from alpha_ladder.strategy import load_config, plan


def refresh_strength(signals, benchmark, config, args):
    """Bring the library of past signals up to date, and return the strength of each signal of the rule."""
    settings = load_config("strength")

    def history(events):
        return extract.query_history(events, settings, config["sizing"]["idle_symbol"], args.profile, args.region)

    return strength.rate(strength.refresh(signals, benchmark, history, config, settings), config, settings)


def run_daily(args, config):
    started, rows = forward.load()
    today = date.today()
    start = min([today - timedelta(days=100)]
                + [date.fromisoformat(r["signal_date"]) for r in rows if r["status"] in ("pending", "open")])
    with ThreadPoolExecutor(2) as pool:
        signals = pool.submit(extract.query_signals, start, today + timedelta(days=1), args.profile, args.region)
        index = pool.submit(extract.query_benchmark, config["sizing"]["idle_symbol"], start - timedelta(days=10),
                            args.profile, args.region)
        signals, index = signals.result(), index.result()
    latest = index["session_date"].max()
    print(f"Latest prices: {latest}.")
    if not forward.in_time(latest, datetime.now(ZoneInfo("America/New_York"))):
        print("WARNING: prices look out of date (ignore this on a market holiday). New buys may be missed.")
    started = started or latest
    rows = forward.update(started, rows, signals, index, args.equity, args.fraction, config,
                          datetime.now(ZoneInfo("America/New_York")))
    try:
        if not strength.LIBRARY.is_file():
            raise SystemExit("run the extract command once to build the library of past signals.")
        rows = forward.add_strength(rows, refresh_strength(signals, index, config, args))
    except (Exception, SystemExit) as error:   # strength is extra information and must never hide a buy or sell
        print(f"WARNING: strength is not available and stays blank for now: {type(error).__name__}: {error}")
    forward.save(started, rows)
    print("\n".join(forward.actions(rows, config) + forward.warnings(rows, latest)))
    print(f"Log since {started}: {forward.progress(rows, config, load_config('ladder'))}")
    print(f"Saved to {forward.FOLDER / 'trades.csv'}.")


def position_fraction(text):
    value = float(text)
    if not 0 < value <= 0.20:
        raise argparse.ArgumentTypeError("use a number above 0 and up to 0.20, for example 0.05")
    return value


def main():
    parser = argparse.ArgumentParser(prog="alpha_ladder", description=__doc__)
    parser.add_argument("--profile", default="dgai-ticker-ai", help="AWS profile (default: %(default)s)")
    parser.add_argument("--region", default="us-east-2", help="AWS region (default: %(default)s)")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("extract", help="Query Synapse and replace the Parquet files in data/")
    commands.add_parser("backtest", help="Report the frozen rule by period and cost scenario")
    scan = commands.add_parser("scan", help="Show what the rule would buy, hold and sell next")
    daily = commands.add_parser("daily", help="Show the next buys and sells, and update the forward log")
    for command in (scan, daily):
        command.add_argument("--equity", type=float, required=True)
        command.add_argument("--fraction", type=position_fraction, default=0.05,
                             help="Share of equity per stock (default: %(default)s)")
    args = parser.parse_args()
    config = load_config()
    sys.stdout.reconfigure(encoding="utf-8")   # tables would otherwise fail when output goes to a file

    with pl.Config(tbl_rows=-1, tbl_cols=-1, tbl_width_chars=160, float_precision=3):
        if args.command == "extract":
            print(extract.refresh(config, args.profile, args.region))
            rated = refresh_strength(pl.read_parquet(extract.SIGNALS), pl.read_parquet(extract.BENCHMARK), config, args)
            print(f"Rated the strength of {rated['lookalike'].count():,} past signals in {strength.LIBRARY}.")
        elif args.command == "backtest":
            if not (extract.SIGNALS.is_file() and extract.BENCHMARK.is_file()):
                raise SystemExit("Run the extract command first.")
            print(pl.DataFrame(report(pl.read_parquet(extract.SIGNALS), pl.read_parquet(extract.BENCHMARK), config)))
        elif args.command == "daily":
            run_daily(args, config)
        else:
            config["sizing"]["fraction_per_position"] = args.fraction
            today = date.today()
            recent = extract.query_signals(today - timedelta(days=100), today + timedelta(days=1),
                                           args.profile, args.region)
            latest = pl.concat([recent["signal_date"], recent["session_date"].drop_nulls()]).max()
            print(f"Latest session seen: {latest}. This plan is stale unless that is the last completed session.")
            print(plan(recent, args.equity, config))


if __name__ == "__main__":
    main()
