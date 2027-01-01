-- Daily bars before each event, for the strength readings, and the benchmark over the same dates.
-- Bars from the event day onward are never returned for that event.
-- Parameters: first start, last event, JSON list of {"symbol", "start", "event"}, benchmark symbol.
WITH bars AS (
    SELECT symbol, CAST("timestamp" AS DATE) AS d, "open" AS o, high AS h, low AS l, "close" AS c, adjusted_close AS ac,
           CAST(volume AS DOUBLE) AS v, split_coefficient AS sc
    FROM dgai.time_series_adjusted
    WHERE "timestamp" >= ? AND "timestamp" < ?
      AND "open" > 0 AND "close" > 0 AND adjusted_close > 0
),
events AS (
    SELECT unnest(from_json(?, '[{"symbol": "VARCHAR", "start": "DATE", "event": "DATE"}]'), recursive := true)
)
SELECT b.symbol, CAST(b.d AS VARCHAR) AS session_date, b.o, b.h, b.l, b.c, b.ac, b.v, b.sc
FROM bars b JOIN events e ON e.symbol = b.symbol AND b.d >= e.start AND b.d < e.event
UNION
SELECT symbol, CAST(d AS VARCHAR), o, h, l, c, ac, v, sc
FROM bars WHERE symbol = ?
