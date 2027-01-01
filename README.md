# ticker-ai-aws-alpha-ladder

**Uncrowded earnings shock. Long only.** When a stock gaps up at least 13% on a large earnings beat and heavy volume, buy the
next open, unless short sellers are already crowded in it. Drop it after 5 sessions if it is down, otherwise hold for 59.

The idea: the market is slow to finish repricing a real surprise. Heavy short interest is used only as a warning to stay out.

**Status: paper only.** Version 3 was chosen on 2026-12-30 after seeing all the data, so no period is a clean test of it. The
rule before it, version 2, was strong in 2018–2025 and failed its sealed 2026 test.

## The rule

| Step | Condition |
|---|---|
| Earnings | Reported EPS beat the estimate by ≥ 20% |
| Reaction day | Opens ≥ 13% above the prior close, volume ≥ 5 times its 20-day average |
| Short interest | Days to cover < 5, using a figure at least 14 days old. Skip the stock if there is none |
| Liquidity | Close ≥ $4, average ≥ $2M traded per day |
| Buy | The next session's open |
| Early check | If the 5th session closes below the buy price, sell at the next open |
| Sell | Otherwise, the close of the 59th session |
| Size | 20% of equity each. With more than five positions, they share 100% equally. Spare cash goes in SPY |

`config/strategy.json` holds these values. `config/strategy_v2.json` keeps the previous rule: gap ≥ 10%, close ≥ $5, ≥ $5M
traded per day, 60 sessions and no early check.

## Evidence for version 3

Measured as in the version 2 tables below, on prices to 2026-12-29. Portfolio figures are after 0.25% per side.

| Period | Trades | Excess per trade | t | Annual return | Max drawdown | SPY return |
|---|---:|---:|---:|---:|---:|---:|
| 2018–2021 | 87 | +10.8% | 3.0 | +65% | −32% | +17% |
| 2022–2025 | 207 | +7.0% | 3.1 | +41% | −44% | +11% |
| 2026 to 29 December | 52 | +0.3% | −0.5 | +53% | −26% | +9% |

- **These figures are flattered.** The settings were picked from the same years they are measured on.
- **The early check depends on resizing.** Its gain comes from moving money into the remaining positions, which the backtest
  does every session at no cost.
- The largest fall over the whole period was 53%, and 41% of trades made money.

## Evidence for version 2

Excess return is against the average liquid stock over the same 60 sessions, before costs. The t value is by month.

| Period | Trades | Excess per trade | t | Same setup, days to cover ≥ 5 |
|---|---:|---:|---:|---:|
| 2018–2021 | 114 | +9.4% | 2.8 | +0.3% |
| 2022–2025 | 223 | +4.7% | 2.7 | −1.3% |
| **2026, sealed test** | **53** | **−3.7%** | **−0.9** (by trade) | −0.8% |

Ten more 2026 trades were still open on 2026-12-22, at +17.5% excess so far. With them, 2026 is about zero.

Portfolio with no borrowing, after 0.25% per side:

| Period | Annual return | Max drawdown | SPY return | SPY drawdown |
|---|---:|---:|---:|---:|
| 2018–2021 | +51% | −33% | +17% | −34% |
| 2022–2025 | +22% | −51% | +11% | −25% |
| 2018–2025 | +36% | −51% | +14% | −34% |
| 2026 to 22 December | +11% | −30% | +8% | −12% |

- **2020 did much of the work**, at +146%. Without it, the other seven years average about 24% a year, against 13% for SPY.
- **Borrowing made it worse.** At up to 2 times equity the 2018–2025 return was 46% a year, with a 77% drawdown.
- All 13 one-at-a-time changes to the gap, beat, volume, short interest, holding period and liquidity settings beat the average
  stock in both earlier periods.
- The volume filter came from 2005–2017, where trades that passed it averaged about +3% excess. The short interest filter was
  found in 2018–2025, so those years flatter it, and it did not help in 2026.
- **The 2026 test is spent.** Any change to the rule now needs new data, which means forward trades.

### Tested and rejected

