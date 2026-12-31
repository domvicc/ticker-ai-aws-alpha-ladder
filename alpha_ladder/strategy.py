"""The uncrowded earnings shock. Long only: this package has no way to open a short.

Buy at the next open after a stock gaps up on a large earnings beat and heavy volume, unless short sellers
are already crowded in it. Sell at the close of the last session, or earlier if the trade is down at the early check.
"""

import json
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]


def load_config(name="strategy"):
    return json.loads((ROOT / "config" / f"{name}.json").read_text(encoding="utf-8"))


def qualified(signals, config):
    """Rows that meet the rule. A stock with no short interest on file is skipped, not assumed to be uncrowded."""
    rule = config["signal"]
    return signals.filter(
        (pl.col("surprise_percent") >= rule["min_surprise_percent"])
        & (pl.col("open_gap") >= rule["min_open_gap"])
        & (pl.col("relative_volume") >= rule["min_relative_volume"])
        & (pl.col("days_to_cover") < rule["max_days_to_cover"])
        & (pl.col("signal_close") >= rule["min_close"])
        & (pl.col("average_dollar_volume") >= rule["min_average_dollar_volume"])
    )


def fails_check(sessions, gain, config):
    """Whether a trade held for this many sessions is weak at the early check, so that it sells at the next open."""
    check = config["exit"].get("early_check")
    return bool(check) and sessions == check["after_sessions"] and round(gain, 6) < check["min_gain"]


def holdings(signals, config):
    """One row per session that each qualified trade is held.

    `complete` means the whole holding period is on record, even if the trade sold early. `sold` marks the sale.
    A trade that fails the early check sells at the next open, so its last row has only the overnight return.
    """
    hold, check = config["exit"]["hold_sessions"], config["exit"].get("early_check")
    trade, session = ["signal_date", "symbol"], pl.col("session")
    rows = (
        qualified(signals, config).filter(session <= hold).sort(*trade, "session")
        .with_columns((pl.len().over(trade) == hold).alias("complete"), (session == hold).alias("sold"))
    )
    if not check:
        return rows
    after, sale = check["after_sessions"], session == check["after_sessions"] + 1
    overnight = (pl.col("session_return") + 1) * pl.col("session_open") / pl.col("session_close") - 1
    return (
        rows.with_columns(((pl.col("session_return") + 1).cum_prod().over(trade) - 1).round(6).alias("gain"))
        .with_columns(((session == after) & (pl.col("gain") < check["min_gain"])).any().over(trade).alias("weak"))
        .filter(~pl.col("weak") | (session <= after + 1))
        .with_columns(pl.when(pl.col("weak") & sale).then(overnight).otherwise(pl.col("session_return"))
                      .alias("session_return"),
                      (pl.col("sold") | (pl.col("weak") & sale)).alias("sold"))
        .drop("gain", "weak")
    )


def position_weight(open_positions, sizing):
    """Share of equity in each position. Positions shrink together once the exposure limit is reached."""
    if open_positions == 0:
        return 0.0
    return min(sizing["fraction_per_position"], sizing["max_gross_exposure"] / open_positions)


def plan(signals, equity, config):
    """Current model portfolio: what to buy or sell at the next open, hold, and sell at the next close."""
    hold, check = config["exit"]["hold_sessions"], config["exit"].get("early_check")
    after = check["after_sessions"] if check else hold
    weak = (pl.col("held") >= after) & (pl.col("gain") < (check["min_gain"] if check else 0.0))
    current = (
        qualified(signals, config)
        .group_by("symbol", "signal_date", "signal_close", "days_to_cover", "surprise_percent")
        .agg(pl.col("session").max().fill_null(0).cast(pl.Int64).alias("held"),
             ((pl.col("session_return") + 1).filter(pl.col("session") <= after).product() - 1).round(6).alias("gain"))
        .filter((pl.col("held") < hold) & ~(weak & (pl.col("held") > after)))
        .sort("signal_date", "symbol")
    )
    weight = position_weight(current.height, config["sizing"])
    return current.with_columns(
        pl.when(pl.col("held") == 0).then(pl.lit("BUY at open"))
        .when(weak).then(pl.lit("SELL at open"))
        .when(pl.col("held") == hold - 1).then(pl.lit("SELL at close"))
        .otherwise(pl.lit("hold")).alias("action"),
        pl.lit(round(equity * weight, 2)).alias("target_dollars"),
    ).drop("gain")
