"""python -m collector.sample : sample/data.json from synthetic inputs, scored by the real code.

Some items are failed, stale, partial, thin or missing on purpose so the page's empty states can be tested:
palladium has no price, natural gas has an old CFTC report, crypto fear & greed failed, the geopolitical
index is stale, IBIT has no options, FXA and ETHA are too thin, most funds have under 20 days of put/call.
"""
import random
from datetime import date, timedelta

import pandas as pd

from . import run, sources, track
from .instruments import BY_ID, COT_CODES, ETFS, INSTRUMENTS
from .scoring import DEFAULTS

TODAY = date(2026, 12, 23)
# USD value of one unit of each currency
USD_VALUE = {"USD": 1.0, "EUR": 1.067, "GBP": 1.262, "JPY": 1 / 153.4, "AUD": 0.652, "NZD": 0.588, "CAD": 1 / 1.392,
             "CHF": 1 / 0.884}
LEVELS = {"SPX": 6010, "NAS100": 21300, "US30": 43800, "RUSSELL": 2340, "GER40": 19900, "UK100": 8210, "JP225": 39200,
          "EU50": 4930, "XAUUSD": 2645, "XAGUSD": 30.4, "COPPER": 4.12,
          "PLATINUM": 955, "USOIL": 70.1, "UKOIL": 73.6, "NATGAS": 3.35, "BTCUSD": 97500, "ETHUSD": 3450,
          "US10Y": 109.8, "DXY": 106.6, "VIX": 15.8}


def walk(rng, days, end, vol, drift=0.0):
    """Seeded random walk that finishes exactly at `end`."""
    path, v = [], 1.0
    for _ in range(days):
        v *= 1 + rng.gauss(drift, vol)
        path.append(v)
    return [end * x / path[-1] for x in path]


def make_prices(rng):
    weekdays = pd.bdate_range(end=pd.Timestamp(TODAY), periods=2870)
    daily = pd.date_range(end=pd.Timestamp(TODAY), periods=4018)
    value = {c: pd.Series(walk(rng, len(weekdays), v, 0.0035) if c != "USD" else 1.0, index=weekdays)
             for c, v in USD_VALUE.items()}
    out = {}
    for inst in INSTRUMENTS:
        if inst["class"] == "fx":
            out[inst["id"]] = value[inst["base"]] / value[inst["quote"]]
    for iid, level in LEVELS.items():
        crypto = BY_ID.get(iid, {}).get("class") == "crypto"
        index = daily if crypto else weekdays
        vol = 0.03 if crypto else 0.045 if iid == "VIX" else 0.004 if iid in ("US10Y", "DXY") else 0.011
        drift = 0.0 if iid in ("VIX", "US10Y", "DXY") else rng.uniform(-0.0001, 0.0007)
        out[iid] = pd.Series(walk(rng, len(index), level, vol, drift), index=index)
    return out


def make_cot(rng):
    out = {}
    tuesday = TODAY - timedelta(days=8)
    for code in COT_CODES:
        weeks = [tuesday - timedelta(weeks=w) for w in range(165, -1, -1)]
        net, small, rows = rng.uniform(-0.3, 0.4), rng.uniform(-0.2, 0.3), []
        for day in weeks:
            net = max(-0.8, min(0.8, net * 0.97 + rng.gauss(0, 0.05)))
            small = max(-0.6, min(0.6, small * 0.95 + rng.gauss(0, 0.04)))
            size, little = rng.randint(120000, 320000), rng.randint(30000, 80000)
            rows.append([day.isoformat(), round(size * (1 + net) / 2), round(size * (1 - net) / 2),
                         round(little * (1 + small) / 2), round(little * (1 - small) / 2)])
        out[code] = rows
    out["023651"] = out["023651"][:-5]  # natural gas: too old to score
    return out


