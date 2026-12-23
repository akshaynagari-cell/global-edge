"""One fetch and one parse function per data source, plus the small state files.

Every parse_* raises on input it does not understand, so the caller can fall back to the last good copy.
No error raised here ever contains a URL (the Myfxbook login URL carries the password).
"""
import csv
import io
import json
import logging
import math
import os
import time
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import requests

from .instruments import COT_CODES, ETFS, PRICE_SYMBOLS
from .track import FIXED_HOLIDAYS

log = logging.getLogger("collector")
for noisy in ("urllib3", "requests"):  # urllib3 warnings can print full URLs
    logging.getLogger(noisy).setLevel(logging.CRITICAL)

BROWSER = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                         "Chrome/130.0 Safari/537.36",
           "Accept": "application/json,text/plain,*/*", "Accept-Language": "en-US,en;q=0.9"}
DEADLINE = [float("inf")]  # set by the run: no new HTTP call starts after it
WHY = {}  # {"source [call]": HTTP status or exception type} for this run's source notes; never a message or URL

URLS = {
    "cot": "https://publicreporting.cftc.gov/resource/6dca-aqww.json",
    "oecd": "https://sdmx.oecd.org/public/rest/data/OECD.SDD.STES,DSD_KEI@DF_KEI,4.0/USA+GBR+JPN+AUS+NZL+CAN+CHE+"
            "EA20.M+Q.CP+UNEMP+IR3TIB+IRSTCI+IRLT+B1GQ_Q+TOVM.PA+PT_LF+GR+PB...GY+_Z",
    # national CPI for the two KEI has none for
    "oecd_cpi": "https://sdmx.oecd.org/public/rest/data/OECD.SDD.TPS,DSD_PRICES_COICOP2018@DF_PRICES_C2018_ALL,1.0/"
                "JPN+CHE.M.N.CPI.PA._T.N.GY",
    "eurostat": "https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/",  # euro area CPI, unemployment
    "fred": "https://fred.stlouisfed.org/graph/fredgraph.csv",
    "calendar": "https://nfs.faireconomy.media/ff_calendar_thisweek.json",
    "gpr": "https://www.matteoiacoviello.com/gpr_files/data_gpr_daily_recent.xls",
    "fng": "https://api.alternative.me/fng/",
    "myfxbook": "https://www.myfxbook.com/api/",
}
FRED_DAILY = ["DGS2", "DGS10", "DFII10", "T10YIE", "T10Y2Y"]
FRED_MONTHLY = ["PPIFIS", "CPIAUCSL", "CPILFESL", "PCEPILFE", "PAYEMS", "UNRATE"]
AREAS = {"USA": "USD", "EA20": "EUR", "GBR": "GBP", "JPN": "JPY", "AUS": "AUD", "NZL": "NZD", "CAN": "CAD",
         "CHE": "CHF"}


class FetchError(Exception):
    pass


def reason(e):
    """Safe to publish: our own FetchError text (HTTP status or exception type), otherwise the type alone."""
    return str(e) if isinstance(e, FetchError) else type(e).__name__


def get(url, params=None, headers=None, timeout=20, tries=3):
    """GET with a polite retry on network errors, 429 and 5xx."""
    reason = "time budget used up"
    for attempt in range(tries):
        if time.monotonic() > DEADLINE[0]:
            break
        try:
            r = requests.get(url, params=params, headers=headers, timeout=timeout)
            if r.status_code == 200:
                return r
            reason = f"HTTP {r.status_code}"
            if r.status_code != 429 and r.status_code < 500:
                break
        except requests.RequestException as e:
            reason = type(e).__name__
        if attempt < tries - 1:
            time.sleep(2 * (attempt + 1))
    raise FetchError(reason)


def number(x):
    """float, or None for blanks, '.', NaN and junk."""
    try:
        v = float(str(x).replace(",", "").strip())
    except ValueError:
        return None
    return v if math.isfinite(v) else None


# ---------------------------------------------------------------- prices

