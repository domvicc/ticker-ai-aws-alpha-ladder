"""Query the earnings shocks and the benchmark, and cache them as Parquet. alpha_ladder/sources.py makes the connection."""

import json
from datetime import date, timedelta

from alpha_ladder.strategy import ROOT
from alpha_ladder.strength import windows

SIGNALS = ROOT / "data" / "signals.parquet"
BENCHMARK = ROOT / "data" / "benchmark.parquet"
FIRST_SIGNAL = date(2018, 1, 15)   # short interest starts at the end of 2017


def query_signals(start, end, source):
    """Signals dated in [start, end), with one row per session held. Both are datetime.date."""
    warm_up = start - timedelta(days=60)
    frame = source.query("signals.sql", [warm_up.isoformat(), end.isoformat(), start.isoformat()])
    if frame.select("symbol", "signal_date", "session").is_duplicated().any():
        raise SystemExit("The source returned duplicate signal rows.")
    return frame


def query_benchmark(symbol, start, source):
    return source.query("benchmark.sql", [symbol, start.isoformat()], symbols=[symbol])


def query_history(events, config, symbol, source):
    """Daily bars before each event, and those of the benchmark symbol. `config` is config/strength.json."""
    wanted = windows(events, config)
    span = min(w["start"] for w in wanted), max(w["event"] for w in wanted)
    return source.query("history.sql", [*span, json.dumps(wanted), symbol],
                        symbols={symbol, *(w["symbol"] for w in wanted)})


def refresh(config, source):
    end = date.today() + timedelta(days=1)
    signals = query_signals(FIRST_SIGNAL, end, source)
    benchmark = query_benchmark(config["sizing"]["idle_symbol"], FIRST_SIGNAL, source)
    SIGNALS.parent.mkdir(exist_ok=True)
    signals.write_parquet(SIGNALS)
    benchmark.write_parquet(BENCHMARK)
    return f"Saved {signals.height:,} signal rows and {benchmark.height:,} benchmark sessions to {SIGNALS.parent}."