def make_oecd(rng):
    base = {  # gdp, retail, unemployment, cpi, 3-month, overnight, 10-year
        "USD": (2.6, 2.4, 4.2, 2.8, 4.4, 4.6, 4.3), "EUR": (0.9, 1.6, 6.3, 2.2, 2.9, 3.1, 2.9),
        "GBP": (1.3, 0.8, 4.3, 2.6, 4.8, 4.7, 4.4), "JPY": (0.6, 1.4, 2.5, 2.7, 0.4, 0.25, 1.05),
        "AUD": (0.9, 1.9, 4.0, 2.9, 4.4, 4.35, 4.35), "NZD": (-0.4, 0.3, 4.8, 2.2, 4.5, 4.25, 4.5),
        "CAD": (1.5, 2.1, 6.7, 1.9, 3.3, 3.25, 3.15), "CHF": (1.8, 1.2, 2.6, 0.7, 0.6, 0.5, 0.35)}
    months = [str(p) for p in pd.period_range("2025-01", "2026-10", freq="M")]
    quarters = [f"{p.year}-Q{p.quarter}" for p in pd.period_range("2025Q1", "2026Q3", freq="Q")]
    out = {}
    for area, values in base.items():
        measures = {}
        for name, level, step in zip(("B1GQ_Q", "TOVM", "UNEMP", "CP", "IR3TIB", "IRSTCI", "IRLT"), values,
                                     (0.25, 0.6, 0.08, 0.15, 0.08, 0.05, 0.1)):
            freq = "Q" if name == "B1GQ_Q" or (name in ("CP", "UNEMP") and area == "NZD") else "M"
            periods = quarters if freq == "Q" else months
            path = [level]
            for _ in periods[1:]:
                path.append(path[-1] + rng.gauss(0, step))
            path = [round(x - path[-1] + level, 2) for x in path]
            measures[name] = {freq: [list(r) for r in zip(periods, path)]}
        out[area] = measures
    del out["NZD"]["TOVM"]
    return out


def make_fred(rng):
    days = [d.date().isoformat() for d in pd.bdate_range(end=pd.Timestamp(TODAY - timedelta(days=1)), periods=500)]
    months = [f"{p}-01" for p in pd.period_range("2023-01", "2026-11", freq="M")]
    out = {}
    for sid, level in zip(sources.FRED_DAILY, (4.21, 4.38, 2.02, 2.31, 0.17)):
        path = walk(rng, len(days), level, 0.006)
        out[sid] = [[d, round(v, 2)] for d, v in zip(days, path)]
    for sid, level, grow in (("PPIFIS", 146.8, 0.0022), ("CPIAUCSL", 317.5, 0.0023), ("CPILFESL", 323.2, 0.0026),
                             ("PCEPILFE", 123.9, 0.0023), ("PAYEMS", 159400, 0.001), ("UNRATE", 4.2, 0.002)):
        out[sid] = [[d, round(v, 3)] for d, v in zip(months, walk(rng, len(months), level, grow / 2, grow))]
    return out


def make_options(rng, prices):
    spots = {"FXE": 98.4, "FXB": 121.3, "FXY": 60.2, "FXA": 64.5, "FXC": 70.6, "FXF": 100.1, "UUP": 29.4,
             "SPY": 599, "QQQ": 519, "DIA": 438, "IWM": 232, "GLD": 243, "SLV": 27.8, "USO": 73.5, "UNG": 15.1,
             "CPER": 25.3, "PPLT": 87.0, "TLT": 89.2, "IBIT": 55.6, "ETHA": 26.1}
    latest, history = {}, {}
    for etf in ETFS:
        if etf == "IBIT":
            continue
        total = rng.randint(120, 800) if etf in ("FXA", "ETHA") else rng.randint(4000, 900000)
        pc = round(rng.uniform(0.45, 1.6), 3)
        call = round(total / (1 + pc))
        spot = spots[etf]
        latest[etf] = {"pc_oi": pc, "pc_vol": round(pc * rng.uniform(0.6, 1.4), 3), "call_oi": call,
                       "put_oi": total - call, "call_wall": float(round(spot * 1.04)),
                       "put_wall": float(round(spot * 0.95)), "spot": spot, "thin": total < 1000,
                       "as_of": TODAY.isoformat()}
        stored_days = 60 if etf in ("SPY", "QQQ", "GLD", "FXE", "TLT") else 8
        history[etf] = {(TODAY - timedelta(days=d)).isoformat(): round(max(0.2, pc + rng.gauss(0, 0.2)), 3)
                        for d in range(1, stored_days + 1)}
    return latest, history


def make_calendar():
    events = [(-2, "13:30", "CAD", "CPI m/m", "High", "0.1%", "0.4%"),
              (-1, "00:30", "AUD", "RBA Meeting Minutes", "Medium", "", ""),
              (-1, "13:30", "USD", "Core Durable Goods Orders m/m", "Medium", "0.3%", "0.1%"),
              (0, "07:00", "GBP", "Final GDP q/q", "Medium", "0.1%", "0.1%"),
              (0, "13:30", "USD", "Unemployment Claims", "High", "224K", "220K"),
              (1, "00:00", "All", "Christmas Day", "Holiday", "", ""),
              (1, "23:30", "JPY", "Tokyo Core CPI y/y", "Medium", "2.5%", "2.2%")]
    return [{"t": f"{TODAY + timedelta(days=d)}T{hm}:00+00:00", "ccy": c, "title": t, "impact": i, "forecast": f,
             "previous": p} for d, hm, c, t, i, f, p in events]


