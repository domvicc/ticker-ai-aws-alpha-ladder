"""Strength of a signal, from data before the event only. It informs a buy program: the rule itself does not use it.

`volatility` is the average daily range as a share of price. `lookalike` is the share of the most similar earlier
signals that went on to beat the benchmark by a wide margin. `strength` ranks `lookalike` among the rule's recent
signals, from 0 (weak) to 1 (strong). Every reading stops at the session before the event.
"""

from datetime import date, timedelta
from io import BytesIO

import numpy as np
import polars as pl

from alpha_ladder.strategy import ROOT, holdings, qualified

FILE = "strength.parquet"
LIBRARY = ROOT / "data" / FILE   # the copy that `extract` leaves on a computer, for research
KEY = ["symbol", "signal_date"]
FIELDS = ["signal_close", "open_gap", "relative_volume", "surprise_percent", "days_to_cover", "average_dollar_volume"]
READINGS = ["volatility", "return_20", "momentum_12_1", "from_sma_200", "from_high_252", "rsi_14", "adx_14",
            "volume_5_60", "money_flow_20", "beta_60"]
MEASURES = READINGS + ["days_to_cover", "average_dollar_volume"]   # both of these are also known before the event
BARS = ["o", "h", "l", "c", "ac", "v", "sc"]


def _readings(bars, benchmark):
    """Indicators at the last session given. `bars` has one row per session, with NaN where the stock has no price."""
    import ticker_ai_calcs as calcs

    o, h, l, c, close, v, split = bars.T
    o, h, l = (calcs.adjusted_prices(x, c, close) for x in (o, h, l))
    h, l = np.fmax(h, np.fmax(o, close)), np.fmin(l, np.fmin(o, close))
    v = calcs.split_adjusted_volume(v, np.where(split > 0, split, 1.0))
    series = (
        calcs.divide(calcs.atr(h, l, close), close), calcs.returns(close, 20), calcs.returns(close, 252, skip=21),
        calcs.divide(close, calcs.sma(close, 200)) - 1, calcs.drawdown(close, 252), calcs.rsi(close),
        calcs.adx(h, l, close), calcs.divide(calcs.sma(v, 5), calcs.sma(v, 60)),
        calcs.chaikin_money_flow(h, l, close, v),
        calcs.rolling_relationship(calcs.returns(close), calcs.returns(benchmark), 60)[1],
    )
    return [float(x[-1]) if len(x) else np.nan for x in series]


def measure(events, history, benchmark_symbol):
    """The readings for each event, from the sessions before it. Later bars in `history` are ignored."""
    market = history.filter(pl.col("symbol") == benchmark_symbol).sort("session_date").select("session_date", "ac")
    bars = history.partition_by("symbol", as_dict=True)
    empty = history.clear()
    rows = []
    for symbol, event in events.select(KEY).iter_rows():
        before = market.filter(pl.col("session_date") < event)
        stock = bars.get((symbol,), empty).filter(pl.col("session_date") < event)
        aligned = before.select("session_date").join(stock, on="session_date", how="left", maintain_order="left")
        values = _readings(aligned.select(BARS).cast(pl.Float64).fill_null(np.nan).to_numpy(), before["ac"].to_numpy())
        rows.append((symbol, event, *values))
    schema = dict.fromkeys(KEY, pl.String) | dict.fromkeys(READINGS, pl.Float64)
    return pl.DataFrame(rows, schema=schema, orient="row").with_columns(pl.col(READINGS).fill_nan(None))


def outcomes(signals, benchmark, strategy):
    """Return above the benchmark of each trade whose whole holding period is on record, using the rule's exits.

    `finished` is the end of that period even if the trade sold early, so losers do not enter the library first.
    """
    hold, session = strategy["exit"]["hold_sessions"], pl.col("session")
    index = benchmark.select("session_date", (pl.col("session_return") + 1).alias("index"),
                             (pl.col("open_to_close") + 1).alias("index_day"))
    ends = qualified(signals, strategy).filter(session == hold).select(*KEY, pl.col("session_date").alias("finished"))
    move = (pl.when(session == 1).then(pl.col("index_day"))
            .when(pl.col("sold") & (session < hold)).then(pl.col("index") / pl.col("index_day"))   # sold at the open
            .otherwise(pl.col("index")))
    return (
        holdings(signals, strategy).filter(pl.col("complete")).join(index, on="session_date", how="left")
        .group_by(KEY).agg(((pl.col("session_return") + 1).product() - move.product()).alias("excess"))
        .join(ends, on=KEY)
    )


