"""Read today's regular diesel from the feed used by Bangchak's price widget."""
import json
import math
from datetime import datetime, timezone, timedelta

import httpx

FEED = "https://oil-price.bangchak.co.th/apioilprice2/en"
WIDGET = "https://oil-price.bangchak.co.th/BcpOilPrice1/en"
BASE = 29.94  # frmCalTransport.txtGas default
ICT = timezone(timedelta(hours=7))


def parse_today(payload, now):
    row, = payload
    if datetime.strptime(row["OilDateNow"], "%d/%m/%Y").date() != now.date():
        raise ValueError("Feed date differs from the current Bangkok date.")
    diesel, = [p for p in json.loads(row["OilList"]) if p["OilName"] == "Hi Diesel S"]
    price = float(diesel["PriceToday"])
    if not math.isfinite(price) or not 0 < price < 200:
        raise ValueError("Unexpected diesel price.")
    return price


def check_today():
    response = httpx.get(FEED, timeout=6, headers={"Cache-Control":"no-cache"})
    response.raise_for_status()
    now = datetime.now(ICT)
    return parse_today(response.json(), now), now


def multiplier(price, workbook=False):
    return 1.01/.89*(1.01+(price-34.0)*.03) if workbook else price/BASE


