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


MONTHS = [f"2026-{m:02d}" for m in range(5, 11)]
QUARTERS = ["2026-Q1", "2026-Q2", "2026-Q3"]


def sdmx(names, rows, wrapped=False):
    """SDMX-JSON with AllDimensions from [({dimension: code}, value)]."""
    values = {n: list(dict.fromkeys(r[n] for r, _ in rows)) for n in names}
    obs = {":".join(str(values[n].index(r[n])) for n in names): [v, 0] for r, v in rows}
    structure = {"dimensions": {"observation": [{"id": n, "values": [{"id": v} for v in values[n]]} for n in names]}}
    if wrapped:  # SDMX-JSON 2.0 layout
        return {"data": {"dataSets": [{"observations": obs}], "structures": [structure]}}
    return {"dataSets": [{"observations": obs}], "structure": structure}


def oecd_doc(wrapped=False, keep=lambda row: True):
    """KEI as it really is: CP has activity and adjustment _Z, there is none for JPN, CHE or the euro area
    (New Zealand's is quarterly only), and no euro area unemployment."""
    measures = [("CP", "GR", "_Z", "_Z", "GY"), ("UNEMP", "PT_LF", "_Z", "Y", "_Z"), ("IR3TIB", "PA", "_Z", "_Z", "_Z"),
                ("IRLT", "PA", "_Z", "_Z", "_Z"), ("IRSTCI", "PA", "_Z", "_Z", "_Z"), ("TOVM", "GR", "G47", "Y", "GY"),
                ("B1GQ_Q", "GR", "_Z", "Y", "GY")]
    rows = []
    for a, area in enumerate(AREAS):
        for measure, unit, activity, adjust, transform in measures:
            if (measure == "CP" and area in ("JPN", "CHE", "EA20")) or (measure == "UNEMP" and area == "EA20"):
                continue
            quarterly = measure == "B1GQ_Q" or (measure == "CP" and area == "NZL")
            for i, period in enumerate(QUARTERS if quarterly else MONTHS):
                row = {"REF_AREA": area, "FREQ": "Q" if quarterly else "M", "MEASURE": measure,
                       "UNIT_MEASURE": unit, "ACTIVITY": activity, "ADJUSTMENT": adjust,
                       "TRANSFORMATION": transform, "TIME_PERIOD": period}
                rows.append((row, round(1 + a * 0.3 + i * 0.05, 3)))
    names = ["REF_AREA", "FREQ", "MEASURE", "UNIT_MEASURE", "ACTIVITY", "ADJUSTMENT", "TRANSFORMATION",
             "TIME_PERIOD"]
    return sdmx(names, [r for r in rows if keep(r[0])], wrapped)


def oecd_cpi_doc():
    """The COICOP 2018 price dataflow: national CPI, % on a year earlier."""
    names = ["REF_AREA", "FREQ", "METHODOLOGY", "MEASURE", "UNIT_MEASURE", "EXPENDITURE", "ADJUSTMENT",
             "TRANSFORMATION", "TIME_PERIOD"]
    rows = [(dict(zip(names, (area, "M", "N", "CPI", "PA", "_T", "N", "GY", period))), v)
            for area, series in (("JPN", (2.9, 2.7, 2.5)), ("CHE", (1.1, 1.2, 1.397518)))
            for period, v in zip(("2026-09", "2026-10", "2026-11"), series)]
    return sdmx(names, rows)


def jsonstat(dims, values):
    """JSON-stat 2.0 as Eurostat sends it. dims: {id: codes}, time last. values: {code tuple of the
    other dimensions: values along time}; None = the period is listed but absent from "value"."""
    ids, size = list(dims), [len(c) for c in dims.values()]
    value = {}
    for codes, series in values.items():
        row = 0
        for i, code in zip(ids, codes):  # row-major, last dimension fastest
            row = row * len(dims[i]) + dims[i].index(code)
        value.update({str(row * size[-1] + t): v for t, v in enumerate(series) if v is not None})
    return {"version": "2.0", "class": "dataset", "id": ids, "size": size, "value": value,
            "dimension": {i: {"category": {"index": {c: n for n, c in enumerate(dims[i])}}} for i in ids}}


def eurostat_cpi(series=(3.8, 4.0, 3.7), indic=("TOTAL",)):
    dims = {"freq": ["M"], "unit": ["RT12"], "indic": list(indic), "geo": ["EA"],
            "time": ["2026-09", "2026-10", "2026-11"]}
    return jsonstat(dims, {("M", "RT12", c, "EA"): series if c == "TOTAL" else (9.0, 9.0, 9.0) for c in indic})


def eurostat_unemp(geo="EA21", series=(6.4, 6.5, 6.5, 6.5, 6.6, None)):
    dims = {"freq": ["M"], "s_adj": ["SA"], "age": ["TOTAL"], "unit": ["PC_ACT"], "sex": ["T"], "geo": [geo],
            "time": [f"2026-{6 + n:02d}" for n in range(len(series))]}
    return jsonstat(dims, {("M", "SA", "TOTAL", "PC_ACT", "T", geo): series})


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
    if "DF_PRICES" in url:
        return Response(oecd_cpi_doc())
    if "oecd" in url:
        return Response(oecd_doc())
    if "ei_cphi_m" in url:
        return Response(eurostat_cpi())
    if "une_rt_m" in url:  # EA20 stopped when the euro area got its 21st member
        return Response(eurostat_unemp() if params["geo"] == "EA21" else eurostat_unemp("EA20", (6.2, 6.3)))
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
        self.history_metadata = {"regularMarketTime": pd.Timestamp("2026-12-23 12:00", tz="UTC"), "gmtoffset": 0,
                                 "regularMarketPrice": 101.0, "chartPreviousClose": 100.0}
        self.options = tuple(str(TODAY + timedelta(days=d)) for d in (2, 9, 23, 37, 51, 90))

    def history(self, period, timeout):
        assert period == "1d"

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
