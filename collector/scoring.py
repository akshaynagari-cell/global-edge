"""Factors, category scores and labels. Pure functions: data in, data out."""
import math
from datetime import date, timedelta

import pandas as pd

from .instruments import BY_ID, INSTRUMENTS, MAJORS

RULES = 1  # raise when a change in this file changes scores: the track record counts before and after apart
CATEGORIES = [
    ("technical", "Technical", "Price trend and momentum on completed daily bars."),
    ("positioning", "Positioning", "What large speculators hold in futures (CFTC, weekly)."),
    ("retail", "Retail", "What small traders are doing, read the other way round."),
    ("options", "Options", "Puts against calls on a matching US-listed fund, against its own last weeks."),
    ("growth", "Growth", "Economic growth, retail sales and jobs."),
    ("rates", "Inflation and rates", "Inflation, interest rates, yields and the dollar."),
    ("seasonality", "Seasonality", "How this calendar month went over the last 10 years."),
    ("risk", "Risk", "Geopolitical risk, for gold and silver."),
]
DEFAULTS = {
    "weights": {"technical": 25, "positioning": 20, "retail": 10, "options": 10, "growth": 10, "rates": 20,
                "seasonality": 5, "risk": 10},
    "thresholds": {"strong_buy": 5, "buy": 2, "sell": -2, "strong_sell": -5},
    "low_data_coverage": 0.6,
    "options_contrarian": False,
    "hidden": [],
}
LIMITS = {"price": 5, "cot": 21, "M": 120, "Q": 230, "fred_daily": 10, "fred_monthly": 75, "options": 7,
          "gpr": 21, "fng": 4, "myfxbook": 3}

MACRO_NAMES = {"growth.gdp": "GDP growth", "growth.retail_sales": "Retail sales", "growth.jobs": "Unemployment",
               "rates.cpi": "Inflation", "rates.short_rate": "Overnight rate", "rates.real_rate": "Real rate",
               "rates.y10_change": "10-year yield change", "rates.y2": "US 2-year yield",
               "rates.real10": "US 10-year real yield", "rates.dxy": "US dollar", "rates.y10": "10-year yield"}
CURRENCY_MACRO = ["growth.gdp", "growth.retail_sales", "growth.jobs", "rates.cpi", "rates.short_rate",
                  "rates.real_rate", "rates.y10_change"]
# +1: the factor scores +1 when the reading rises
US_INDEX = {"growth.gdp": 1, "growth.jobs": -1, "rates.cpi": -1, "rates.y2": -1, "rates.real10": -1, "rates.dxy": -1}
PRECIOUS = {"growth.gdp": -1, "growth.jobs": 1, "rates.cpi": 1, "rates.y2": -1, "rates.real10": -1, "rates.dxy": -1}
COMMODITY = {"growth.gdp": 1, "growth.jobs": -1, "rates.cpi": 1, "rates.dxy": -1}
CRYPTO = {"rates.y2": -1, "rates.real10": -1, "rates.dxy": -1}
TREASURY = {"growth.gdp": -1, "growth.jobs": 1, "rates.cpi": -1, "rates.y2": -1}
OTHER_INDEX = {"growth.gdp": 1, "growth.jobs": -1, "rates.cpi": -1, "rates.y10": -1}
THRESHOLD = {"growth.gdp": 0.2, "growth.jobs": 0.1, "rates.cpi": 0.1, "rates.y2": 0.1, "rates.real10": 0.1,
             "rates.y10": 0.1, "rates.dxy": 0.5}


# ---------------------------------------------------------------- helpers

def factor(fid, name, points, maximum, value, as_of=None, source="", why=""):
    return {"id": fid, "cat": fid.split(".")[0], "name": name, "points": points, "max": maximum, "value": value,
            "as_of": as_of, "source": source, "why": why}


def missing(fid, name, maximum, reason, source="", as_of=None, na=False):
    """na: no source can ever exist for this market, so it does not count against coverage."""
    out = factor(fid, name, None, maximum, reason, as_of, source, "Not scored: left out of the total.")
    return {**out, "na": True} if na else out


def age(day, today):
    return (today - date.fromisoformat(day)).days


