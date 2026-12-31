-- Daily bars before each event, for the strength readings, and the benchmark over the same dates.
-- Bars from the event day onward are never returned for that event.
-- Parameters: first start, last event, JSON list of {"symbol", "start", "event"}, benchmark symbol.
WITH bars AS (
    SELECT symbol, CAST([timestamp] AS date) AS d, [open] AS o, high AS h, low AS l, [close] AS c, adjusted_close AS ac,
           CAST(volume AS float) AS v, split_coefficient AS sc
    FROM dgai.time_series_adjusted
    WHERE [timestamp] >= ? AND [timestamp] < ?
      AND [open] > 0 AND [close] > 0 AND adjusted_close > 0
),
events AS (
    SELECT symbol, start, event
    FROM OPENJSON(CAST(? AS nvarchar(max))) WITH (symbol nvarchar(20), start date, event date)
)
SELECT b.symbol, CONVERT(varchar(10), b.d, 23) AS session_date, b.o, b.h, b.l, b.c, b.ac, b.v, b.sc
FROM bars b JOIN events e ON e.symbol = b.symbol AND b.d >= e.start AND b.d < e.event
UNION
SELECT symbol, CONVERT(varchar(10), d, 23), o, h, l, c, ac, v, sc
FROM bars WHERE symbol = ?
