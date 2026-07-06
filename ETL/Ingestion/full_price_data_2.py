"""
Step 1: create the BigQuery table (run once).
Step 2: pull Kite data for your watchlist and load it in,
        incrementally, without duplicating rows you already have.

Run: python3 kite_to_bigquery.py
"""
import os
from dotenv import load_dotenv
from google.cloud import bigquery
from kiteconnect import KiteConnect
from datetime import datetime, timedelta
import pandas as pd
import time

PROJECT_ID = "nse-risk-screener"
DATASET = "nse_data"
TABLE = "prices_daily"
load_dotenv()
API_KEY = os.getenv("api_key")
API_SECRET = os.getenv("api_secret")
WATCHLIST = None  # None = pull the full NSE equity universe (see below)
RATE_LIMIT_SLEEP = 0.35  # seconds between calls; keeps us under Kite's 3 req/sec cap

bq = bigquery.Client(project=PROJECT_ID)
table_id = f"{PROJECT_ID}.{DATASET}.{TABLE}"

# ---- 1. create table if it doesn't exist yet ----
schema = [
    bigquery.SchemaField("ticker", "STRING"),
    bigquery.SchemaField("trading_day", "DATE"),
    bigquery.SchemaField("open", "FLOAT64"),
    bigquery.SchemaField("high", "FLOAT64"),
    bigquery.SchemaField("low", "FLOAT64"),
    bigquery.SchemaField("close", "FLOAT64"),
    bigquery.SchemaField("volume", "INT64"),
    bigquery.SchemaField("ingested_at", "TIMESTAMP"),
]
try:
    bq.get_table(table_id)
    print("Table already exists.")
except Exception:
    table = bigquery.Table(table_id, schema=schema)
    table.time_partitioning = bigquery.TimePartitioning(field="trading_day")
    table.clustering_fields = ["ticker"]
    bq.create_table(table)
    print("Created table:", table_id)

# ---- 2. connect to Kite ----
kite = KiteConnect(api_key=API_KEY)
with open("access_token.txt") as f:
    kite.set_access_token(f.read().strip())

instruments = kite.instruments("NSE")
lookup = {i["tradingsymbol"]: i["instrument_token"] for i in instruments}

if WATCHLIST is None:
    # full equity universe: exclude ETFs, bonds, rights, SGBs etc,
    # keep plain equity (EQ) listings only
    equity_symbols = [
        i["tradingsymbol"] for i in instruments
        if i.get("instrument_type") == "EQ" and i.get("segment") == "NSE"
    ]
    TICKERS = equity_symbols
    print(f"Full universe mode: {len(TICKERS)} NSE equities found")
else:
    TICKERS = WATCHLIST

# ---- 3. for each ticker, find what's already in BigQuery, only fetch the gap ----
rows_to_insert = []
skipped = 0
for idx, symbol in enumerate(TICKERS):
    if symbol not in lookup:
        skipped += 1
        continue

    query = f"""
        SELECT MAX(trading_day) AS last_day
        FROM `{table_id}`
        WHERE ticker = @ticker
    """
    job = bq.query(query, job_config=bigquery.QueryJobConfig(
        query_parameters=[bigquery.ScalarQueryParameter("ticker", "STRING", symbol)]
    ))
    last_day = list(job.result())[0]["last_day"]

    from_date = (last_day + timedelta(days=1)) if last_day else datetime.now() - timedelta(days=730)
    to_date = datetime.now()

    if isinstance(from_date, datetime) is False:
        from_date = datetime.combine(from_date, datetime.min.time())

    if from_date.date() >= to_date.date():
        continue

    try:
        candles = kite.historical_data(lookup[symbol], from_date, to_date, interval="day")
    except Exception as e:
        print(f"{symbol}: fetch failed - {e}")
        time.sleep(RATE_LIMIT_SLEEP)
        continue

    for c in candles:
        rows_to_insert.append({
            "ticker": symbol,
            "trading_day": c["date"].strftime("%Y-%m-%d"),
            "open": c["open"], "high": c["high"], "low": c["low"], "close": c["close"],
            "volume": c["volume"],
            "ingested_at": pd.Timestamp.utcnow(),
        })

    if (idx + 1) % 100 == 0:
        print(f"Progress: {idx + 1}/{len(TICKERS)} tickers processed, "
              f"{len(rows_to_insert)} rows queued, {skipped} skipped so far")

    # flush to BigQuery every 20,000 rows so a long run doesn't lose everything on a crash
    if len(rows_to_insert) >= 20000:
        flush_df = pd.DataFrame(rows_to_insert)
        job = bq.load_table_from_dataframe(
            flush_df, table_id,
            job_config=bigquery.LoadJobConfig(write_disposition="WRITE_APPEND")
        )
        job.result()
        print(f"Flushed {len(rows_to_insert)} rows to BigQuery")
        rows_to_insert = []

    time.sleep(RATE_LIMIT_SLEEP)

# ---- 4. load whatever's left into BigQuery ----
if rows_to_insert:
    flush_df = pd.DataFrame(rows_to_insert)
    job = bq.load_table_from_dataframe(
        flush_df, table_id,
        job_config=bigquery.LoadJobConfig(write_disposition="WRITE_APPEND")
    )
    job.result()
    print(f"Loaded final {len(rows_to_insert)} rows into {table_id}")
else:
    print("Nothing left to load.")

print(f"\nDone. {skipped} tickers skipped (not found in instrument list).")