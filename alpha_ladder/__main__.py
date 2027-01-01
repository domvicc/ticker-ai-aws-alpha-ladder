"""Commands: extract, backtest, scan, daily, account."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
import sys
from zoneinfo import ZoneInfo

import polars as pl

from alpha_ladder import broker, extract, forward, orders, sources, strength
from alpha_ladder.backtest import report
from alpha_ladder.strategy import load_config, plan


def refresh_strength(signals, benchmark, config, source):
    """Bring the library of past signals up to date, and return the strength of each signal of the rule."""
    settings = load_config("strength")

    def history(events):
        return extract.query_history(events, settings, config["sizing"]["idle_symbol"], source)

    return strength.rate(strength.refresh(signals, benchmark, history, config, settings), config, settings)


def open_account(args):
    """The paper account, this project's order record brought up to date with it, its positions and the market holidays."""
    try:
        paper, ledger = broker.connect(args.profile, args.region), orders.load()
        orders.reconcile(paper, ledger)
        return paper, ledger, {p.symbol: p for p in paper.positions()}, broker.holidays(paper, date.today())
    except Exception as error:
        raise SystemExit("The Alpaca paper account could not be reached, so nothing was logged or sent. "
                         f"{type(error).__name__}: {error}")


def show_account(args):
    """Check the connection. It sends and saves nothing."""
    trading = load_config("trading")
    paper, ledger, positions, _ = open_account(args)
    account = paper.account()
    print(f"Alpaca {paper.mode} account: {account.status.value}, worth ${float(account.equity):,.2f} with every project in it.")
    print(orders.summary(ledger, positions, trading))
    print("Buying is " + ("on." if trading["buying"] else "off."))


def run_daily(args, config):
    trading = load_config("trading")
    paper, ledger, positions, closed = open_account(args)
    if not args.preview:
        orders.save(ledger)
    source = sources.connect(args.source, args.profile, args.region)
    started, rows = forward.load()
    today = date.today()
    start = min([today - timedelta(days=100)]
                + [date.fromisoformat(r["signal_date"]) for r in rows if r["status"] in ("pending", "open")])
    with ThreadPoolExecutor(2) as pool:
        signals = pool.submit(extract.query_signals, start, today + timedelta(days=1), source)
        index = pool.submit(extract.query_benchmark, config["sizing"]["idle_symbol"], start - timedelta(days=10), source)
        signals, index = signals.result(), index.result()
    latest = index["session_date"].max()
    print(f"Latest prices: {latest}.")
    if source.session and latest > source.session:   # some stocks would still be a day behind, and their signals missed
        raise SystemExit("The prices of that day are still being loaded to S3, so nothing was logged or sent. "
                         "Run daily again when the load has finished.")
    if not forward.in_time(latest, datetime.now(ZoneInfo("America/New_York")), closed):
        print("WARNING: prices are out of date. New buys may be missed.")
    started, ratings = started or latest, None
    try:
        if not strength.LIBRARY.is_file():
            raise SystemExit("run the extract command once to build the library of past signals.")
        ratings = refresh_strength(signals, index, config, source)
    except (Exception, SystemExit) as error:   # a problem with strength must never hide a buy or sell
        print("WARNING: strength is not available. It stays blank for now, and new buys get the normal size. "
              f"{type(error).__name__}: {error}")
    strengths = {} if ratings is None else {(r["symbol"], r["signal_date"]): r["strength"]
                                            for r in ratings.iter_rows(named=True)}
    rows = forward.update(started, rows, signals, index, orders.value(ledger, positions, trading),
                          trading["fraction_per_position"], config, datetime.now(ZoneInfo("America/New_York")),
                          strengths, trading["strength_tilt"], closed)
    if ratings is not None:
        rows = forward.add_strength(rows, ratings)
    if not args.preview:
        forward.save(started, rows)
    print("The rule says:")
    print("\n".join(forward.actions(rows, config) + forward.warnings(rows, latest)))
    send_orders(paper, ledger, rows, forward.in_time(latest, datetime.now(ZoneInfo("America/New_York")), closed), config,
                trading, args.preview, closed)
    print(orders.summary(ledger, positions, trading))
    print(f"Log since {started}: {forward.progress(rows, config, load_config('ladder'))}")
    print("Preview: nothing was sent or saved." if args.preview else f"Saved to {forward.FOLDER}.")