def sign(x):
    return (x > 0) - (x < 0)


def half_up(x, places=1):
    """Same result as JavaScript's Math.round(x * 10) / 10 for places=1."""
    return math.floor(x * 10 ** places + 0.5) / 10 ** places + 0.0


def rank_text(n):
    """52 -> '52nd percentile'."""
    if not 0 < n < 100:
        return f"{'lowest' if n <= 0 else 'highest'} percentile"
    return f"{n}{'th' if 10 < n % 100 < 14 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')} percentile"


def percentile(value, values):
    """0..100: share of `values` below `value`, ties counting half."""
    below = sum(v < value for v in values)
    equal = sum(v == value for v in values)
    return 100 * (below + 0.5 * equal) / len(values)


# ---------------------------------------------------------------- score

def combine(factors, weights):
    """(score -10..10 or None, coverage 0..1). Factor order and category order fix the float result."""
    used = applies = total = 0.0
    for cat in DEFAULTS["weights"]:
        mine = [f for f in factors if f["cat"] == cat]
        if all(f.get("na") for f in mine):  # also true when there are none
            continue
        weight = weights[cat]
        applies += weight
        points = maximum = 0.0
        for f in mine:  # a plain left-to-right sum, as the page does it
            if f["points"] is not None:
                points += f["points"]
                maximum += f["max"]
        if maximum:
            used += weight
            total += weight * (points / maximum)
    if not used:
        return None, 0.0
    return half_up(10 * total / used), used / applies


def label(score, thresholds):
    if score is None:
        return None
    if score >= thresholds["strong_buy"]:
        return "Strong Buy"
    if score >= thresholds["buy"]:
        return "Buy"
    if score > thresholds["sell"]:
        return "Neutral"
    if score > thresholds["strong_sell"]:
        return "Sell"
    return "Strong Sell"


# ---------------------------------------------------------------- price, technicals, seasonality

def completed(series, today):
    return series[series.index < pd.Timestamp(today)]


def price_block(series, today, quote=None, unknown=False):
    """quote: the latest price and its own change on the day; daily bars can lack a session or, in futures,
    switch contract. unknown: the last completed close is missing, so bars can't give a 1-day change."""
    if series is None or len(series) == 0:
        return None
    if quote:
        series = series.copy()
        series[quote["day"]] = quote["price"]  # settle() makes sure this is the newest day
    last = float(series.iloc[-1])

    def change(base):
        return round(100 * (last / float(base) - 1), 2)

    before_year = series[series.index < pd.Timestamp(today.year, 1, 1)]
    spark = series.iloc[-90:]
    changes = {f"chg{n}d": change(series.iloc[-n - 1]) if len(series) > n else None for n in (1, 5, 20)}
    if quote or unknown:
        changes["chg1d"] = round(quote["chg"], 2) if quote else None
    return {"last": float(f"{last:.6g}"), **changes,
            "chgytd": change(before_year.iloc[-1]) if len(before_year) else None,
            "as_of": min(series.index[-1].date(), today).isoformat(),
            "spark": [float(f"{v:.6g}") for v in spark],
            "dates": [spark.index[0].date().isoformat(), spark.index[-1].date().isoformat()]}


def rsi(closes, n=14):
    delta = closes.diff().iloc[1:]
    gain = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean().iloc[-1]
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean().iloc[-1]
    if gain + loss == 0:
        return 50.0
    return float(100 * gain / (gain + loss))