def refresh(signals, benchmark, query_history, strategy, config, known=None):
    """Return the library of past signals, brought up to date. `known` is the library so far, or None to measure every event.

    `query_history(events)` returns daily bars, and is asked only for events that are not in `known`.
    """
    reference = strategy | {"signal": config["reference"]}
    events = qualified(signals, reference).select(*KEY, *FIELDS).unique(KEY)
    if known is not None and (known.is_empty() or known["version"][0] != config["version"]):
        known = None
    new = events if known is None else events.join(known, on=KEY, how="anti")
    measured = measure(new, query_history(new), strategy["sizing"]["idle_symbol"]) if new.height else None
    if known is not None:
        reused = known.select(*KEY, *READINGS)
        measured = reused if measured is None else pl.concat([measured, reused])
    if measured is None:
        raise SystemExit("There are no past signals to compare with.")
    library = (events.join(measured, on=KEY).join(outcomes(signals, benchmark, reference), on=KEY, how="left")
               .with_columns(pl.lit(config["version"]).alias("version")))
    if known is not None and signals.height:   # keep what is older than this query covers
        library = pl.concat([known.filter(pl.col("signal_date") < signals["signal_date"].min()), library], how="diagonal")
    return library.sort("signal_date", "symbol")


def load(store):
    """The saved library, or None. `store` comes from state.py."""
    content = store.read(FILE)
    return None if content is None else pl.read_parquet(BytesIO(content))


def save(library, store):
    target = BytesIO()
    library.write_parquet(target)
    store.write(FILE, target.getvalue())


def _percentiles(values, library):
    """Where each value falls among the library's values, centred on 0. A missing value counts as the middle."""
    result = np.zeros_like(values)
    for j in range(values.shape[1]):
        known = np.sort(library[:, j][np.isfinite(library[:, j])])
        valid = np.isfinite(values[:, j])
        if len(known):
            x = values[valid, j]
            result[valid, j] = (np.searchsorted(known, x, "left") + np.searchsorted(known, x, "right")) / (2 * len(known)) - 0.5
    return result


def _lookalike(target, past, strong, neighbors):
    """Share of the nearest past signals that were strong."""
    distance = ((_percentiles(past, past) - _percentiles(target[None], past)) ** 2).sum(axis=1)
    return float(strong[np.argsort(distance, kind="stable")[:neighbors]].mean())


def rate(library, strategy, config):
    """Volatility, look-alike score and strength of every signal of the rule. This is what a buy program should call.

    Each signal is compared only with trades that had finished before its event. The score is blank while fewer than
    twice the neighbours exist, and strength is blank until half of the recent signals have a score.
    """
    library = library.sort("signal_date", "symbol")
    values = library.select(MEASURES).cast(pl.Float64).fill_null(np.nan).to_numpy()
    finished = library["finished"].fill_null("9999").to_numpy()
    strong = library["excess"].fill_null(0.0).to_numpy() >= config["strong_excess"]
    rule = qualified(library.with_row_index("row"), strategy)
    rows, scored = [], []
    for row, symbol, event, volatility in rule.select("row", *KEY, "volatility").iter_rows():
        usable = finished < event
        score = strength = None
        if volatility is not None and usable.sum() >= 2 * config["neighbors"]:
            score = _lookalike(values[row], values[usable], strong[usable], config["neighbors"])
            recent = np.array([s for day, s in scored if day < event][-config["recent_signals"]:])
            if len(recent) >= config["recent_signals"] / 2:
                strength = float(((recent < score).sum() + (recent == score).sum() / 2) / len(recent))
            scored.append((event, score))
        rows.append((symbol, event, volatility, score, strength))
    schema = dict.fromkeys(KEY, pl.String) | dict.fromkeys(("volatility", "lookalike", "strength"), pl.Float64)
    return pl.DataFrame(rows, schema=schema, orient="row")


def windows(events, config):
    """The date range of bars that each event needs, ending the day before it."""
    return [{"symbol": symbol, "start": (date.fromisoformat(event) - timedelta(days=config["history_days"])).isoformat(),
             "event": event} for symbol, event in events.select(KEY).iter_rows()]
