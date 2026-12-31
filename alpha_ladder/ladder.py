"""Position size is earned from forward results, one rung at a time."""

from statistics import mean

from alpha_ladder.backtest import performance, t_stat


def next_rung(current, excess_returns, daily, config):
    """Return the rung index to trade next.

    `excess_returns` holds each trade closed on this rung, minus the benchmark over the same sessions.
    `daily` holds the portfolio's daily returns on this rung.
    """
    up = config["promote"]
    if daily and performance(daily)["max_drawdown"] <= config["demote"]["max_drawdown"]:
        return max(current - 1, 0)
    ready = (len(excess_returns) >= up["min_trades"]
             and mean(excess_returns) >= up["min_mean_excess"]
             and t_stat(excess_returns) >= up["min_t_stat"])
    return min(current + 1, len(config["rungs"]) - 1) if ready else current