| Idea | Result |
|---|---|
| Buying one-year-high breakouts, up 10% on 3 times volume | Trailed the average stock by 5% to 8% over 60 sessions |
| Short squeeze: buying earnings shocks with high short interest | No edge. Short sellers were usually right |
| Holding big winners overnight to sell into the next open | About zero, and negative after 2021 |
| Buying one-day falls of 10% or more | Inconsistent, and about zero after costs since 2022 |
| Insider buying after a 30% fall | Only +2% to +4% better than other fallen stocks |
| Buying only when SPY is above its 200-day average | Lower return, no better drawdown |
| Shorting stocks after a 50% spike | Not used. This project is long only |

## What can break it

1. **It may already be gone.** 2026 is the most recent evidence and the only clean test, and it failed.
2. **Drawdown.** Half the account was lost at one point without any borrowing. Single trades have lost more than 60%.
3. **Missing stocks.** Few delisted stocks have prices in the lake. That flatters any strategy that buys, most of all in the
   early years.
4. **Rebalancing.** The backtest resets every position to equal weight each session at no cost. Real results will differ.
   `daily` does not resize positions that are already open.

## Strength of a signal

Each signal of the rule gets three readings. They use nothing from the event day onward. They never decide what to buy or when
to sell, but `daily` uses `strength` to set the size of a purchase.

| Reading | Meaning |
|---|---|
| `volatility` | Average daily range over 14 sessions, as a share of price |
| `lookalike` | Share of the 50 most similar earlier signals that went on to beat SPY by 30% or more |
| `strength` | Where `lookalike` ranks among the rule's last 40 signals, from 0 (weak) to 1 (strong) |

Similar means close on 12 measures: volatility, 20-session and 12-month momentum, distance from the 200-day average and the
one-year high, RSI, ADX, volume trend, money flow, beta to SPY, days to cover and average dollar volume. Earlier signals come
from looser limits than the rule (`config/strength.json`), and count only once their holding period has ended.

Results for 2020 to 29 December 2026, with each signal rated as it would have been on its own date:

| Strength | Trades | Average above SPY | Beat SPY by 30% | Trailed SPY by 15% |
|---|---:|---:|---:|---:|
| Weak, below 1/3 | 98 | +1.1% | 8% | 11% |
| Middle | 92 | +0.3% | 12% | 18% |
| Strong, 2/3 and above | 112 | +11.4% | 16% | 12% |

- **Do not use it to skip trades.** Skipping weak signals changed the annual return from 41% to 32% in 2022–2025 and from 53%
  to 60% in 2026. That is about what skipping at random does.
- **It is not proven.** These years were already seen, many scores were tried, and the median trade loses in every group.
- **Use it for size instead.** Sizing from 2.5% to 7.5% returned more than 5% each, and more than 88% of random shuffles of the
  same scores in 2022–2025 and 89% in 2026.

Results from 2020 to 29 December 2026 when trading as `daily` does, without resizing open positions, after costs:

| Size and spare money | Annual return | Max drawdown | 2022 |
|---|---:|---:|---:|
| 5% each, cash | +19% | −19% | 0% |
| 2.5% to 7.5% by strength, cash | +22% | −21% | 0% |
| 5% each, SPY | +28% | −33% | −14% |
| **2.5% to 7.5% by strength, SPY (used by `daily`)** | **+31%** | **−33%** | **−14%** |
| Only SPY | +14% | −34% | −18% |

These years were already seen too, so the figures are flattered. At these sizes about two thirds of the money is in SPY.

`alpha_ladder.strength.rate(library, strategy, settings)` returns the readings of every signal.

```powershell
.\.venv\Scripts\python.exe -B -m research.strength_test   # reproduce the figures by strength
.\.venv\Scripts\python.exe -B -m research.sizing_test     # reproduce the figures by size and spare money
```

## Size ladder

`config/ladder.json` proposes the size per position for real money, from forward results: 5%, 10%, then 20%. Paper trades use
`config/trading.json` instead.

- **Up one rung:** 40 closed trades that beat SPY by an average of ≥ 2%, with t ≥ 1.5.
- **Down one rung:** a 25% drawdown.

