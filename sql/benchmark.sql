-- Daily total return of one fund. Parameters: symbol, start.
SELECT CONVERT(varchar(10), CAST([timestamp] AS date), 23) AS session_date,
       adjusted_close / LAG(adjusted_close) OVER (ORDER BY [timestamp]) - 1 AS session_return,
       [close] / [open] - 1 AS open_to_close
FROM dgai.time_series_adjusted
WHERE symbol = ? AND [timestamp] >= ? AND adjusted_close > 0 AND [open] > 0