def technicals(series, today):
    """[trend, momentum] from completed bars, or unavailable."""
    names = (("technical.trend", "Trend", 2), ("technical.momentum", "Momentum", 1))
    closes = completed(series, today) if series is not None else []
    if len(closes) == 0:
        return [missing(i, n, m, "No price data", "Yahoo Finance") for i, n, m in names]
    as_of = closes.index[-1].date().isoformat()
    if age(as_of, today) > LIMITS["price"]:
        return [missing(i, n, m, f"Prices stop at {as_of}", "Yahoo Finance", as_of) for i, n, m in names]
    last = float(closes.iloc[-1])
    out = []
    if len(closes) >= 200:
        s50, s200 = float(closes.iloc[-50:].mean()), float(closes.iloc[-200:].mean())
        points = sign(last - s50) + sign(last - s200)
        words = ["above" if last > s else "below" for s in (s50, s200)]
        out.append(factor(*names[0][:2], points, 2, f"{words[0]} 50-day, {words[1]} 200-day average", as_of,
                          "Yahoo Finance", f"Close {last:.6g}; 50-day {s50:.6g}; 200-day {s200:.6g}."))
    else:
        out.append(missing(*names[0], "Under 200 days of prices", "Yahoo Finance", as_of))
    if len(closes) >= 50:
        r, chg = rsi(closes), 100 * (last / float(closes.iloc[-21]) - 1)
        points = 1 if r > 55 and chg > 0 else -1 if r < 45 and chg < 0 else 0
        why = {1: "Rising with strength.", -1: "Falling with weakness.", 0: "No clear push either way."}[points]
        out.append(factor(*names[1][:2], points, 1, f"RSI {r:.0f}, 20-day {chg:+.1f}%", as_of, "Yahoo Finance", why))
    else:
        out.append(missing(*names[1], "Under 50 days of prices", "Yahoo Finance", as_of))
    return out


def season_table(series, today):
    """12 rows of {m, avg %, hit 0..1, n} over the last 10 completed years, or None."""
    closes = completed(series, today) if series is not None else []
    if len(closes) == 0:
        return None
    monthly = closes.resample("ME").last()
    returns = (100 * (monthly / monthly.shift(1) - 1)).dropna()
    returns = returns[(returns.index.year >= today.year - 10) & (returns.index.year < today.year)]
    rows = []
    for m in range(1, 13):
        r = returns[returns.index.month == m]
        rows.append({"m": m, "avg": round(float(r.mean()), 2) if len(r) else None,
                     "hit": round(float((r > 0).mean()), 2) if len(r) else None, "n": len(r)})
    return rows


def seasonality(table, today, series):
    args = ("seasonality.month", "This month, 10 years", 1)
    stale = series is None or len(series) == 0 or age(series.index[-1].date().isoformat(), today) > LIMITS["price"]
    row = table[today.month - 1] if table else None
    if stale or not row or row["n"] < 7:
        reason = "Prices are missing or old" if stale else "Under 7 years of history"
        return missing(*args, reason, "Yahoo Finance")
    points = 1 if row["avg"] > 0 and row["hit"] >= 0.6 else -1 if row["avg"] < 0 and row["hit"] <= 0.4 else 0
    month = date(2000, today.month, 1).strftime("%B")
    return factor(*args[:2], points, 1, f"{month}: average {row['avg']:+.1f}%, up {row['hit']:.0%} of {row['n']} years",
                  completed(series, today).index[-1].date().isoformat(), "Yahoo Finance",
                  {1: "Usually a rising month.", -1: "Usually a falling month.", 0: "No strong habit."}[points])


def average_factors(pairs, currency):
    """A currency's technicals and seasonality: its pairs' points, each turned to the currency's direction."""
    out = []
    ids = [("technical.trend", "Trend", 2), ("technical.momentum", "Momentum", 1),
           ("seasonality.month", "This month, 10 years", 1)]
    for fid, name, maximum in ids:
        found = []
        for p in pairs:
            f = next(f for f in p["factors"] if f["id"] == fid)
            if f["points"] is not None:
                found.append((f["points"] * (1 if p["base"] == currency else -1), f["as_of"]))
        if len(found) < 4:
            out.append(missing(fid, name, maximum, "Too few pairs have data", "Yahoo Finance"))
        else:
            points = round(sum(p for p, _ in found) / len(found), 2) + 0.0
            out.append(factor(fid, name, points, maximum, f"Average of {len(found)} pairs: {points:+.2f}",
                              max(d for _, d in found), "Yahoo Finance",
                              f"How {currency} is doing against the others."))
    return out