def extract_closes(frame, symbol):
    """Close series for one symbol out of a yfinance download, whichever way the columns are stacked.
    NaN = Yahoo lists the session but gives no close; a day it doesn't list at all is left out."""
    if frame is None or len(frame) == 0:
        return None

    def column(name):
        for key in ((name, symbol), (symbol, name)) if isinstance(frame.columns, pd.MultiIndex) else (name,):
            if key in frame.columns:
                return frame[key]
        return None

    s, volume = column("Close"), column("Volume")
    if s is None:
        return None
    # the download lines all symbols up on one calendar: only a day the symbol really has got a volume
    return clean_series(s[s.notna() | volume.notna()] if volume is not None else s.dropna())


def clean_series(s):
    s = pd.to_numeric(s, errors="coerce")
    s = s.where(s > 0)  # WTI's negative print of April 2020 would break % returns
    if s.notna().sum() == 0:
        return None
    index = pd.DatetimeIndex(s.index)
    if index.tz is not None:
        index = index.tz_localize(None)  # keep the exchange's own calendar date
    s = pd.Series(s.values.astype(float), index=index.normalize())
    return s[~s.index.duplicated(keep="last")].sort_index()


def download_prices(today, extra=(), rounds=3):
    """{instrument id: close series, see extract_closes}. Symbols that fail are retried together, then given up on.
    extra: more symbols, keyed by their own name, that nothing else depends on."""
    import yfinance as yf
    wanted = dict(PRICE_SYMBOLS, VIX="^VIX", **{s: s for s in extra})
    out = {}
    for attempt in range(rounds):
        missing = {k: v for k, v in wanted.items() if k not in out}
        if not missing:
            break
        if attempt:
            time.sleep(5 * attempt)
        try:
            frame = yf.download(sorted(set(missing.values())), start=(today - timedelta(days=11 * 366)).isoformat(),
                                interval="1d", auto_adjust=True, keepna=True, progress=False, threads=True,
                                timeout=15)
        except Exception as e:  # yfinance raises many types
            log.warning("prices: download failed (%s)", type(e).__name__)
            WHY["prices"] = type(e).__name__
            wanted = {k: v for k, v in wanted.items() if k not in extra}  # in case one of them is the cause
            continue
        for key, symbol in missing.items():
            s = extract_closes(frame, symbol)
            if s is not None:
                out[key] = s
    return out


def parse_quote(meta, symbol):
    """{day, price, prev, chg}: the latest quote, the session it belongs to, the close before it, the change in %."""
    price, prev, offset, chg = (number(meta.get(k)) for k in (
        "regularMarketPrice", "chartPreviousClose", "gmtoffset", "regularMarketChangePercent"))
    when = meta.get("regularMarketTime")  # seconds; yfinance turns them into a Timestamp
    if not price or not prev or price < 0 or prev < 0 or offset is None or when is None:
        raise ValueError("no usable quote")
    when = when if isinstance(when, pd.Timestamp) else pd.Timestamp(when, unit="s", tz="UTC")
    if symbol.endswith("=F") or symbol == "DX-Y.NYB":  # from 18:00 New York time it is the next day's session
        local = when.tz_convert("America/New_York") + pd.Timedelta(hours=6)
    else:
        local = when.tz_convert("UTC") + pd.Timedelta(seconds=offset)
    if symbol.endswith("-USD"):
        chg = None  # crypto: Yahoo's figure is the last 24 hours, not the change since yesterday's close
    return {"day": local.tz_localize(None).normalize(), "price": price, "prev": prev,
            "chg": 100 * (price / prev - 1) if chg is None else chg}


