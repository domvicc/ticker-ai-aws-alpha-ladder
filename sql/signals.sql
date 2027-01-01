-- One row per earnings shock and session held (1 to 60). A signal with no later session yet has one row with a blank session.
-- Thresholds here are loose floors. config/strategy.json applies the traded rule.
-- Parameters: warm-up start, end (exclusive), first signal date.
WITH bars AS (
    SELECT symbol, CAST("timestamp" AS DATE) AS d,
           "open" * adjusted_close / "close" AS ao, adjusted_close AS ac,
           "open" AS o, "close" AS c, CAST(volume AS DOUBLE) AS v, "close" * volume AS dv, split_coefficient AS sc
    FROM dgai.time_series_adjusted
    WHERE "timestamp" >= ? AND "timestamp" < ?
      AND "open" > 0 AND "close" > 0 AND adjusted_close > 0
      AND symbol NOT ILIKE 'Z_ZZT'   -- Nasdaq test tickers such as ZXZZT
      -- ILIKE ignores case, as Synapse did. It also leaves out AEHR, INTT and WSR, whose names contain "test". That is kept on
      -- purpose, so that the results stay the same. Letting them in would be a change of the rule.
      AND symbol IN (SELECT Symbol FROM dgai.company_overview
                     WHERE AssetType = 'Common Stock' AND Name NOT ILIKE '%TEST%')
),
days AS (
    SELECT *,
        LAG(d)  OVER (PARTITION BY symbol ORDER BY d) AS prev_d,
        LAG(ac) OVER (PARTITION BY symbol ORDER BY d) AS prev_ac,
        AVG(v)  OVER (PARTITION BY symbol ORDER BY d ROWS BETWEEN 20 PRECEDING AND 1 PRECEDING) AS v20,
        AVG(dv) OVER (PARTITION BY symbol ORDER BY d ROWS BETWEEN 20 PRECEDING AND 1 PRECEDING) AS dv20,
        ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY d) AS k
    FROM bars
),
shocks AS (
    SELECT s.symbol, s.d, s.k, s.c, s.ao / s.prev_ac - 1 AS open_gap, s.v / s.v20 AS relative_volume, s.dv20,
           MAX(e.surprisePercentage) AS surprise_percent
    FROM days s
    JOIN dgai.earnings_history e ON e.symbol = s.symbol AND e.period_type = 'quarterly'
     AND e.reportedDate IN (CAST(s.d AS VARCHAR), CAST(s.prev_d AS VARCHAR))
    WHERE s.d >= ?
      AND s.ao / s.prev_ac - 1 >= 0.07 AND s.v >= 3 * s.v20 AND e.surprisePercentage >= 10
      AND s.c >= 4 AND s.dv20 >= 2000000 AND s.sc = 1
      AND s.d - s.prev_d <= 7
    GROUP BY s.symbol, s.d, s.k, s.c, s.ao / s.prev_ac - 1, s.v / s.v20, s.dv20
),
-- FINRA publishes about 7 business days after settlement, so only figures at least 14 days old are used.
short_interest AS (
    SELECT k.symbol, k.d, f.settlementDate, f.daysToCoverQuantity AS days_to_cover,
           ROW_NUMBER() OVER (PARTITION BY k.symbol, k.d ORDER BY f.settlementDate DESC) AS recency
    FROM shocks k
    JOIN dgai.finra_short_interest f ON f.symbolCode = k.symbol
     AND f.settlementDate BETWEEN CAST(k.d - 45 AS VARCHAR) AND CAST(k.d - 14 AS VARCHAR)
)
SELECT s.symbol, CAST(s.d AS VARCHAR) AS signal_date, s.c AS signal_close,
       s.open_gap, s.relative_volume, s.dv20 AS average_dollar_volume, s.surprise_percent,
       i.settlementDate AS short_settlement_date, i.days_to_cover,
       h.k - s.k AS session, CAST(h.d AS VARCHAR) AS session_date,
       CASE WHEN h.k = s.k + 1 THEN h.ac / h.ao ELSE h.ac / h.prev_ac END - 1 AS session_return,
       h.o AS session_open, h.c AS session_close
FROM shocks s
LEFT JOIN short_interest i ON i.symbol = s.symbol AND i.d = s.d AND i.recency = 1
LEFT JOIN days h ON h.symbol = s.symbol AND h.k BETWEEN s.k + 1 AND s.k + 60
     AND h.d - s.d <= 100   -- a relisted stock can resume years later
