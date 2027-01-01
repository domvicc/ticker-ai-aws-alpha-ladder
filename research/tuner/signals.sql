-- Research only: sql/signals.sql with looser floors, daily highs and lows, and up to 120 sessions after each signal.
-- Prices are adjusted for splits and dividends. Parameters: warm-up start, first signal date.
WITH bars AS (
    SELECT symbol, CAST("timestamp" AS DATE) AS d,
           "open" * adjusted_close / "close" AS ao, high * adjusted_close / "close" AS ah,
           low * adjusted_close / "close" AS al, adjusted_close AS ac,
           "close" AS c, CAST(volume AS DOUBLE) AS v, "close" * volume AS dv, split_coefficient AS sc
    FROM dgai.time_series_adjusted
    WHERE "timestamp" >= ?
      AND "open" > 0 AND "close" > 0 AND adjusted_close > 0
      AND symbol NOT ILIKE 'Z_ZZT'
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
    SELECT s.symbol, s.d, s.k, s.c, s.ac, s.ao / s.prev_ac - 1 AS open_gap, s.v / s.v20 AS relative_volume, s.dv20,
           MAX(e.surprisePercentage) AS surprise_percent
    FROM days s
    JOIN dgai.earnings_history e ON e.symbol = s.symbol AND e.period_type = 'quarterly'
     AND e.reportedDate IN (CAST(s.d AS VARCHAR), CAST(s.prev_d AS VARCHAR))
    WHERE s.d >= ?
      AND s.ao / s.prev_ac - 1 >= 0.04 AND s.v >= 2 * s.v20 AND s.v20 > 0 AND e.surprisePercentage >= 0
      AND s.c >= 2 AND s.dv20 >= 1000000 AND s.sc = 1
      AND s.d - s.prev_d <= 7
    GROUP BY s.symbol, s.d, s.k, s.c, s.ac, s.ao / s.prev_ac - 1, s.v / s.v20, s.dv20
),
short_interest AS (
    SELECT k.symbol, k.d, f.daysToCoverQuantity AS days_to_cover,
           ROW_NUMBER() OVER (PARTITION BY k.symbol, k.d ORDER BY f.settlementDate DESC) AS recency
    FROM shocks k
    JOIN dgai.finra_short_interest f ON f.symbolCode = k.symbol
     AND f.settlementDate BETWEEN CAST(k.d - 45 AS VARCHAR) AND CAST(k.d - 14 AS VARCHAR)
)
SELECT s.symbol, CAST(s.d AS VARCHAR) AS signal_date, s.c AS signal_close, s.ac AS signal_adjusted,
       s.open_gap, s.relative_volume, s.dv20 AS average_dollar_volume, s.surprise_percent, i.days_to_cover,
       h.k - s.k AS session, CAST(h.d AS VARCHAR) AS session_date, h.ao, h.ah, h.al, h.ac
FROM shocks s
LEFT JOIN short_interest i ON i.symbol = s.symbol AND i.d = s.d AND i.recency = 1
LEFT JOIN days h ON h.symbol = s.symbol AND h.k BETWEEN s.k + 1 AND s.k + 120
     AND h.d - s.d <= CASE WHEN h.k - s.k <= 60 THEN 100 ELSE 200 END
