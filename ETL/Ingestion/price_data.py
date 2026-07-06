from google.cloud import bigquery
from kiteconnect import KiteConnect
from datetime import datetime, timedelta
from dotenv import load_dotenv
import os

PROJECT_ID = "nse-risk-screener"
DATASET = "nse_data"
TABLE = "prices_daily"

load_dotenv()
API_KEY = os.getenv("api_key")
API_SECRET = os.getenv("api_secret")

WATCHLIST = [
    "SYRMA", "GENUSPOWER", "ICICIBANK", "DIXON", "PREMIERENE",
    "KPITTECH", "PERSISTENT", "WAAREEENER", "BEL",
]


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
 
kite = KiteConnect(api_key=API_KEY)
with open("access_token.txt") as f:
    kite.set_access_token(f.read().strip())


instruments = kite.instruments("NSE")
lookup = {i["tradingsymbol"]: i["instrument_token"] for i in instruments}

rows_to_insert = []
for symbol in WATCHLIST:
    if symbol not in lookup:
        print(f"Skipping {symbol}: not found in NSE instrument list")
        continue
    else:
        print(f"Found {symbol}: {lookup[symbol]}")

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
    print(f"Fetching data for {symbol} from {from_date.date()} to {datetime.now().date()}")
    to_date = datetime.now()

    if isinstance(from_date, datetime) is False:
        from_date = datetime.combine(from_date, datetime.min.time())
        print(f"Converted from_date to datetime: {from_date}")
 
    if from_date.date() >= to_date.date():
        print(f"{symbol}: already up to date")
        continue

    candles = kite.historical_data(lookup[symbol], from_date, to_date, interval="day")

    for c in candles:
        rows_to_insert.append({
            "ticker": symbol,
            "trading_day": c["date"].strftime("%Y-%m-%d"),
            "open": c["open"], "high": c["high"], "low": c["low"], "close": c["close"],
            "volume": c["volume"],
            "ingested_at": datetime.utcnow().isoformat(),
        })
    print(f"{symbol}: queued {len(candles)} new candles")
 
# ---- 4. load into BigQuery in one batch ----
if rows_to_insert:
    errors = bq.insert_rows_json(table_id, rows_to_insert)
    if errors:
        print("Errors during insert:", errors)
    else:
        print(f"Loaded {len(rows_to_insert)} rows into {table_id}")
else:
    print("Nothing new to load.")