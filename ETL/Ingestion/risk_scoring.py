"""
Reads both BigQuery tables, computes technicals + fundamental ratios,
produces a composite risk score per ticker, writes it to
nse_data.risk_scores, and times the run.

To run this on GPU instead of CPU, the only change needed is adding
these two lines at the very top of the file, before any other import:

    import cudf.pandas
    cudf.pandas.install()

Everything below -- the groupby, the rolling windows, the merges --
stays identical. That's the whole acceleration story: same code,
same logic, GPU underneath instead of CPU.
"""
import time
import numpy as np
import pandas as pd
from google.cloud import bigquery

PROJECT_ID = "nse-risk-screener"
DATASET = "nse_data"

bq = bigquery.Client(project=PROJECT_ID)

T0 = time.time()

# ---------------- 1. PULL FROM BIGQUERY ----------------
prices = bq.query(f"""
    SELECT ticker, trading_day, close, volume
    FROM `{PROJECT_ID}.{DATASET}.prices_daily`
    ORDER BY ticker, trading_day
""").to_dataframe()

fund_q = bq.query(f"""
    SELECT * FROM `{PROJECT_ID}.{DATASET}.quarterly_pnl`
    ORDER BY ticker, quarter_end
""").to_dataframe()

fund_a = bq.query(f"""
    SELECT * FROM `{PROJECT_ID}.{DATASET}.annual_fundamentals`
    QUALIFY ROW_NUMBER() OVER (PARTITION BY ticker ORDER BY fiscal_year_end DESC) <= 1
""").to_dataframe()

t_pull = time.time()

# ---------------- 2. PRICE TECHNICALS (the heavy, GPU-target step) ----------------
prices = prices.sort_values(["ticker", "trading_day"])
pg = prices.groupby("ticker", sort=False)["close"]

prices["ma_50"] = pg.transform(lambda s: s.rolling(50, min_periods=10).mean())
prices["ma_200"] = pg.transform(lambda s: s.rolling(200, min_periods=30).mean())
daily_ret = pg.transform(lambda s: s.pct_change())
prices["vol_60d"] = prices.groupby("ticker", sort=False)["ticker"].transform(
    lambda s: daily_ret.loc[s.index].rolling(60, min_periods=15).std() * np.sqrt(252)
)
roll_max = prices.groupby("ticker", sort=False)["close"].transform(
    lambda s: s.rolling(252, min_periods=1).max()
)
prices["drawdown"] = prices["close"] / roll_max - 1

latest_px = prices.sort_values("trading_day").groupby("ticker", sort=False).tail(1).copy()
latest_px["trend_signal"] = np.where(latest_px["ma_50"] > latest_px["ma_200"], "uptrend", "downtrend")

t_heavy = time.time()

# ---------------- 3. FUNDAMENTAL RATIOS ----------------
# Quarterly YoY growth: compare each quarter to the same quarter 4 back.
fund_q = fund_q.sort_values(["ticker", "quarter_end"])
fq = fund_q.groupby("ticker", sort=False)
fund_q["revenue_yoy"] = fq["sales_cr"].pct_change(4)
fund_q["profit_yoy"] = fq["net_profit_cr"].pct_change(4)
latest_q = fund_q.sort_values("quarter_end").groupby("ticker", sort=False).tail(1).copy()

# Trailing-twelve-month net profit, for a borrow/PAT ratio that isn't
# distorted by one unusually strong or weak single quarter.
ttm_profit = (fund_q.sort_values("quarter_end")
              .groupby("ticker", sort=False)["net_profit_cr"]
              .apply(lambda s: s.tail(4).sum())
              .rename("ttm_net_profit_cr").reset_index())

# Annual fundamentals already include debtor_days computed correctly
# against full-year sales (see load_screener_export.py) -- use as-is.
latest_fund = fund_a.merge(ttm_profit, on="ticker", how="left")
latest_fund = latest_fund.merge(
    latest_q[["ticker", "revenue_yoy", "profit_yoy"]], on="ticker", how="left"
)
latest_fund["borrow_to_pat"] = latest_fund["borrowings_cr"] / latest_fund["ttm_net_profit_cr"].clip(lower=1)

# ---------------- 4. MERGE + COMPOSITE SCORE ----------------
book = latest_fund.merge(
    latest_px[["ticker", "vol_60d", "drawdown", "trend_signal"]], on="ticker", how="left"
)

def z(s):
    s = s.fillna(s.median())
    std = s.std(ddof=0)
    return (s - s.mean()) / (std + 1e-9)

raw = (
    z(book["debtor_days"])
    + z(book["borrow_to_pat"])
    - z(book["revenue_yoy"].fillna(0))
    - z(book["profit_yoy"].fillna(0))
    + z(book["vol_60d"].fillna(book["vol_60d"].median()))
    - z(book["drawdown"].fillna(0))
)
book["risk_score"] = (100 * (raw - raw.min()) / (raw.max() - raw.min() + 1e-9)).round(1)
book["red_flag"] = (
    (book["debtor_days"] > 100) &
    (book["borrow_to_pat"] > 0.6) &
    (book["profit_yoy"].fillna(0) < 0)
)
book["scored_at"] = pd.Timestamp.utcnow()

t_score = time.time()

# ---------------- 5. WRITE BACK TO BIGQUERY ----------------
out_cols = ["ticker", "fiscal_year_end", "risk_score", "red_flag", "debtor_days",
            "borrow_to_pat", "revenue_yoy", "profit_yoy", "vol_60d", "drawdown",
            "trend_signal", "scored_at"]
job = bq.load_table_from_dataframe(
    book[out_cols], f"{PROJECT_ID}.{DATASET}.risk_scores",
    job_config=bigquery.LoadJobConfig(write_disposition="WRITE_TRUNCATE")
)
job.result()

t_end = time.time()

print(f"Pull from BigQuery:     {t_pull - T0:.2f}s")
print(f"Price technicals (heavy): {t_heavy - t_pull:.2f}s")
print(f"Fundamental ratios+merge: {t_score - t_heavy:.2f}s")
print(f"Write back to BigQuery:  {t_end - t_score:.2f}s")
print(f"Total:                   {t_end - T0:.2f}s")
print(f"\nScored {len(book)} tickers, {int(book['red_flag'].sum())} red-flagged.")
print(book.sort_values('risk_score', ascending=False)[
    ["ticker", "risk_score", "red_flag", "trend_signal"]
].to_string(index=False))