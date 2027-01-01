"""Where the data comes from: the Parquet files in S3, read with DuckDB.

Synapse is still here to compare the two, and only for that. To retire it, delete the Synapse class, sql/synapse and pyodbc.
"""

import json
import re
from contextlib import closing

import polars as pl

from alpha_ladder.strategy import ROOT

BUCKET = "ticker-ai-alpha-raw"   # filled by ticker-ai-aws-alpha
DATASETS = ("finra_short_interest", "company_overview", "earnings_history", "time_series_adjusted")
SQL = ROOT / "sql"
THREADS = 64   # each one waits for S3 most of the time, and there is one small file per stock
TEXT = {"symbol", "signal_date", "session_date", "short_settlement_date"}
SYNAPSE_PARAMETERS = {
    "SERVER": "synapse-server",
    "DATABASE": "synapse-database-dvic-ticker",
    "UID": "synapse-username",
    "PWD": "synapse-password",
}


def connect(name, profile, region):
    return {"s3": S3, "synapse": Synapse}[name](profile, region)


def loaded_session(records):
    """The trading day that the last full load covers. `records` holds the record of each dataset, or None."""
    for name in DATASETS:
        record = records.get(name)
        if not (record and record["usable"]):
            raise SystemExit(f"The S3 data is not ready: the last full load of {name} "
                             + ("is missing." if not record else "did not end well. See its record in _runs."))
    return records["time_series_adjusted"]["session"]


class S3:
    """Runs the files in sql/, where dgai.<dataset> stands for the Parquet files of that dataset.

    `session` is the trading day of the last full load. Newer prices mean that a load is still running.
    """

    def __init__(self, profile=None, region=None, root=f"s3://{BUCKET}"):
        import duckdb

        self.root, self.session = root, None
        self.database = duckdb.connect(config={"threads": THREADS})
        if root.startswith("s3://"):
            self._sign_in(profile, region)

    def _sign_in(self, profile, region):
        import boto3

        session = boto3.Session(profile_name=profile or None, region_name=region)
        self.session = loaded_session(self._records(session.client("s3")))
        # DuckDB cannot use an `aws login` profile itself, so it gets the credentials that boto3 found.
        keys = session.get_credentials().get_frozen_credentials()
        self.database.execute("INSTALL httpfs")
        self.database.execute("LOAD httpfs")
        self.database.execute("CREATE SECRET (TYPE s3, KEY_ID ?, SECRET ?, SESSION_TOKEN ?, REGION ?)",
                              [keys.access_key, keys.secret_key, keys.token or "", session.region_name])

    def _records(self, client):
        records = {}
        for name in DATASETS:
            try:
                records[name] = json.loads(client.get_object(Bucket=BUCKET, Key=f"_runs/{name}.json")["Body"].read())
            except client.exceptions.NoSuchKey:
                records[name] = None
        return records

    def _files(self, name, symbols):
        if name not in DATASETS:
            raise ValueError(f"unknown dataset {name}")
        folder = f"{self.root}/{name}/{name}"
        if symbols is None:
            return f"read_parquet('{folder}_*_data.parquet')"
        safe = sorted({re.sub(r"[^A-Z0-9.-]", "_", symbol) for symbol in symbols})   # as the loader names its files
        return "read_parquet([" + ", ".join(f"'{folder}_{symbol}_data.parquet'" for symbol in safe) + "])"

    def query(self, name, parameters, symbols=None, folder=SQL):
        """Run one SQL file. `symbols` limits which price files are opened, for a query that needs only a few stocks."""
        sql = re.sub(r"dgai\.(\w+)", lambda match: self._files(match[1], symbols), (folder / name).read_text(encoding="utf-8"))
        frame = pl.DataFrame(self.database.cursor().sql(sql, params=parameters))   # a cursor per call, for threads
        return frame.cast({column: pl.String if column in TEXT else pl.Float64 for column in frame.columns})


class Synapse:
    """Runs the files in sql/synapse. It needs the ODBC driver, so it works on a computer only."""

    session = None

    def __init__(self, profile, region):
        self.profile, self.region = profile, region

    def _connection_string(self):
        import boto3

        client = boto3.Session(profile_name=self.profile).client("ssm", region_name=self.region)
        response = client.get_parameters(Names=list(SYNAPSE_PARAMETERS.values()), WithDecryption=True)
        values = {item["Name"]: item["Value"] for item in response["Parameters"]}
        missing = [name for name in SYNAPSE_PARAMETERS.values() if not values.get(name, "").strip()]
        if missing:
            raise SystemExit(f"Missing Parameter Store settings: {', '.join(missing)}.")
        parts = ["DRIVER={ODBC Driver 18 for SQL Server}"]
        for key, name in SYNAPSE_PARAMETERS.items():
            parts.append(f"{key}={{{values[name].replace('}', '}}')}}}")
        return ";".join([*parts, "Encrypt=yes", "TrustServerCertificate=no"]) + ";"

    def query(self, name, parameters, symbols=None):
        import pyodbc

        sql = (SQL / "synapse" / name).read_text(encoding="utf-8")
        with closing(pyodbc.connect(self._connection_string(), timeout=15)) as connection:
            cursor = connection.cursor()
            cursor.execute(sql, parameters)
            names = [column[0] for column in cursor.description]
            rows = [tuple(v if n in TEXT or v is None else float(v) for n, v in zip(names, row)) for row in cursor]
        return pl.DataFrame(rows, schema={n: pl.String if n in TEXT else pl.Float64 for n in names}, orient="row")
