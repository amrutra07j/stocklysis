"""
Benchmarks the price-technicals feature engineering step against the
REAL full NSE universe now sitting in BigQuery -- not the synthetic
1,800-stock dataset from the earlier demo.

This is the number to put in the pitch: same code as risk_scoring.py's
heavy step, run on real market data pulled from BigQuery.

To get the GPU comparison later, this exact script works unmodified
in Colab/a GPU VM -- add %load_ext cudf.pandas (or the import+install
equivalent) before the pandas import and re-run.
"""
import time
import numpy as np
import pandas as pd
from google.cloud import bigquery

PROJECT_ID = "nse-risk-screener"
DATASET = "nse_data"

bq = bigquery.Client(project=PROJECT_ID)

t0 = time.time()
prices = bq.query(f"""
    SELECT ticker, trading_day, close, volume
    FROM `{PROJECT_ID}.{DATASET}.prices_daily`
    ORDER BY ticker, trading_day
""").to_dataframe()
t_pull = time.time()

n_tickers = prices["ticker"].nunique()
n_rows = len(prices)
print(f"Pulled {n_rows:,} rows across {n_tickers:,} real NSE tickers from BigQuery "
      f"in {t_pull - t0:.2f}s")

# ---- the exact heavy step from risk_scoring.py ----
t_start = time.time()

prices = prices.sort_values(["ticker", "trading_day"])
pg = prices.groupby("ticker", sort=False)["close"]

prices["ma_50"] = pg.transform(lambda s: s.rolling(50, min_periods=10).mean())
prices["ma_200"] = pg.transform(lambda s: s.rolling(200, min_periods=30).mean())
daily_ret = pg.transform(lambda s: s.pct_change())
prices["daily_ret"] = daily_ret
prices["vol_60d"] = prices.groupby("ticker", sort=False)["daily_ret"].transform(
    lambda s: s.rolling(60, min_periods=15).std() * np.sqrt(252)
)
roll_max = prices.groupby("ticker", sort=False)["close"].transform(
    lambda s: s.rolling(252, min_periods=1).max()
)
prices["drawdown"] = prices["close"] / roll_max - 1

t_end = time.time()

print(f"\n{'='*50}")
print(f"REAL DATA BENCHMARK RESULT")
print(f"{'='*50}")
print(f"Universe:        {n_tickers:,} real NSE tickers")
print(f"Rows processed:  {n_rows:,}")
print(f"BigQuery pull:   {t_pull - t0:.2f}s")
print(f"Feature engineering (groupby+rolling): {t_end - t_start:.2f}s")
print(f"Total:           {t_end - t0:.2f}s")