## Setup and use

Requires Python 3.10 or later and the `dgai-ticker-ai` AWS profile.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pip install -e C:\appdev\ticker-ai-calcs       # indicators for the strength readings
.\.venv\Scripts\python.exe -m pip install -e C:\appdev\ticker-ai-aws-alpaca  # Alpaca access
.\.venv\Scripts\python.exe -B -m pytest      # no connection needed
aws login --profile dgai-ticker-ai
.\run.cmd extract                            # S3 to data/, and the library of past signals
.\run.cmd backtest                           # all periods and cost scenarios
.\run.cmd scan --equity 10000                # the rule's whole current portfolio, at 5% per stock
.\run.cmd account                            # check the Alpaca paper connection. Sends nothing
.\run.cmd daily --preview                    # show the next orders. Sends and saves nothing
.\run.cmd daily                              # update the forward log and send the orders to the paper account
```

### Data

The data is in the S3 bucket `ticker-ai-alpha-raw`, one Parquet file per stock, or per date for FINRA. The loader in
`ticker-ai-aws-alpha` fills it. DuckDB runs the files in `sql/` on it, where `dgai.<dataset>` stands for the files of a dataset.

- **Unfinished loads are refused.** Every command that reads S3 stops if the last full load of a dataset is missing or not
  usable. `daily` also stops while new prices are still loading, because it would miss signals.
- **Companies with "test" in their name are left out,** in any case. That filter is meant for test tickers, but it also drops
  Aehr Test Systems (AEHR), inTest (INTT) and Whitestone REIT (WSR). It is kept
  because the rule was tested that way.
- **Synapse is no longer used.** On 2027-01-01 both sources gave the same 356 signals of the rule since 2018 and the same
  2018–2025 backtest. Commit history has the old queries.

### Saved files

`orders.csv`, `trades.csv`, `started.txt` and `strength.parquet` are in `s3://ticker-ai-alpha-raw/_models/alpha-ladder`, so that every
computer and container uses the same record of this project's shares.

- **Two runs at once are safe.** A run replaces a file only if nobody changed it since it was read. Otherwise it stops before it
  orders.
- **Another place:** put `--state <folder or s3://...>` before the command, or set `ALPHA_LADDER_STATE`. Never trade with two
  places, because each would count only its own orders.
- **Old versions** of a replaced file stay in the bucket for 7 days.

### Running in AWS

- **Sign-in:** in a container or Lambda, the role is used. On a computer it is `AWS_PROFILE`, or `dgai-ticker-ai`.
- **The role needs** to read the datasets, read and write the saved files, list the bucket, and read `alpaca-paper-key` and `alpaca-paper-secret`.
- **Exit code:** `daily` ends with 1 if an order was not sent, prices are out of date, or strength is missing, and lists the reasons under
  `NEEDS ATTENTION`. Running it again is safe. `--preview` ends with 0 even then.

### Paper trading

Run `daily` once per trading day, after that day's prices have loaded, between 7:00 PM ET and 9:28 AM ET the next morning. It
sends the orders right away, for the next open or close. At other times it updates the log and asks you to run it again.

- **Paper only.** There is no live option.
- **Its own money.** The account is shared, so this project counts only its own $10,000 and its own shares, from
  `orders.csv`. It never sells shares that another project bought, and never borrows.
- **Size.** 5% of this project's money, moved by `strength` to between 2.5% and 7.5%. A signal without a strength gets 5%.
  Orders at the open must be whole shares, so a stock that costs more than its amount is skipped.
- **Spare money is in SPY.** It is sold as needed to pay for a new signal at the same open. SPY is not bought while prices are
  out of date.
- **Running it twice is safe.** Every order is saved before it is sent, and none is sent twice.
- **A missed buy is skipped. A missed sale is not:** it goes out for the next open, the next time `daily` runs.
- **No stop-loss.** If `daily` stops running, nothing is sold.
- **To stop buying,** set `buying` to `false` in `config/trading.json`. Scheduled sales continue.
- `CHECK` lines need a look in Alpaca, for example after a stock split.

