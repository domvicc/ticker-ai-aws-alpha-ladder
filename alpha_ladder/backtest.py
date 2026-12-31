"""Portfolio backtest. Positions are reset to equal weight every session and idle cash earns the benchmark."""

from math import sqrt
from statistics import mean, stdev

import polars as pl

from alpha_ladder.strategy import holdings, position_weight


def trade_returns(signals, config):
    """Return of each completed trade before costs, as (signal_date, symbol, return)."""
    done = (
        holdings(signals, config).filter(pl.col("complete"))
        .group_by("signal_date", "symbol")
        .agg(((pl.col("session_return") + 1).product() - 1).alias("result"))
        .sort("signal_date", "symbol")
    )
    return done.select("signal_date", "symbol", "result").rows()


def daily_returns(signals, benchmark, config, cost):
    """Portfolio return for each benchmark session, as (date, portfolio return, benchmark return)."""
    held = (
        holdings(signals, config)
        .group_by("session_date")
        .agg(pl.len().alias("n"), pl.col("session_return").sum().alias("total"),
             ((pl.col("session") == 1).sum() + pl.col("sold").sum()).alias("sides"))
    )
    days = {row["session_date"]: row for row in held.iter_rows(named=True)}
    result = []
    for date, index_return in (benchmark.select("session_date", "session_return")
                               .drop_nulls().sort("session_date").iter_rows()):
        day = days.get(date, {"n": 0, "total": 0.0, "sides": 0})
        weight = position_weight(day["n"], config["sizing"])
        gross = weight * day["n"]
        value = weight * (day["total"] - cost["cost_per_side"] * day["sides"])
        value += max(1 - gross, 0) * index_return - max(gross - 1, 0) * cost["margin_rate"] / 252
        result.append((date, value, index_return))
    return result


def performance(returns):
    equity = peak = 1.0
    drawdown = 0.0
    for value in returns:
        equity *= 1 + value
        peak = max(peak, equity)
        drawdown = min(drawdown, equity / peak - 1)
    return {"growth": equity, "annual": equity ** (252 / len(returns)) - 1, "max_drawdown": drawdown}


def report(signals, benchmark, config):
    rows = []
    trades = trade_returns(signals, config)
    for name, period in config["periods"].items():
        inside = [r for date, _, r in trades if period["start"] <= date < period["end"]]
        for scenario, cost in config["costs"].items():
            days = [d for d in daily_returns(signals, benchmark, config, cost)
                    if period["start"] <= d[0] < period["end"]]
            if not days:
                continue
            ours, index = performance([d[1] for d in days]), performance([d[2] for d in days])
            rows.append({"period": name, "costs": scenario, "completed_trades": len(inside),
                         "mean_trade": mean(inside) if inside else None,
                         "annual": ours["annual"], "max_drawdown": ours["max_drawdown"],
                         "index_annual": index["annual"], "index_max_drawdown": index["max_drawdown"]})
    return rows


def t_stat(values):
    return mean(values) / (stdev(values) / sqrt(len(values))) if len(values) > 1 and stdev(values) > 0 else 0.0