def make_listing(data):
    lacks = run.gaps(data, TODAY)
    today = TODAY.isoformat()
    old = (TODAY - timedelta(days=4)).isoformat()

    def entry(sid, name, url, fresh, newest, limit, note=""):
        return run.source_entry(sid, name, url, fresh, newest, limit, TODAY, note, lacks.get(sid, ""))

    return [
        entry("prices", "Prices (Yahoo Finance)", "https://finance.yahoo.com", True, today, 5),
        entry("cot", "CFTC positioning", "https://publicreporting.cftc.gov", True,
              (TODAY - timedelta(days=8)).isoformat(), 21),
        entry("oecd", "OECD economic data", "https://data-explorer.oecd.org", True, "2026-10-31", 230),
        entry("eurostat", "Eurostat", "https://ec.europa.eu/eurostat", True, "2026-10-31", 120),
        entry("fred", "FRED (US data)", "https://fred.stlouisfed.org", True,
              (TODAY - timedelta(days=1)).isoformat(), 10),
        entry("options", "Option chains (Yahoo Finance)", "https://finance.yahoo.com", True, today, 7,
              "Failed: IBIT."),
        entry("calendar", "Economic calendar (Forex Factory)", "https://www.forexfactory.com/calendar", True, today, 7),
        entry("gpr", "Geopolitical risk (Caldara & Iacoviello, CC BY)", "https://www.matteoiacoviello.com/gpr.htm",
              False, (TODAY - timedelta(days=9)).isoformat(), 21),
        entry("fng", "Crypto fear & greed (alternative.me)", "https://alternative.me/crypto/fear-and-greed-index/",
              False, None, 4, "Fetch failed and there is no stored copy."),
        {"id": "myfxbook", "name": "Myfxbook outlook", "url": "https://www.myfxbook.com/community/outlook",
         "status": "off", "as_of": None, "note": "No login set. Small-trader futures positions are used instead."},
    ]


def make_data(seed=7):
    rng = random.Random(seed)
    prices = make_prices(rng)
    # LEVELS has no PALLADIUM: that instrument has no price on purpose
    options, opt_hist = make_options(rng, prices)
    quotes = {k: {"day": s.index[-1], "price": s.iloc[-1], "chg": 100 * (s.iloc[-1] / s.iloc[-2] - 1)}
              for k, s in prices.items()}
    funds = {f: pd.Series(walk(rng, 300, 100, 0.012, 0.0003), index=pd.bdate_range(end=pd.Timestamp(TODAY), periods=300))
             for f in sorted(set(track.FUNDS.values()))}
    return {
        "funds": funds, "prices": prices, "quotes": quotes, "cot": make_cot(rng), "oecd": make_oecd(rng), "fred": make_fred(rng),
        "options": options, "opt_hist": opt_hist, "calendar": make_calendar(),
        "gpr": [[(TODAY - timedelta(days=d)).isoformat(), round(v, 2)]
                for d, v in zip(range(738, 8, -1), walk(rng, 730, 131, 0.02))],
        "fng": None, "retail": None,
    }


def build_sample():
    data = make_data()
    settings = dict(DEFAULTS)
    first, _ = run.build(data, make_listing(data), settings, TODAY, {}, f"{TODAY}T17:17:00Z", sample=True)
    # past scores are a synthetic walk that ends on today's real score
    rng = random.Random(11)
    days = [d.date().isoformat() for d in pd.bdate_range(end=pd.Timestamp(TODAY - timedelta(days=1)), periods=119)]
    history = {d: {} for d in days}
    for inst in first["instruments"]:
        v = inst["score"]
        for day in reversed(days):
            if v is None:
                break
            v = max(-10.0, min(10.0, v + rng.gauss(0, 0.5)))
            history[day][inst["id"]] = round(v, 1)
    # made-up rules change 40 days back, so the page shows both a judged set and a newer one
    extra = track.load({"rules": {d: ["earlier" if d < days[-40] else track.fingerprint(settings), 2, -2, 0.6]
                                  for d in days}})
    out, _ = run.build(data, make_listing(data), settings, TODAY, history, f"{TODAY}T17:17:00Z", sample=True,
                       extra=extra)
    return out


def main():
    path = run.ROOT / "sample" / "data.json"
    text = run.to_json(build_sample())
    sources.write_text(path, text)
    print(f"wrote {path} ({len(text) / 1024:.0f} KB)")


if __name__ == "__main__":
    main()
