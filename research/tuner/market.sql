-- Research only: daily returns of SPY and of the average liquid stock (price >= $5 and >= $5M a day, known the day before).
-- Parameters: warm-up start, first date.
WITH bars AS (
    SELECT symbol, CAST([timestamp] AS date) AS d, [open] * adjusted_close / [close] AS ao, adjusted_close AS ac,
           [close] AS c, [close] * volume AS dv,
           CASE WHEN symbol IN (SELECT Symbol FROM dgai.company_overview
                                WHERE AssetType = 'Common Stock' AND Name NOT LIKE '%TEST%') THEN 1 ELSE 0 END AS stock
    FROM dgai.time_series_adjusted
    WHERE [timestamp] >= ?
      AND [open] > 0 AND [close] > 0 AND adjusted_close > 0
      AND symbol <> '' AND symbol NOT LIKE 'Z_ZZT'
),
days AS (
    SELECT *,
        LAG(d)  OVER (PARTITION BY symbol ORDER BY d) AS prev_d,
        LAG(ac) OVER (PARTITION BY symbol ORDER BY d) AS prev_ac,
        LAG(c)  OVER (PARTITION BY symbol ORDER BY d) AS prev_c,
        AVG(dv) OVER (PARTITION BY symbol ORDER BY d ROWS BETWEEN 20 PRECEDING AND 1 PRECEDING) AS dv20
    FROM bars
)
SELECT CONVERT(varchar(10), d, 23) AS session_date,
       MAX(CASE WHEN symbol = 'SPY' THEN ac / prev_ac - 1 END) AS spy_return,
       MAX(CASE WHEN symbol = 'SPY' THEN ac / ao - 1 END) AS spy_open_to_close,
       AVG(CASE WHEN stock = 1 AND prev_c >= 5 AND dv20 >= 5000000 AND ac / prev_ac BETWEEN 0.1 AND 5 THEN ac / prev_ac - 1 END) AS stock_return,
       AVG(CASE WHEN stock = 1 AND prev_c >= 5 AND dv20 >= 5000000 AND ac / ao BETWEEN 0.1 AND 5 THEN ac / ao - 1 END) AS stock_open_to_close,
       SUM(CASE WHEN stock = 1 AND prev_c >= 5 AND dv20 >= 5000000 THEN 1 ELSE 0 END) AS stocks
FROM days
WHERE d >= ? AND DATEDIFF(day, prev_d, d) <= 7
GROUP BY d
