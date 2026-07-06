"""
Parses a screener.in Excel export (the 'Data Sheet' tab, which is the
one real sheet -- everything else in the workbook is formulas pointing
back at it) and loads two tables into BigQuery:

  nse_data.quarterly_pnl        -- sales, expenses, net profit per quarter
  nse_data.annual_fundamentals  -- receivables, borrowings, reserves per FY

These are separate tables on purpose: screener.in's free export gives
quarterly P&L but only annual balance sheet detail, so debtor days and
borrow-to-equity are a fiscal-year metric here, not a quarterly one.
Mixing them into one table would imply a granularity the data doesn't
have.

Usage:
    python3 load_screener_export.py SYRMA /path/to/Syrma_SGS_Tech.xlsx
    python3 load_screener_export.py GENUSPOWER /path/to/Genus_Power.xlsx
    ...one call per downloaded export.
"""
import sys
from datetime import datetime
import openpyxl
import pandas as pd
from google.cloud import bigquery

PROJECT_ID = "nse-risk-screener"
DATASET = "nse_data"


def find_row(ws, label, col=1, min_row=1, max_row=100):
    for r in range(min_row, max_row + 1):
        if ws.cell(row=r, column=col).value == label:
            return r
    raise ValueError(f"Could not find row labeled '{label}' between rows {min_row}-{max_row}")


def parse_export(path: str, ticker: str):
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb["Data Sheet"]

    # ---- quarterly P&L block ----
    q_header_row = find_row(ws, "Quarters")
    q_date_row = find_row(ws, "Report Date", min_row=q_header_row, max_row=q_header_row + 5)
    q_sales_row = find_row(ws, "Sales", min_row=q_header_row, max_row=q_header_row + 15)
    q_expenses_row = find_row(ws, "Expenses", min_row=q_header_row, max_row=q_header_row + 15)
    q_np_row = find_row(ws, "Net profit", min_row=q_header_row, max_row=q_header_row + 15)
    q_op_row = find_row(ws, "Operating Profit", min_row=q_header_row, max_row=q_header_row + 15)

    max_col = ws.max_column
    quarters = []
    for c in range(2, max_col + 1):
        date_val = ws.cell(row=q_date_row, column=c).value
        if date_val is None:
            continue
        quarters.append({
            "ticker": ticker,
            "quarter_end": date_val.date() if hasattr(date_val, "date") else date_val,
            "sales_cr": ws.cell(row=q_sales_row, column=c).value,
            "expenses_cr": ws.cell(row=q_expenses_row, column=c).value,
            "operating_profit_cr": ws.cell(row=q_op_row, column=c).value,
            "net_profit_cr": ws.cell(row=q_np_row, column=c).value,
        })

    # ---- annual P&L (for full-year sales -- needed for accurate debtor days,
    #      since summing quarters undercounts years not fully covered by the
    #      10-quarter window) ----
    pnl_header_row = find_row(ws, "PROFIT & LOSS")
    pnl_date_row = find_row(ws, "Report Date", min_row=pnl_header_row, max_row=pnl_header_row + 5)
    pnl_sales_row = find_row(ws, "Sales", min_row=pnl_header_row, max_row=pnl_header_row + 15)
    annual_sales_by_date = {}
    for c in range(2, max_col + 1):
        date_val = ws.cell(row=pnl_date_row, column=c).value
        sales_val = ws.cell(row=pnl_sales_row, column=c).value
        if date_val is not None and sales_val is not None:
            key = date_val.date() if hasattr(date_val, "date") else date_val
            annual_sales_by_date[key] = sales_val

    # ---- annual balance sheet block ----
    bs_header_row = find_row(ws, "BALANCE SHEET")
    bs_date_row = find_row(ws, "Report Date", min_row=bs_header_row, max_row=bs_header_row + 5)
    bs_borrow_row = find_row(ws, "Borrowings", min_row=bs_header_row, max_row=bs_header_row + 20)
    bs_reserves_row = find_row(ws, "Reserves", min_row=bs_header_row, max_row=bs_header_row + 20)
    bs_recv_row = find_row(ws, "Receivables", min_row=bs_header_row, max_row=bs_header_row + 20)

    annual = []
    for c in range(2, max_col + 1):
        date_val = ws.cell(row=bs_date_row, column=c).value
        if date_val is None:
            continue
        key = date_val.date() if hasattr(date_val, "date") else date_val
        recv = ws.cell(row=bs_recv_row, column=c).value
        annual_sales = annual_sales_by_date.get(key)
        debtor_days = (recv / annual_sales * 365) if (recv is not None and annual_sales) else None
        annual.append({
            "ticker": ticker,
            "fiscal_year_end": key,
            "annual_sales_cr": annual_sales,
            "reserves_cr": ws.cell(row=bs_reserves_row, column=c).value,
            "borrowings_cr": ws.cell(row=bs_borrow_row, column=c).value,
            "receivables_cr": recv,
            "debtor_days": debtor_days,
        })

    return pd.DataFrame(quarters), pd.DataFrame(annual)