def average_season(tables, currency):
    """tables: [(pair, table)]."""
    rows = []
    for m in range(12):
        found = [(t[m], p["base"] == currency) for p, t in tables if t and t[m]["n"]]
        if not found:
            rows.append({"m": m + 1, "avg": None, "hit": None, "n": 0})
            continue
        rows.append({"m": m + 1,
                     "avg": round(sum(r["avg"] if up else -r["avg"] for r, up in found) / len(found), 2) + 0.0,
                     "hit": round(sum(r["hit"] if up else 1 - r["hit"] for r, up in found) / len(found), 2),
                     "n": min(r["n"] for r, _ in found)})
    return rows if any(r["n"] for r in rows) else None


# ---------------------------------------------------------------- positioning, options, retail

def net_percent(long, short):
    return 100 * (long - short) / (long + short) if long + short > 0 else None


def unusual(net, pctile):
    """'unusually long' and so on at a 3-year extreme, else None. A high percentile can still be a net short."""
    if pctile is None or 10 < pctile < 90:
        return None
    if pctile >= 90:
        return "unusually long" if net >= 0 else "unusually lightly short"
    return "unusually short" if net < 0 else "unusually lightly long"


def cot_block(rows, today):
    """Summary of one market's weekly reports ([date, fund long, fund short, small long, small short])."""
    hist = [(r[0], net_percent(r[1], r[2]), net_percent(r[3], r[4]), r[1], r[2]) for r in rows or []]
    hist = [h for h in hist if h[1] is not None]
    if not hist:
        return None
    day, net, small, long, short = hist[-1]
    newest = date.fromisoformat(day)
    window = [h for h in hist if (newest - date.fromisoformat(h[0])).days <= 3 * 365]
    older = [h for h in hist if (newest - date.fromisoformat(h[0])).days >= 25]
    enough = len(window) >= 52
    pctile = percentile(net, [h[1] for h in window]) if enough else None
    small_pctile = None
    if enough and small is not None:
        small_pctile = percentile(small, [h[2] for h in window if h[2] is not None])
    return {"as_of": day, "net_pct": round(net, 1), "pctile": None if pctile is None else round(pctile),
            "crowded": unusual(net, pctile),
            "chg": round(net - older[-1][1], 1) if older else None, "long": int(long), "short": int(short),
            "small_pct": None if small is None else round(small, 1),
            "small_pctile": None if small_pctile is None else round(small_pctile),
            "hist": [[h[0], round(h[1], 1)] for h in hist[-156:]]}


def positioning(block, today, why_none, na=False):
    names = (("positioning.cot_net", "Funds net position"), ("positioning.cot_change", "Funds 4-week change"))
    if not block or age(block["as_of"], today) > LIMITS["cot"]:
        reason = f"Last report {block['as_of']} is too old" if block else why_none
        return [missing(i, n, 1, reason, "CFTC", block and block["as_of"], na) for i, n in names]
    net, chg, day = block["net_pct"], block["chg"], block["as_of"]
    points = 1 if net > 5 else -1 if net < -5 else 0
    crowd = f" {block['crowded'].capitalize()} compared with the last 3 years ({rank_text(block['pctile'])})." \
        if block["crowded"] else ""
    out = [factor(*names[0], points, 1, f"Funds {abs(net):.0f}% net {'long' if net >= 0 else 'short'}", day, "CFTC",
                  {1: "Large speculators are on the buy side.", -1: "Large speculators are on the sell side.",
                   0: "Large speculators are about even."}[points] + crowd)]
    if chg is None:
        return out + [missing(*names[1], 1, "Not enough history", "CFTC", day)]
    points = 1 if chg > 3 else -1 if chg < -3 else 0
    out.append(factor(*names[1], points, 1, f"{chg:+.1f} points", day, "CFTC",
                      {1: "Funds have been adding longs.", -1: "Funds have been moving short.",
                       0: "Little change."}[points]))
    return out