def send_orders(paper, ledger, rows, fresh, config, trading, preview, closed=()):
    print("\nAlpaca paper orders:")
    desk = None
    try:
        desk = orders.Desk(paper, ledger, config, trading, preview, closed=closed)
        print("\n".join(desk.run(rows, fresh)))
    except Exception as error:   # show what was sent before the problem. A second run never repeats those orders
        print("\n".join([*(desk.lines if desk else []),
                         f"STOPPED: {type(error).__name__}: {error}. Run daily again to send the rest."]))


def position_fraction(text):
    value = float(text)
    if not 0 < value <= 0.20:
        raise argparse.ArgumentTypeError("use a number above 0 and up to 0.20, for example 0.05")
    return value


def main():
    parser = argparse.ArgumentParser(prog="alpha_ladder", description=__doc__)
    parser.add_argument("--profile", default="dgai-ticker-ai", help="AWS profile (default: %(default)s)")
    parser.add_argument("--region", default="us-east-2", help="AWS region (default: %(default)s)")
    parser.add_argument("--source", choices=("s3", "synapse"), default="s3",
                        help="Where the data comes from. Synapse is only for comparing the two (default: %(default)s)")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("extract", help="Query the source and replace the Parquet files in data/")
    commands.add_parser("backtest", help="Report the frozen rule by period and cost scenario")
    scan = commands.add_parser("scan", help="Show what the rule would buy, hold and sell next")
    scan.add_argument("--equity", type=float, required=True)
    scan.add_argument("--fraction", type=position_fraction, default=0.05,
                      help="Share of equity per stock (default: %(default)s)")
    daily = commands.add_parser("daily", help="Update the forward log and send the next orders to the Alpaca paper account")
    daily.add_argument("--preview", action="store_true", help="Show the orders without sending or saving anything")
    commands.add_parser("account", help="Check the Alpaca paper connection and show this project's holdings")
    args = parser.parse_args()
    config = load_config()
    sys.stdout.reconfigure(encoding="utf-8")   # tables would otherwise fail when output goes to a file

    with pl.Config(tbl_rows=-1, tbl_cols=-1, tbl_width_chars=160, float_precision=3):
        if args.command == "extract":
            source = sources.connect(args.source, args.profile, args.region)
            print(extract.refresh(config, source))
            rated = refresh_strength(pl.read_parquet(extract.SIGNALS), pl.read_parquet(extract.BENCHMARK), config, source)
            print(f"Rated the strength of {rated['lookalike'].count():,} past signals in {strength.LIBRARY}.")
        elif args.command == "backtest":
            if not (extract.SIGNALS.is_file() and extract.BENCHMARK.is_file()):
                raise SystemExit("Run the extract command first.")
            print(pl.DataFrame(report(pl.read_parquet(extract.SIGNALS), pl.read_parquet(extract.BENCHMARK), config)))
        elif args.command == "daily":
            run_daily(args, config)
        elif args.command == "account":
            show_account(args)
        else:
            config["sizing"]["fraction_per_position"] = args.fraction
            today = date.today()
            recent = extract.query_signals(today - timedelta(days=100), today + timedelta(days=1),
                                           sources.connect(args.source, args.profile, args.region))
            latest = pl.concat([recent["signal_date"], recent["session_date"].drop_nulls()]).max()
            print(f"Latest session seen: {latest}. This plan is stale unless that is the last completed session.")
            print(plan(recent, args.equity, config))


if __name__ == "__main__":
    main()
