from kiteconnect import KiteConnect
from dotenv import load_dotenv
import os
from datetime import datetime, timedelta

import json

load_dotenv()
api_key =os.getenv("api_key")
api_secret = os.getenv("api_secret")
kite = KiteConnect(api_key=api_key)

with open("access_token.txt", "r") as f:
    access_token = f.read().strip()

kite.set_access_token(access_token)

instruments = kite.instruments("NSE")

lookup = {i["tradingsymbol"]: i["instrument_token"] for i in instruments}

symbol = "INFY"
token = lookup[symbol]

to_date = datetime.now()
from_date = to_date - timedelta(days=730)
candles = kite.historical_data(token, from_date, to_date, interval="day")
print(candles)
print(f"Got {len(candles)} daily candles for {symbol}")
print(candles[-1])
quote = kite.quote(f"NSE:{symbol}")
print(quote[f"NSE:{symbol}"]["last_price"])
print(token)