def options_factor(etf, summary, history, today, contrarian):
    args = ("options.pc", "Puts against calls", 1)
    if not etf:
        return missing(*args, "No options fund for this market", na=True)
    source = f"Yahoo options ({etf})"
    if not summary or age(summary["as_of"], today) > LIMITS["options"]:
        return missing(*args, "No recent option data", source, summary and summary["as_of"])
    day, pc = summary["as_of"], summary["pc_oi"]
    if summary["thin"] or pc is None:
        total = summary["call_oi"] + summary["put_oi"]
        return missing(*args, f"Too thin: {total:,} contracts open", source, day)
    past = [v for d, v in (history or {}).items() if d < day]
    if len(past) < 20:
        return missing(*args, f"Put/call {pc:.2f}, collecting history: {len(past)} of 20 days", source, day)
    rank = percentile(pc, past)
    points = 1 if rank < 30 else -1 if rank > 70 else 0
    value = f"Put/call {pc:.2f}, {rank_text(round(rank))} of its own {len(past)} days"
    why = {1: "Calls are unusually favoured.", -1: "Puts are unusually favoured.", 0: "Nothing unusual."}[points]
    if contrarian:
        points = -points
        why += " Read as contrarian."
    return factor(*args[:2], points, 1, value, day, source, why)


def retail_factor(inst, block, data, today):
    """Myfxbook crowd if there is one; else fear & greed for crypto, small futures traders for the rest."""
    args = ("retail.crowd", "Retail crowd")
    book = data.get("retail") or {}
    long = (book.get("long") or {}).get(inst["id"])
    if inst["class"] == "crypto":
        rows = data.get("fng")
        if not rows or age(rows[-1][0], today) > LIMITS["fng"]:
            return missing(*args, 1, "No recent fear & greed reading", "alternative.me")
        day, v = rows[-1]
        points = 1 if v <= 25 else -1 if v >= 75 else 0
        return factor(*args, points, 1, f"Fear & greed {v:.0f}", day, "alternative.me",
                      {1: "Fear is high: contrarian buy.", -1: "Greed is high: contrarian sell.",
                       0: "Mood is not extreme."}[points])
    if long is not None and inst["class"] not in ("currency", "dollar") and age(book["as_of"], today) <= LIMITS["myfxbook"]:
        points = -2 if long >= 75 else -1 if long >= 60 else 2 if long <= 25 else 1 if long <= 40 else 0
        return factor(*args, points, 2, f"{long:.0f}% of retail traders long", book["as_of"], "Myfxbook",
                      "Read against the crowd.")
    if inst["class"] == "fx":
        return None  # caller builds it from the two currencies
    if not block or block["small_pctile"] is None or age(block["as_of"], today) > LIMITS["cot"]:
        return missing(*args, 1, "No small-trader data", "CFTC", block and block["as_of"],
                       na=not inst["cot"] and long is None)
    rank = block["small_pctile"]
    points = -1 if rank >= 80 else 1 if rank <= 20 else 0
    return factor(*args, points, 1, f"Small traders at {rank_text(rank)} (3 years)", block["as_of"], "CFTC",
                  {1: "Small traders are unusually short.", -1: "Small traders are unusually long.",
                   0: "Small traders are not at an extreme."}[points])


# ---------------------------------------------------------------- macro

def period_end(period):
    """'2026-10' or '2026-Q3' -> last day of that period."""
    return pd.Period(period.replace("-Q", "Q"), freq="Q" if "Q" in period else "M").end_time.date()


def pick_series(oecd, area, measure, today):
    """(rows, freq): monthly unless the quarterly series is newer. None if missing or too old."""
    both = (oecd or {}).get(area, {}).get(measure, {})
    month, quarter = both.get("M"), both.get("Q")
    if month and (not quarter or period_end(month[-1][0]) >= period_end(quarter[-1][0])):
        rows, freq = month, "M"
    elif quarter:
        rows, freq = quarter, "Q"
    else:
        return None
    return (rows, freq) if (today - period_end(rows[-1][0])).days <= LIMITS[freq] else None


def change_3m(rows, freq):
    """Latest minus the reading about three months before."""
    last = pd.Period(rows[-1][0].replace("-Q", "Q"), freq=freq)
    target = last - (3 if freq == "M" else 1)
    for p, v in reversed(rows[:-1]):
        then = pd.Period(p.replace("-Q", "Q"), freq=freq)
        if then <= target:
            return rows[-1][1] - v if (target - then).n <= 2 else None
    return None


EUROSTAT = {("EUR", "CP"), ("EUR", "UNEMP")}  # everything else in the macro block is from the OECD


