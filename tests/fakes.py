"""Fake hosts in the shapes from the design, so the real fetch and parse code runs offline."""
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from collector.instruments import COT_CODES, PRICE_SYMBOLS

TODAY = date(2026, 12, 23)
NOW = datetime(2026, 12, 23, 13, 17, tzinfo=timezone.utc)
AREAS = ["USA", "EA20", "GBR", "JPN", "AUS", "NZL", "CAN", "CHE"]


def cot_rows(codes=COT_CODES, weeks=60):
    return [{"report_date_as_yyyy_mm_dd": f"{TODAY - timedelta(days=8 + 7 * w)}T00:00:00.000",
             "cftc_contract_market_code": c, "open_interest_all": "500000",
             "noncomm_positions_long_all": str(60000 + w * 10), "noncomm_positions_short_all": "40000",
             "nonrept_positions_long_all": "20000", "nonrept_positions_short_all": "21000"}
            for c in codes for w in range(weeks)]


def oecd_doc(wrapped=False):
    measures = [("CP", "GR", "_T", "GY"), ("UNEMP", "PT_LF", "_Z", "_Z"), ("IR3TIB", "PA", "_Z", "_Z"),
                ("IRLT", "PA", "_Z", "_Z"), ("IRSTCI", "PA", "_Z", "_Z"), ("TOVM", "GR", "G47", "GY")]
    periods = [f"2026-{m:02d}" for m in range(5, 11)] + ["2026-Q1", "2026-Q2", "2026-Q3"]
    values = {"REF_AREA": AREAS, "FREQ": ["M", "Q"], "MEASURE": [m[0] for m in measures] + ["B1GQ_Q"],
              "UNIT_MEASURE": ["GR", "PT_LF", "PA"], "ACTIVITY": ["_T", "_Z", "G47"], "ADJUSTMENT": ["Y", "N"],
              "TRANSFORMATION": ["GY", "_Z"], "TIME_PERIOD": periods}
    order = list(values)
    obs = {}
    for a, area in enumerate(AREAS):
        for measure, unit, activity, transform in measures + [("B1GQ_Q", "GR", "_Z", "GY")]:
            freq = "Q" if measure == "B1GQ_Q" else "M"
            for i, period in enumerate(p for p in periods if ("Q" in p) == (freq == "Q")):
                row = {"REF_AREA": area, "FREQ": freq, "MEASURE": measure, "UNIT_MEASURE": unit,
                       "ACTIVITY": activity, "ADJUSTMENT": "Y", "TRANSFORMATION": transform, "TIME_PERIOD": period}
                obs[":".join(str(values[n].index(row[n])) for n in order)] = [round(1 + a * 0.3 + i * 0.05, 3), 0]
    structure = {"dimensions": {"observation": [{"id": n, "values": [{"id": v} for v in values[n]]} for n in order]}}
    if wrapped:  # SDMX-JSON 2.0 layout
        return {"data": {"dataSets": [{"observations": obs}], "structures": [structure]}}
    return {"dataSets": [{"observations": obs}], "structure": structure}


def fred_csv(sid):
    if sid.startswith("DG") or sid.startswith("DF") or sid.startswith("T1"):
        days = pd.bdate_range(end=TODAY - timedelta(days=1), periods=60)
    else:
        days = pd.date_range("2024-01-01", "2026-11-01", freq="MS")
    lines = [f"observation_date,{sid}"] + [f"{d.date()},{100 + i * 0.1:.2f}" for i, d in enumerate(days)]
    return "\n".join(lines + [f"{TODAY},."]) + "\n"


CALENDAR = [{"title": "CPI m/m", "country": "USD", "date": "2026-12-22T08:30:00-05:00", "impact": "High",
             "forecast": "0.3%", "previous": "0.2%"},
            {"title": "Small thing", "country": "EUR", "date": "2026-12-23T04:00:00-05:00", "impact": "Low",
             "forecast": "", "previous": ""}]
FNG = {"name": "Fear and Greed Index", "data": [
    {"value": "22", "value_classification": "Extreme Fear", "timestamp": str(int(NOW.timestamp()))},
    {"value": "40", "timestamp": str(int(NOW.timestamp()) - 86400)}]}
OUTLOOK = {"error": False, "message": "", "symbols": [
    {"name": "EURUSD", "shortPercentage": 22, "longPercentage": 78},
    {"name": "XAUUSD", "shortPercentage": "65", "longPercentage": "35"}]}
GPR_XLS = (Path(__file__).parent / "fixtures" / "gpr.xls").read_bytes()


class Response:
    def __init__(self, body, status=200):
        self.status_code = status
        self.content = body if isinstance(body, bytes) else \
            (body if isinstance(body, str) else json.dumps(body)).encode()
        self.text = self.content.decode("utf-8", "replace")

    def json(self):
        return json.loads(self.text)


def web(url, params=None, headers=None, timeout=None):
    if "cftc" in url:
        return Response(cot_rows())
    if "oecd" in url:
        return Response(oecd_doc())
    if "stlouisfed" in url:
        return Response(fred_csv(params["id"]))
    if "faireconomy" in url:
        return Response(CALENDAR)
    if "iacoviello" in url:
        return Response(GPR_XLS)
    if "alternative.me" in url:
        return Response(FNG)
    if "login.json" in url:
        return Response({"error": False, "session": "abc%2F123"})
    if "outlook" in url:
        return Response(OUTLOOK)
    return Response({"error": False})


def download(symbols, **_):
    """Same column layout as yfinance: (Price, Ticker), tz-aware, with holes and a partial bar today."""
    days = pd.date_range(end=TODAY, periods=4000, freq="D", tz="UTC")
    frame = {}
    for n, s in enumerate(symbols):
        close = 100 * np.exp(np.arange(len(days)) * 0.0001 * ((n % 5) - 2))
        close[-30] = np.nan
        frame[("Close", s)] = close
        frame[("Volume", s)] = close
    return pd.DataFrame(frame, index=days)


class Ticker:
    def __init__(self, symbol):
        self.options = tuple(str(TODAY + timedelta(days=d)) for d in (2, 9, 23, 37, 51, 90))

    def option_chain(self, expiry):
        calls = pd.DataFrame({"strike": [90.0, 100.0, 110.0], "openInterest": [100, 900, 300], "volume": [5, np.nan, 5]})
        puts = pd.DataFrame({"strike": [90.0, 100.0, 110.0], "openInterest": [700, 200, np.nan], "volume": [9, 1, 0]})
        return type("Chain", (), {"calls": calls, "puts": puts, "underlying": {"regularMarketPrice": 101.5}})()


def install(monkeypatch, router=web, prices=download):
    import yfinance

    from collector import sources
    monkeypatch.setattr(sources.requests, "get", router)
    monkeypatch.setattr(sources.time, "sleep", lambda s: None)
    monkeypatch.setattr(yfinance, "download", prices)
    monkeypatch.setattr(yfinance, "Ticker", Ticker)


ALL_SYMBOLS = sorted(set(PRICE_SYMBOLS.values()) | {"^VIX"})