def fetch_quotes(keys, budget=90, pause=0.3):
    """{instrument id: quote}. One small call each, tried twice; a symbol that fails is left out."""
    import yfinance as yf
    symbols = dict(PRICE_SYMBOLS, VIX="^VIX")
    out, stop, in_a_row = {}, time.monotonic() + budget, 0
    for key in sorted(keys, key=lambda k: symbols[k].endswith("=X")):  # FX last: it needs them least
        if time.monotonic() > min(stop, DEADLINE[0]) or in_a_row >= 4:
            log.warning("quotes: gave up with %d of %d", len(out), len(keys))
            break
        for attempt in range(2):
            time.sleep(pause if not attempt else 2)
            try:
                ticker = yf.Ticker(symbols[key])
                ticker.history(period="1d", timeout=10)
                # range=1d only: over a longer range chartPreviousClose is the close before that range
                out[key] = parse_quote(ticker.history_metadata, symbols[key])
                in_a_row = 0
                break
            except Exception as e:  # yfinance raises many types
                error = type(e).__name__
        else:
            log.warning("quote %s: %s", symbols[key], error)
            in_a_row += 1
    return out


SAME_CLOSE = 0.0002  # quotes are rounded to the exchange's decimals, bars are not


def settle(series, quote, today, every_day, holidays=FIXED_HOLIDAYS):
    """(closes without holes at the end, the quote or None, whether the last completed close is still unknown).

    Yahoo sometimes lists the last session or two without a close. The quote knows them: its previous close
    belongs to the session before its own day, its price to its own day. A real close is never replaced.
    every_day: this market has no weekends (crypto).
    """
    good, today = series.dropna(), pd.Timestamp(today)

    def shut(d):
        return not every_day and (d.month, d.day) in holidays

    if quote and quote["day"] < good.index[-1]:
        quote = None  # older than the bars
    if not quote:
        blank = series.index[series.isna()]
        return good, None, bool(((blank < today) & (blank > good.index[-2:][0])).any())
    day, unknown = quote["day"], False
    before = good[good.index < day]
    if len(before):
        between = pd.date_range(before.index[-1], day, freq="D" if every_day else "B", inclusive="neither")
        between = between[[not shut(d) for d in between]]
        # nothing happened between them if the previous close is the close we have: a holiday
        if len(between) and abs(quote["prev"] / before.iloc[-1] - 1) > SAME_CLOSE:
            blank = between[between.isin(series.index)]
            if len(blank) or len(between) == 1:
                good[(blank if len(blank) else between)[-1]] = quote["prev"]
            else:
                unknown = True  # several days missing and no telling which of them traded
    if day <= today and day not in good.index and not shut(day) and (every_day or day.day_of_week < 5):
        good[day] = quote["price"]
    return good.sort_index(), quote, unknown


def lost_closes(series, settled, quote, today, every_day, holidays=FIXED_HOLIDAYS):
    """Whether a recent session has no close and never will: the quote only reaches back one session."""
    last = (quote["day"] if quote else pd.Timestamp(today)) - pd.Timedelta(days=1)
    while not every_day and (last.day_of_week > 4 or (last.month, last.day) in holidays):
        last -= pd.Timedelta(days=1)
    recent = series.iloc[-25:]
    return any(d < last and d not in settled.index and (every_day or (d.month, d.day) not in holidays)
               for d in recent.index[recent.isna()])


# ---------------------------------------------------------------- CFTC positioning

def parse_cot(rows):
    """{code: [[date, fund long, fund short, small long, small short], ...]} oldest first."""
    if not isinstance(rows, list):
        raise ValueError("COT: expected a list")
    out = {}
    for row in rows:
        try:
            values = [number(row[k]) for k in ("noncomm_positions_long_all", "noncomm_positions_short_all",
                                                "nonrept_positions_long_all", "nonrept_positions_short_all")]
            day = date.fromisoformat(row["report_date_as_yyyy_mm_dd"][:10]).isoformat()
            code = row["cftc_contract_market_code"].strip()
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        if None not in values:
            out.setdefault(code, {})[day] = values
    if not out:
        raise ValueError("COT: no usable rows")
    return {code: [[d] + v for d, v in sorted(by_day.items())] for code, by_day in out.items()}


