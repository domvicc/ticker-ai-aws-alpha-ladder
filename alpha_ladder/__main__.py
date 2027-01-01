"""Commands: extract, backtest, scan, daily, account. `daily` ends with exit code 1 if anything needs attention."""

import argparse
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
import sys
from zoneinfo import ZoneInfo

import polars as pl

from alpha_ladder import broker, extract, forward, orders, sources, state, strength
from alpha_ladder.backtest import report
from alpha_ladder.strategy import load_config, plan

NEW_YORK = ZoneInfo("America/New_York")   # a container's own clock is in UTC, which is a day ahead in the evening
IN_AWS = ("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI", "AWS_CONTAINER_CREDENTIALS_FULL_URI", "AWS_LAMBDA_FUNCTION_NAME")


def default_profile():
    """The AWS profile on a computer. None in AWS, where the role of the container or function signs in."""
    return None if any(os.getenv(name) for name in IN_AWS) else os.getenv("AWS_PROFILE") or "dgai-ticker-ai"


def today():
    return datetime.now(NEW_YORK).date()


def refresh_strength(signals, benchmark, config, source, known):
    """Bring the library of past signals up to date. Returns it, and the strength of each signal of the rule."""
    settings = load_config("strength")

    def history(events):
        return extract.query_history(events, settings, config["sizing"]["idle_symbol"], source)

    library = strength.refresh(signals, benchmark, history, config, settings, known)
    return library, strength.rate(library, config, settings)


def open_account(args, store):
    """The paper account, this project's order record brought up to date with it, its positions and the market holidays."""
    ledger = orders.load(store)
    try:
        paper = broker.connect(args.profile, args.region)
        orders.reconcile(paper, ledger)
        return paper, ledger, {p.symbol: p for p in paper.positions()}, broker.holidays(paper, today())
    except Exception as error:
        raise SystemExit("The Alpaca paper account could not be reached, so nothing was logged or sent. "
                         f"{type(error).__name__}: {error}")


def show_account(args):
    """Check the connection. It sends and saves nothing."""
    trading = load_config("trading")
    paper, ledger, positions, _ = open_account(args, state.connect(args.state, args.profile, args.region))
    account = paper.account()
    print(f"Alpaca {paper.mode} account: {account.status.value}, worth ${float(account.equity):,.2f} with every project in it.")
    print(orders.summary(ledger, positions, trading))
    print("Buying is " + ("on." if trading["buying"] else "off."))


def run_daily(args, config):
    """Returns what needs attention, as text lines."""
    trading, problems = load_config("trading"), []
    store = state.connect(args.state, args.profile, args.region)
    paper, ledger, positions, closed = open_account(args, store)
    if not args.preview:
        orders.save(ledger, store)
    source = sources.S3(args.profile, args.region)
    started, rows = forward.load(store)
    start = min([today() - timedelta(days=100)]
                + [date.fromisoformat(r["signal_date"]) for r in rows if r["status"] in ("pending", "open")])
    with ThreadPoolExecutor(2) as pool:
        signals = pool.submit(extract.query_signals, start, today() + timedelta(days=1), source)
        index = pool.submit(extract.query_benchmark, config["sizing"]["idle_symbol"], start - timedelta(days=10), source)
        signals, index = signals.result(), index.result()
    latest = index["session_date"].max()
    print(f"Latest prices: {latest}.")
    if source.session and latest > source.session:   # some stocks would still be a day behind, and their signals missed
        raise SystemExit("The prices of that day are still being loaded to S3, so nothing was logged or sent. "
                         "Run daily again when the load has finished.")
    if not forward.in_time(latest, datetime.now(NEW_YORK), closed):
        problems.append("WARNING: prices are out of date. New buys may be missed.")
        print(problems[-1])
    started, library, ratings = started or latest, None, None
    try:
        known = strength.load(store)
        if known is None:
            raise SystemExit("run the extract command once to build the library of past signals.")
        library, ratings = refresh_strength(signals, index, config, source, known)
    except (Exception, SystemExit) as error:   # a problem with strength must never hide a buy or sell
        problems.append("WARNING: strength is not available. It stays blank for now, and new buys get the normal size. "
                        f"{type(error).__name__}: {error}")
        print(problems[-1])
    strengths = {} if ratings is None else {(r["symbol"], r["signal_date"]): r["strength"]
                                            for r in ratings.iter_rows(named=True)}
    rows = forward.update(started, rows, signals, index, orders.value(ledger, positions, trading),
                          trading["fraction_per_position"], config, datetime.now(NEW_YORK),
                          strengths, trading["strength_tilt"], closed)
    if ratings is not None:
        rows = forward.add_strength(rows, ratings)
    if not args.preview:
        forward.save(started, rows, store)
        if library is not None:
            strength.save(library, store)
    print("The rule says:")
    print("\n".join(forward.actions(rows, config) + forward.warnings(rows, latest)))
    problems += send_orders(paper, ledger, rows, forward.in_time(latest, datetime.now(NEW_YORK), closed), config, trading,
                            args.preview, store, closed)
    print(orders.summary(ledger, positions, trading))
    print(f"Log since {started}: {forward.progress(rows, config, load_config('ladder'))}")
    print("Preview: nothing was sent or saved." if args.preview else f"Saved to {store}.")
    return problems