`orders.csv` holds each order and its fill. Keep it: it is the only record of which shares belong to this project. Paper fills
are simulated, so they test the connection rather than the strategy.

### Forward log

`trades.csv` follows the rule itself, whether or not Alpaca filled the orders.

- `trades.csv` holds one row per new signal, from the first run onward. It is the only copy, so keep it.
- Each row compares the stock with SPY from the same open to the same close. Closed rows never change.
- `missed` means the signal was first seen after the opening order deadline. It does not count towards the target.
- Prices are official opens and closes, not Alpaca fills.
- `volatility`, `lookalike` and `strength` are filled in once and never change. If they cannot be worked out, `daily` prints a
  warning, still shows its buys and sells, and tries again on the next run.
- After a gap of two weeks or more without `daily`, run `extract` to complete the library of past signals.
- New positions shrink when needed so that the total stays within 100%.

| File | Purpose |
|---|---|
| `alpha_ladder/sources.py` | Connects to S3, and runs the SQL files |
| `sql/signals.sql` | Finds earnings shocks and the 60 sessions after each |
| `sql/benchmark.sql` | Daily SPY returns |
| `sql/history.sql` | Daily bars before each event, for the strength readings |
| `config/strategy_v2.json` | The previous rule, for comparison |
| `alpha_ladder/strategy.py` | Rule, position size and trade plan |
| `alpha_ladder/backtest.py` | Portfolio simulation and report |
| `alpha_ladder/strength.py` | Strength of a signal, from data before the event |
| `alpha_ladder/state.py` | Keeps the saved files in S3, or in a local folder |
| `alpha_ladder/ladder.py` | Size changes from forward results |
| `alpha_ladder/forward.py` | Forward log against SPY |
| `alpha_ladder/broker.py` | Alpaca paper connection, and when Alpaca accepts orders |
| `alpha_ladder/orders.py` | Sends the orders and keeps this project's record. It has no way to open a short |
| `config/trading.json` | Paper trading: buying on or off, starting money and size |
| `research/holdout_2026_trades.csv` | Every 2026 trade |

## Tuning page

`research/tuner/tuner.html` shows how the rule would have done with other settings: entry limits, holding period, stop loss,
take profit, trailing stop, position sizing, costs and dates. Open it in a browser. It works offline and changes nothing live.

```powershell
.\.venv\Scripts\python.exe -B -m research.tuner.build --refresh   # query S3, then rebuild the page
.\.venv\Scripts\python.exe -B -m research.tuner.build             # rebuild from the last query
```

- The page holds about 12,400 signals, from looser limits than the rule: gap ≥ 4%, volume ≥ 2 times, beat ≥ 0%, close ≥ $2,
  ≥ $1M traded per day, and up to 120 sessions of prices.
- On loading, it checks that the frozen rule gives the same results as `alpha_ladder/backtest.py`, and warns if not.
- When one day reaches both the stop and the target, it assumes the stop came first. A gap past a stop sells at the open.
- "Frozen rule" on the page means `config/strategy.json` when the page was built. Links list only the settings that differ from
  it, so a link made before a rebuild can mean something else afterwards.
- Git ignores the page, because it contains the price data. All periods have been seen, so a better setting found here still
  needs forward trades.

## Alpaca notes

From [Alpaca's order documentation](https://docs.alpaca.markets/us/docs/orders-at-alpaca), read on 2026-12-30:

- Orders for the open are refused from 9:28 AM to 7:00 PM ET, and orders for the close from 3:50 PM to 7:00 PM ET. After 7:00 PM
  they wait for the next session.
- Neither accepts fractional shares, so small accounts must round to whole shares.
- The page marks both order types "contact the sales team". The paper account accepted an order for the open on 2026-12-30.
  An order for the close has not been tried yet. Check both again on a live account.

## Still to do

1. Try an order for the close on the paper account.
2. Compare Alpaca's fills with the official prices in the forward log.
3. Before live trading: a loss limit, a schedule for `daily`, and a separate plan.