def ensure_tables(bq: bigquery.Client):
    q_id = f"{PROJECT_ID}.{DATASET}.quarterly_pnl"
    a_id = f"{PROJECT_ID}.{DATASET}.annual_fundamentals"

    try:
        bq.get_table(q_id)
    except Exception:
        schema = [
            bigquery.SchemaField("ticker", "STRING"),
            bigquery.SchemaField("quarter_end", "DATE"),
            bigquery.SchemaField("sales_cr", "FLOAT64"),
            bigquery.SchemaField("expenses_cr", "FLOAT64"),
            bigquery.SchemaField("operating_profit_cr", "FLOAT64"),
            bigquery.SchemaField("net_profit_cr", "FLOAT64"),
            bigquery.SchemaField("loaded_at", "TIMESTAMP"),
        ]
        t = bigquery.Table(q_id, schema=schema)
        t.clustering_fields = ["ticker"]
        bq.create_table(t)
        print("Created", q_id)

    try:
        bq.get_table(a_id)
    except Exception:
        schema = [
            bigquery.SchemaField("ticker", "STRING"),
            bigquery.SchemaField("fiscal_year_end", "DATE"),
            bigquery.SchemaField("annual_sales_cr", "FLOAT64"),
            bigquery.SchemaField("reserves_cr", "FLOAT64"),
            bigquery.SchemaField("borrowings_cr", "FLOAT64"),
            bigquery.SchemaField("receivables_cr", "FLOAT64"),
            bigquery.SchemaField("debtor_days", "FLOAT64"),
            bigquery.SchemaField("loaded_at", "TIMESTAMP"),
        ]
        t = bigquery.Table(a_id, schema=schema)
        t.clustering_fields = ["ticker"]
        bq.create_table(t)
        print("Created", a_id)

    return q_id, a_id


def upsert(bq: bigquery.Client, table_id: str, df: pd.DataFrame, key_cols: list[str]):
    if df.empty:
        return
    df = df.copy()
    df["loaded_at"] = datetime.utcnow()
    conditions = " OR ".join(
        "(" + " AND ".join(f"{k}='{row[k]}'" for k in key_cols) + ")"
        for _, row in df.iterrows()
    )
    bq.query(f"DELETE FROM `{table_id}` WHERE {conditions}").result()
    job = bq.load_table_from_dataframe(
        df, table_id, job_config=bigquery.LoadJobConfig(write_disposition="WRITE_APPEND")
    )
    job.result()
    print(f"Loaded {len(df)} rows into {table_id}")


if __name__ == "__main__":
    ticker = sys.argv[1]
    filepath = sys.argv[2]

    q_df, a_df = parse_export(filepath, ticker)
    print(f"\nQuarterly P&L for {ticker}:\n", q_df.to_string(index=False))
    print(f"\nAnnual balance sheet for {ticker}:\n", a_df.to_string(index=False))

    bq = bigquery.Client(project=PROJECT_ID)
    q_id, a_id = ensure_tables(bq)
    upsert(bq, q_id, q_df, key_cols=["ticker", "quarter_end"])
    upsert(bq, a_id, a_df, key_cols=["ticker", "fiscal_year_end"])