def macro_source(area, measure):
    return "Eurostat" if (area, measure) in EUROSTAT else "OECD"


def reading_source(cur, fid):
    if fid == "rates.real_rate" and (cur, "CP") in EUROSTAT:
        return "OECD, Eurostat"
    return macro_source(cur, MEASURES[fid])


MEASURES = {"growth.gdp": "B1GQ_Q", "growth.retail_sales": "TOVM", "growth.jobs": "UNEMP", "rates.cpi": "CP",
            "rates.short_rate": "IRSTCI", "rates.real_rate": "IRSTCI", "rates.y10_change": "IRLT"}


def currency_reading(oecd, cur, fid, today):
    """(value, as_of, text) or None."""
    got = pick_series(oecd, cur, MEASURES[fid], today)
    if not got:
        return None
    rows, freq = got
    period, v = rows[-1]
    day = period_end(period).isoformat()
    if fid in ("growth.jobs", "rates.y10_change"):
        v = change_3m(rows, freq)
        if v is None:
            return None
        return round(v, 6), day, f"{v:+.2f} points in 3 months ({period})"
    if fid == "rates.real_rate":
        cpi = pick_series(oecd, cur, "CP", today)
        if not cpi:
            return None
        v -= cpi[0][-1][1]
        day = min(day, period_end(cpi[0][-1][0]).isoformat())
    words = {"growth.gdp": "% a year", "growth.retail_sales": "% a year", "rates.cpi": "% a year"}.get(fid, "%")
    return round(v, 6), day, f"{v:.2f}{words} ({period})"


def rank_points(value, others, higher_better):
    """+1 in the top three of the majors, -1 in the bottom three; ties share the better result."""
    if len(others) < 6:
        return None
    flip = 1 if higher_better else -1
    better = sum(flip * o > flip * value for o in others)
    if better < 3:
        return 1
    return -1 if better >= len(others) - 3 else 0


def currency_macro(oecd, today):
    """{currency: [seven factors]}."""
    out = {c: [] for c in MAJORS}
    for fid in CURRENCY_MACRO:
        readings = {c: currency_reading(oecd, c, fid, today) for c in MAJORS}
        majors = [readings[c][0] for c in MAJORS if readings[c]]
        for c in MAJORS:
            name, r = MACRO_NAMES[fid], readings[c]
            if not r:
                out[c].append(missing(fid, name, 1, f"{name}: no recent figure for {c}", reading_source(c, fid)))
                continue
            points = rank_points(r[0], majors, fid != "growth.jobs")
            if points is None:
                out[c].append(missing(fid, name, 1, "Fewer than 6 majors to compare", reading_source(c, fid), r[1]))
                continue
            why = {1: "Among the strongest of the majors.", -1: "Among the weakest of the majors.",
                   0: "Middle of the majors."}[points]
            out[c].append(factor(fid, name, points, 1, r[2], r[1], reading_source(c, fid), why))
    return out


def yoy(rows):
    by_day = dict(rows)
    out = []
    for d, v in rows:
        then = by_day.get(f"{int(d[:4]) - 1}{d[4:]}")
        if then:
            out.append([d, round(100 * (v / then - 1), 3)])
    return out


def fred_series(data, sid, today, monthly):
    rows = (data.get("fred") or {}).get(sid)
    if not rows:
        return None
    last = date.fromisoformat(rows[-1][0])
    if monthly:  # FRED dates a month by its first day
        last = period_end(rows[-1][0][:7])
    return rows if (today - last).days <= LIMITS["fred_monthly" if monthly else "fred_daily"] else None