def fetch_cot(today):
    start = (today - timedelta(days=int(3.2 * 365))).isoformat()
    codes = ",".join(f"'{c}'" for c in COT_CODES)
    params = {"$select": "report_date_as_yyyy_mm_dd,cftc_contract_market_code,noncomm_positions_long_all,"
                         "noncomm_positions_short_all,nonrept_positions_long_all,nonrept_positions_short_all",
              "$where": f"cftc_contract_market_code in({codes}) AND report_date_as_yyyy_mm_dd >= '{start}T00:00:00.000'",
              "$order": "report_date_as_yyyy_mm_dd", "$limit": "50000"}
    return parse_cot(get(URLS["cot"], params=params, timeout=30).json())


# ---------------------------------------------------------------- OECD macro

def sdmx_observations(doc):
    """({dimension: code}, value) pairs from SDMX-JSON with AllDimensions."""
    root = doc.get("data", doc)
    structure = root.get("structure") or root["structures"][0]
    dims = structure["dimensions"]["observation"]
    names = [d["id"] for d in dims]
    values = [[v.get("id", v.get("value")) for v in d["values"]] for d in dims]
    for key, obs in root["dataSets"][0]["observations"].items():
        yield {n: values[i][int(k)] for i, (n, k) in enumerate(zip(names, key.split(":")))}, number(obs[0])


def parse_oecd(doc):
    """{currency: {measure: {"M"|"Q": [[period, value], ...]}}} from the Key Economic Indicators."""
    best = {}
    for o, v in sdmx_observations(doc):
        area, measure = AREAS.get(o["REF_AREA"]), o["MEASURE"]
        unit, activity = o.get("UNIT_MEASURE"), o.get("ACTIVITY", "_Z")
        transform, adjust = o.get("TRANSFORMATION", "_Z"), o.get("ADJUSTMENT", "_Z")
        wanted = {"CP": unit in ("GR", "PA") and transform == "GY" and activity in ("_T", "_Z"),
                  "B1GQ_Q": unit in ("GR", "PA") and transform == "GY",
                  "TOVM": unit in ("GR", "PA") and transform == "GY" and activity == "G47",
                  "UNEMP": unit == "PT_LF", "IR3TIB": unit == "PA", "IRSTCI": unit == "PA", "IRLT": unit == "PA"}
        if area is None or v is None or not wanted.get(measure):
            continue
        series = best.setdefault((area, measure, o["FREQ"]), {})
        series.setdefault((adjust == "Y", activity in ("_T", "_Z"), adjust, activity, unit), {})[o["TIME_PERIOD"]] = v
    # unemployment: an area with any seasonally adjusted series uses no unadjusted one, monthly or quarterly
    adjusted = {area for (area, measure, _), variants in best.items()
                if measure == "UNEMP" and any(key[0] for key in variants)}
    out = {}
    for (area, measure, freq), variants in best.items():
        if measure == "UNEMP" and area in adjusted:
            variants = {key: rows for key, rows in variants.items() if key[0]}
            if not variants:
                continue
        # one variant only, so a change is never computed across two adjustments
        chosen = max(variants.items(), key=lambda kv: (max(kv[1]), kv[0]))[1]
        out.setdefault(area, {}).setdefault(measure, {})[freq] = [[p, chosen[p]] for p in sorted(chosen)]
    if not out:
        raise ValueError("OECD: no usable series")
    return out


def sdmx_params(today):
    return {"startPeriod": f"{today.year - 2}-01", "dimensionAtObservation": "AllDimensions", "format": "jsondata"}


def fetch_oecd(today):
    return parse_oecd(get(URLS["oecd"], params=sdmx_params(today), timeout=60, tries=2).json())


def parse_oecd_cpi(doc):
    """Monthly national CPI, % on a year earlier, in the same structure as parse_oecd."""
    wanted = {"FREQ": "M", "METHODOLOGY": "N", "MEASURE": "CPI", "UNIT_MEASURE": "PA", "EXPENDITURE": "_T",
              "ADJUSTMENT": "N", "TRANSFORMATION": "GY"}
    series = {}
    for o, v in sdmx_observations(doc):
        area = AREAS.get(o.get("REF_AREA"))
        if area and v is not None and all(o.get(k) == x for k, x in wanted.items()):
            series.setdefault(area, {})[o["TIME_PERIOD"]] = v
    if not series:
        raise ValueError("OECD CPI: no usable series")
    return {area: {"CP": {"M": [[p, rows[p]] for p in sorted(rows)]}} for area, rows in series.items()}