def send_orders(paper, ledger, rows, fresh, config, trading, preview, store, closed=()):
    """Returns what needs attention, as text lines."""
    print("\nAlpaca paper orders:")
    desk = None
    try:
        desk = orders.Desk(paper, ledger, config, trading, preview, lambda record: orders.save(record, store), closed)
        print("\n".join(desk.run(rows, fresh)))
        return desk.problems + orders.rejected(ledger, today().isoformat())
    except Exception as error:   # show what was sent before the problem. A second run never repeats those orders
        stopped = f"STOPPED: {type(error).__name__}: {error}. Run daily again to send the rest."
        print("\n".join([*(desk.lines if desk else []), stopped]))
        return [*(desk.problems if desk else []), stopped]


def position_fraction(text):
    value = float(text)
    if not 0 < value <= 0.20:
        raise argparse.ArgumentTypeError("use a number above 0 and up to 0.20, for example 0.05")
    return value


def main():
    parser = argparse.ArgumentParser(prog="alpha_ladder", description=__doc__)
    parser.add_argument("--profile", default=default_profile(),
                        help="AWS profile (default: AWS_PROFILE, or dgai-ticker-ai. None in AWS, which uses the role)")
    parser.add_argument("--region", default="us-east-2", help="AWS region (default: %(default)s)")
    parser.add_argument("--state", default=os.getenv("ALPHA_LADDER_STATE") or state.DEFAULT,
                        help="Where the order record and logs are kept: an S3 folder, or a local one (default: %(default)s)")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("extract", help="Query S3, replace the Parquet files in data/ and rebuild the library")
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
            source = sources.S3(args.profile, args.region)
            print(extract.refresh(config, source))
            store = state.connect(args.state, args.profile, args.region)
            strength.load(store)   # so that saving notices a run that changes it in the meantime
            library, rated = refresh_strength(pl.read_parquet(extract.SIGNALS), pl.read_parquet(extract.BENCHMARK), config,
                                              source, None)
            library.write_parquet(strength.LIBRARY)
            strength.save(library, store)
            print(f"Rated the strength of {rated['lookalike'].count():,} past signals. Saved to {strength.LIBRARY} and {store}.")
        elif args.command == "backtest":
            if not (extract.SIGNALS.is_file() and extract.BENCHMARK.is_file()):
                raise SystemExit("Run the extract command first.")
            print(pl.DataFrame(report(pl.read_parquet(extract.SIGNALS), pl.read_parquet(extract.BENCHMARK), config)))
        elif args.command == "daily":
            problems = run_daily(args, config)
            if problems and not args.preview:   # the exit code is how a scheduler learns of it
                raise SystemExit("\nNEEDS ATTENTION:\n" + "\n".join(problems))
        elif args.command == "account":
            show_account(args)
        else:
            config["sizing"]["fraction_per_position"] = args.fraction
            recent = extract.query_signals(today() - timedelta(days=100), today() + timedelta(days=1),
                                           sources.S3(args.profile, args.region))
            latest = pl.concat([recent["signal_date"], recent["session_date"].drop_nulls()]).max()
            print(f"Latest session seen: {latest}. This plan is stale unless that is the last completed session.")
            print(plan(recent, args.equity, config))


if __name__ == "__main__":
    main()