def direction_reading(data, area, fid, us, today):
    """(change, as_of, text, source) or None: latest against what came before."""
    name = MACRO_NAMES[fid]
    if fid in ("rates.y2", "rates.real10"):
        rows = fred_series(data, "DGS2" if fid == "rates.y2" else "DFII10", today, False)
        if not rows or len(rows) < 22:
            return None
        diff = rows[-1][1] - rows[-22][1]
        return diff, rows[-1][0], f"{rows[-1][1]:.2f}%, {diff:+.2f} points in a month", "FRED"
    if fid == "rates.dxy":
        series = data["prices"].get("DXY")
        closes = completed(series, today) if series is not None else []
        if len(closes) < 22 or age(closes.index[-1].date().isoformat(), today) > LIMITS["price"]:
            return None
        diff = float(100 * (closes.iloc[-1] / closes.iloc[-22] - 1))
        return diff, closes.index[-1].date().isoformat(), f"Dollar index {diff:+.1f}% in a month", "Yahoo Finance"
    rows, source = None, "FRED"
    if us and fid == "growth.jobs":
        rows = fred_series(data, "UNRATE", today, True)
    if us and fid == "rates.cpi":
        index = fred_series(data, "CPIAUCSL", today, True)
        rows = yoy(index) if index else None
    if rows:
        period = rows[-1][0][:7]
        rows = [[d[:7], v] for d, v in rows]
    else:
        measure = {"growth.gdp": "B1GQ_Q", "growth.jobs": "UNEMP", "rates.cpi": "CP", "rates.y10": "IRLT"}[fid]
        got = pick_series(data.get("oecd"), area, measure, today)
        if not got:
            return None
        rows, source = got[0], macro_source(area, measure)
        period = rows[-1][0]
    if len(rows) < 4:
        return None
    diff = rows[-1][1] - sum(v for _, v in rows[-4:-1]) / 3
    text = f"{name} {rows[-1][1]:.1f}% ({period}), {diff:+.2f} against the previous three"
    return diff, period_end(period).isoformat(), text, source


def direction_factors(data, table, area, today):
    out = []
    for fid, effect in table.items():
        name = MACRO_NAMES[fid]
        r = direction_reading(data, area, fid, area == "USD", today)
        if not r:
            out.append(missing(fid, name, 1, f"{name}: no recent figure"))
            continue
        diff, day, text, source = r
        move = sign(diff) if round(abs(diff), 6) >= THRESHOLD[fid] else 0
        points = move * effect
        why = "Little change." if not move else \
            f"{name} is {'up' if move > 0 else 'down'}, which usually {'helps' if points > 0 else 'hurts'} this market."
        out.append(factor(fid, name, points, 1, text, day, source, why))
    return out


# ---------------------------------------------------------------- geopolitical risk

def gpr_factor(rows, today):
    args = ("risk.gpr", "Geopolitical risk", 1)
    source = "Caldara & Iacoviello"
    if not rows or age(rows[-1][0], today) > LIMITS["gpr"]:
        return missing(*args, "No recent risk index", source, rows[-1][0] if rows else None)
    day, v = rows[-1]
    since = (date.fromisoformat(day) - timedelta(days=730)).isoformat()
    past = pd.Series([x for d, x in rows if d > since])
    points = 1 if v > past.quantile(0.7) else -1 if v < past.quantile(0.3) else 0
    return factor(*args[:2], points, 1, f"30-day average {v:.0f}", day, source,
                  {1: "Risk is high against the last two years: supports havens.",
                   -1: "Risk is low against the last two years.", 0: "Risk is ordinary."}[points])


# ---------------------------------------------------------------- everything together

def both_sources(base, quote):
    """A euro pair's macro figures come from two places; anything else keeps the base side's text."""
    if "Eurostat" not in base + quote:
        return base
    return ", ".join(dict.fromkeys(f"{base}, {quote}".split(", ")))


def pair_difference(base, quote, bf, qf):
    """One pair factor out of the same factor of two currencies."""
    fid, name, maximum = bf["id"], bf["name"], 2 * bf["max"]
    if bf["points"] is None or qf["points"] is None:
        side, f = (base, bf) if bf["points"] is None else (quote, qf)
        return missing(fid, name, maximum, f"{side}: {f['value']}", f["source"],
                       na=bf.get("na") or qf.get("na"))
    points = round(bf["points"] - qf["points"], 2) + 0.0
    why = "Neither side has the edge." if not points else f"This favours {base if points > 0 else quote}."
    return factor(fid, name, points, maximum, f"{base}: {bf['value']} | {quote}: {qf['value']}",
                  min(bf["as_of"], qf["as_of"]), both_sources(bf["source"], qf["source"]), why)


