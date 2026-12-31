"""Query Synapse for earnings shocks and the benchmark, and cache them as Parquet."""

import json
from contextlib import closing
from datetime import date, timedelta

import polars as pl

from alpha_ladder.strategy import ROOT
from alpha_ladder.strength import windows

SIGNALS = ROOT / "data" / "signals.parquet"
BENCHMARK = ROOT / "data" / "benchmark.parquet"
FIRST_SIGNAL = date(2018, 1, 15)   # short interest starts at the end of 2017
SYNAPSE_PARAMETERS = {
    "SERVER": "synapse-server",
    "DATABASE": "synapse-database-dvic-ticker",
    "UID": "synapse-username",
    "PWD": "synapse-password",
}
TEXT = ("symbol", "signal_date", "session_date", "short_settlement_date")


def connection_string(profile, region):
    import boto3

    client = boto3.Session(profile_name=profile).client("ssm", region_name=region)
    response = client.get_parameters(Names=list(SYNAPSE_PARAMETERS.values()), WithDecryption=True)
    values = {item["Name"]: item["Value"] for item in response["Parameters"]}
    missing = [name for name in SYNAPSE_PARAMETERS.values() if not values.get(name, "").strip()]
    if missing:
        raise SystemExit(f"Missing Parameter Store settings: {', '.join(missing)}.")
    parts = ["DRIVER={ODBC Driver 18 for SQL Server}"]
    for key, name in SYNAPSE_PARAMETERS.items():
        parts.append(f"{key}={{{values[name].replace('}', '}}')}}}")
    return ";".join([*parts, "Encrypt=yes", "TrustServerCertificate=no"]) + ";"


def _query(name, parameters, profile, region):
    import pyodbc

    sql = (ROOT / "sql" / name).read_text(encoding="utf-8")
    with closing(pyodbc.connect(connection_string(profile, region), timeout=15)) as connection:
        cursor = connection.cursor()
        cursor.execute(sql, parameters)
        names = [column[0] for column in cursor.description]
        rows = [tuple(v if n in TEXT or v is None else float(v) for n, v in zip(names, row)) for row in cursor]
    return pl.DataFrame(rows, schema={n: pl.String if n in TEXT else pl.Float64 for n in names}, orient="row")


def query_signals(start, end, profile, region):
    """Signals dated in [start, end), with one row per session held. Both are datetime.date."""
    warm_up = start - timedelta(days=60)
    frame = _query("signals.sql", [warm_up.isoformat(), end.isoformat(), start.isoformat()], profile, region)
    if frame.select("symbol", "signal_date", "session").is_duplicated().any():
        raise SystemExit("The source returned duplicate signal rows.")
    return frame


def query_benchmark(symbol, start, profile, region):
    return _query("benchmark.sql", [symbol, start.isoformat()], profile, region)


def query_history(events, config, symbol, profile, region):
    """Daily bars before each event, and those of the benchmark symbol. `config` is config/strength.json."""
    wanted = windows(events, config)
    span = min(w["start"] for w in wanted), max(w["event"] for w in wanted)
    return _query("history.sql", [*span, json.dumps(wanted), symbol], profile, region)


def refresh(config, profile, region):
    end = date.today() + timedelta(days=1)
    signals = query_signals(FIRST_SIGNAL, end, profile, region)
    benchmark = query_benchmark(config["sizing"]["idle_symbol"], FIRST_SIGNAL, profile, region)
    SIGNALS.parent.mkdir(exist_ok=True)
    signals.write_parquet(SIGNALS)
    benchmark.write_parquet(BENCHMARK)
    return f"Saved {signals.height:,} signal rows and {benchmark.height:,} benchmark sessions to {SIGNALS.parent}."