def fetch_oecd_cpi(today):
    return parse_oecd_cpi(get(URLS["oecd_cpi"], params=sdmx_params(today), timeout=30, tries=2).json())


# ---------------------------------------------------------------- Eurostat (euro area)

def parse_jsonstat(doc, **pick):
    """[[period, value], ...] for one series of a JSON-stat 2.0 cube. `pick` names the category wanted in
    each dimension that has more than one. Periods without a value are left out."""
    at, stride, times = 0, 1, None
    for name, size in zip(reversed(doc["id"]), reversed(doc["size"])):  # row-major: last dimension fastest
        index = doc["dimension"][name]["category"]["index"]
        if name == "time":
            times, step = index, stride
        elif name in pick:
            at += index[pick[name]] * stride  # KeyError: not the series asked for
        elif size != 1:
            raise ValueError(f"Eurostat: several {name}")
        stride *= size
    if times is None:
        raise ValueError("Eurostat: no time dimension")
    rows = [[p, number(doc["value"].get(str(at + i * step)))] for p, i in times.items()]
    rows = sorted(r for r in rows if r[1] is not None)
    if not rows:
        raise ValueError("Eurostat: no values")
    return rows


def eurostat(today, table, pick):
    params = {"format": "JSON", "lang": "EN", "sinceTimePeriod": f"{today.year - 2}-01", **pick}
    return parse_jsonstat(get(URLS["eurostat"] + table, params=params, timeout=30, tries=2).json(), **pick)


def fetch_eurostat_cpi(today):
    rows = eurostat(today, "ei_cphi_m", {"geo": "EA", "unit": "RT12", "indic": "TOTAL"})
    return {"EUR": {"CP": {"M": rows}}}


def fetch_eurostat_unemp(today):
    """The euro area's code changes when a country joins: ask for both, keep the one that goes furthest."""
    found, error = [], None
    for geo in ("EA21", "EA20"):
        try:
            found.append(eurostat(today, "une_rt_m",
                                  {"geo": geo, "s_adj": "SA", "age": "TOTAL", "sex": "T", "unit": "PC_ACT"}))
        except (FetchError, ValueError, KeyError, TypeError, AttributeError) as e:
            error = e
    if not found:
        raise error
    return {"EUR": {"UNEMP": {"M": max(found, key=lambda rows: rows[-1][0])}}}  # a tie goes to EA21


# ---------------------------------------------------------------- FRED

def parse_fred(text):
    rows = list(csv.reader(io.StringIO(text.lstrip("\ufeff"))))
    if not rows or len(rows[0]) < 2 or rows[0][0].strip().lower() not in ("date", "observation_date"):
        raise ValueError("FRED: not the expected CSV")
    out = []
    for row in rows[1:]:
        if len(row) >= 2 and number(row[1]) is not None:
            try:
                out.append([date.fromisoformat(row[0]).isoformat(), number(row[1])])
            except ValueError:
                continue
    if not out:
        raise ValueError("FRED: no values")
    return sorted(out)


def fetch_fred(today):
    """(data for the series that worked, ids that did not). Gives up after 2 failures in a row."""
    out, failed, in_a_row = {}, [], 0
    for sid in FRED_DAILY + FRED_MONTHLY:
        years = 2 if sid in FRED_DAILY else 4
        if in_a_row >= 2:
            failed.append(sid)
            continue
        try:
            params = {"id": sid, "cosd": (today - timedelta(days=365 * years)).isoformat()}
            out[sid] = parse_fred(get(URLS["fred"], params=params, timeout=15, tries=2).text)
            in_a_row = 0
        except (FetchError, ValueError, csv.Error) as e:
            log.warning("fred %s: %s", sid, e)
            WHY["fred"] = reason(e)
            failed.append(sid)
            in_a_row += 1
    return out, failed