def score_all(data, settings, today):
    """Every instrument with its factors, score, label and coverage.

    data: prices {id: close series}, quotes, price_gaps, cot, oecd, fred, options, opt_hist, gpr, fng, retail
    (all optional except prices).
    """
    prices = data["prices"]
    contrarian = settings["options_contrarian"]
    cots = {i["id"]: cot_block((data.get("cot") or {}).get(i["cot"]), today) for i in INSTRUMENTS if i["cot"]}
    seasons = {i["id"]: season_table(prices.get(i["id"]), today) for i in INSTRUMENTS if i["symbol"]}
    own = {i["id"]: technicals(prices.get(i["id"]), today) + [seasonality(seasons[i["id"]], today, prices.get(i["id"]))]
           for i in INSTRUMENTS if i["symbol"]}
    macro = currency_macro(data.get("oecd"), today)
    pairs = [{**i, "factors": own[i["id"]]} for i in INSTRUMENTS if i["class"] == "fx"]

    def pairs_of(c):
        return [p for p in pairs if c in (p["base"], p["quote"])]

    def option(inst):
        etf = inst["etf"]
        return options_factor(etf, (data.get("options") or {}).get(etf), (data.get("opt_hist") or {}).get(etf),
                              today, contrarian)

    currency = {}
    for c in MAJORS:
        inst, block = BY_ID[c], cots.get(c)
        currency[c] = (average_factors(pairs_of(c), c)
                       + positioning(block, today, f"No CFTC report for {c}", na=not inst["cot"])
                       + [retail_factor(inst, block, data, today), option(inst)] + macro[c])

    results = []
    for inst in INSTRUMENTS:
        iid, kind, block, season = inst["id"], inst["class"], cots.get(inst["id"]), seasons.get(inst["id"])
        if kind == "currency":
            factors = currency[iid]
            season = average_season([(p, seasons[p["id"]]) for p in pairs_of(iid)], iid)
        elif kind == "fx":
            base, quote = currency[inst["base"]], currency[inst["quote"]]
            diff = {b["id"]: pair_difference(inst["base"], inst["quote"], b, q) for b, q in zip(base, quote)
                    if b["cat"] not in ("technical", "seasonality")}
            direct = retail_factor(inst, None, data, today)
            if direct:
                diff["retail.crowd"] = direct
            factors = own[iid] + list(diff.values())
        else:
            factors = own[iid][:]
            if kind == "dollar":
                factors += [f for f in currency["USD"] if f["cat"] not in ("technical", "seasonality", "retail")]
            else:
                factors += positioning(block, today, "No CFTC report for this market", na=not inst["cot"])
                factors += [retail_factor(inst, block, data, today), option(inst)]
                if kind == "index":
                    table = US_INDEX if inst["area"] == "USD" else OTHER_INDEX
                else:
                    table = {"XAUUSD": PRECIOUS, "XAGUSD": PRECIOUS, "BTCUSD": CRYPTO, "ETHUSD": CRYPTO,
                             "US10Y": TREASURY}.get(iid, COMMODITY)
                factors += direction_factors(data, table, inst["area"] or "USD", today)
                if iid in ("XAUUSD", "XAGUSD"):
                    factors.append(gpr_factor(data.get("gpr"), today))
        score, coverage = combine(factors, settings["weights"])
        out = {"id": iid, "name": inst["name"], "class": kind, "tv": inst["tv"],
               "price": price_block(prices.get(iid), today, (data.get("quotes") or {}).get(iid),
                                    iid in data.get("price_gaps", ())), "factors": factors, "score": score,
               "label": label(score, settings["thresholds"]), "coverage": round(coverage, 3),
               "cot": block, "options": None, "season": season}
        if kind == "fx":
            out.update(base=inst["base"], quote=inst["quote"])
        if (inst["symbol"] or "").endswith("=F"):
            out["futures"] = True  # the page says that rollovers distort these prices
        summary = (data.get("options") or {}).get(inst["etf"])
        if summary:
            out["options"] = {"etf": inst["etf"], **summary}
        results.append(out)
    return results