# ---------------------------------------------------------------- options

def summarise_options(chains, spot, today):
    """chains: [(calls frame, puts frame)] with strike, openInterest, volume. Walls: strikes near the price only."""
    totals = {}
    for side, frames in (("call", [c for c, _ in chains]), ("put", [p for _, p in chains])):
        frame = pd.concat(frames)
        oi = frame["openInterest"].fillna(0)
        totals[side + "_oi"] = int(oi.sum())
        totals[side + "_vol"] = int(frame["volume"].fillna(0).sum())
        by_strike = oi.groupby(frame["strike"]).sum()
        near = by_strike[abs(by_strike.index - spot) <= 0.25 * spot] if spot else by_strike[:0]
        totals[side + "_wall"] = float(near.idxmax()) if near.sum() > 0 else None
    call_oi, put_oi = totals["call_oi"], totals["put_oi"]
    if call_oi + put_oi == 0:  # Yahoo sometimes serves zeros outside market hours
        raise ValueError("options: no open interest reported")
    return {"pc_oi": round(put_oi / call_oi, 3) if call_oi else None,
            "pc_vol": round(totals["put_vol"] / totals["call_vol"], 3) if totals["call_vol"] else None,
            "call_oi": call_oi, "put_oi": put_oi, "call_wall": totals["call_wall"], "put_wall": totals["put_wall"],
            "spot": spot, "thin": call_oi + put_oi < 1000, "as_of": today.isoformat()}


def fetch_options_one(etf, today, pause=1.0):
    import yfinance as yf
    ticker = yf.Ticker(etf)
    expiries = [e for e in ticker.options if 7 <= (date.fromisoformat(e) - today).days <= 60][:3]
    chains, spot = [], None
    for expiry in expiries:
        time.sleep(pause)
        chain = ticker.option_chain(expiry)
        chains.append((chain.calls, chain.puts))
        spot = number((chain.underlying or {}).get("regularMarketPrice")) or spot
    if not chains:
        raise ValueError("options: no expiry 7-60 days out")
    return summarise_options(chains, spot, today)


def fetch_options(today, have, budget=120):
    """Fresh summaries for ETFs not already fetched today. Stops when the time budget is spent."""
    out, failed, stop = {}, [], time.monotonic() + budget
    in_a_row = 0
    for etf in ETFS:
        if have.get(etf, {}).get("as_of") == today.isoformat():
            continue
        if time.monotonic() > min(stop, DEADLINE[0]) or in_a_row >= 4:
            failed.append(etf)
            continue
        try:
            out[etf] = fetch_options_one(etf, today)
            in_a_row = 0
        except Exception as e:  # yfinance raises many types
            log.warning("options %s: %s", etf, type(e).__name__)
            WHY["options"] = type(e).__name__
            failed.append(etf)
            in_a_row += 1
    return out, failed


# ---------------------------------------------------------------- calendar, GPR, fear & greed

def parse_calendar(rows):
    if not isinstance(rows, list):
        raise ValueError("calendar: expected a list")
    out = []
    for row in rows:
        try:
            when = datetime.fromisoformat(row["date"])
            if when.tzinfo is None:
                continue
            out.append({"t": when.isoformat(), "ccy": str(row["country"]), "title": str(row["title"]),
                        "impact": str(row["impact"]), "forecast": str(row.get("forecast") or ""),
                        "previous": str(row.get("previous") or "")})
        except (KeyError, TypeError, ValueError):
            continue
    if not out:
        raise ValueError("calendar: no usable rows")
    return sorted(out, key=lambda r: (datetime.fromisoformat(r["t"]), r["ccy"], r["title"]))


def fetch_calendar():
    return parse_calendar(get(URLS["calendar"], headers=BROWSER, tries=1).json())  # at most one call per run


def parse_gpr(frame):
    """[[date, 30-day average]] for the last two years."""
    cols = {str(c).strip().lower(): c for c in frame.columns}
    if "date" in cols and pd.api.types.is_datetime64_any_dtype(frame[cols["date"]]):
        days = frame[cols["date"]]
    elif "day" in cols:
        days = pd.to_datetime(frame[cols["day"]].astype("Int64").astype(str), format="%Y%m%d", errors="coerce")
    elif "date" in cols:
        days = pd.to_datetime(frame[cols["date"]], errors="coerce")
    else:
        raise ValueError("GPR: no date column")
    if "gprd_ma30" in cols:
        values = pd.to_numeric(frame[cols["gprd_ma30"]], errors="coerce")
    elif "gprd" in cols:
        values = pd.to_numeric(frame[cols["gprd"]], errors="coerce").rolling(30).mean()
    else:
        raise ValueError("GPR: no GPRD column")
    s = pd.Series(values.values, index=pd.DatetimeIndex(days))
    s = s[s.index.notna()].dropna().sort_index()
    if len(s) == 0:
        raise ValueError("GPR: no values")
    s = s[s.index > s.index[-1] - pd.Timedelta(days=730)]
    return [[d.date().isoformat(), round(float(v), 2)] for d, v in s.items()]


def parse_gpr_xls(content):
    if not content.startswith(b"\xd0\xcf\x11\xe0"):  # old-style Excel signature; an HTML page is not this
        raise ValueError("GPR: not an .xls file")
    return parse_gpr(pd.read_excel(io.BytesIO(content), engine="xlrd"))


def fetch_gpr():
    return parse_gpr_xls(get(URLS["gpr"], headers=BROWSER, timeout=30, tries=2).content)


def parse_fng(doc):
    out = {}
    try:
        for row in doc["data"]:
            day = datetime.fromtimestamp(int(row["timestamp"]), timezone.utc).date().isoformat()
            if number(row["value"]) is not None:
                out[day] = number(row["value"])
    except (KeyError, TypeError, ValueError, OverflowError):
        raise ValueError("fear & greed: unexpected shape") from None
    if not out:
        raise ValueError("fear & greed: no values")
    return [[d, out[d]] for d in sorted(out)]


def fetch_fng():
    return parse_fng(get(URLS["fng"], params={"limit": 60}).json())


# ---------------------------------------------------------------- Myfxbook (optional)

def parse_outlook(doc):
    """{symbol: percent long}."""
    if not isinstance(doc, dict) or doc.get("error") not in (False, "false") or "symbols" not in doc:
        raise ValueError("Myfxbook: no outlook")
    out = {}
    for row in doc["symbols"]:
        value = number(row.get("longPercentage")) if isinstance(row, dict) else None
        if value is not None and 0 <= value <= 100 and row.get("name"):
            out[str(row["name"]).upper()] = value
    if not out:
        raise ValueError("Myfxbook: no symbols")
    return out


def fetch_myfxbook(email, password):
    session = None
    try:
        login = get(URLS["myfxbook"] + "login.json", params={"email": email, "password": password}, tries=1).json()
        if login.get("error") not in (False, "false") or not login.get("session"):
            raise ValueError("Myfxbook: login refused")
        session = str(login["session"])
        # appended by hand: the session arrives already URL-encoded
        return parse_outlook(get(URLS["myfxbook"] + "get-community-outlook.json?session=" + session, tries=1).json())
    finally:
        if session:
            try:
                get(URLS["myfxbook"] + "logout.json?session=" + session, tries=1)
            except FetchError:
                pass


# ---------------------------------------------------------------- state files

def load_json(path):
    """A dict, or {} with a warning when the file is missing or damaged."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
        log.warning("state %s has the wrong shape: treated as empty", path.name)
    except FileNotFoundError:
        log.warning("state %s is missing: starting empty", path.name)
    except (OSError, ValueError, RecursionError) as e:
        log.warning("state %s is damaged (%s): treated as empty", path.name, type(e).__name__)
    return {}


def write_text(path, text):
    """Atomic, and leaves the file alone when nothing changed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if path.read_text(encoding="utf-8") == text:
            return
    except (OSError, UnicodeDecodeError):
        pass
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
