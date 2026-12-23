"""python -m collector.run : collect, score, write site/data.json and update state/."""
import json
import logging
import math
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import scoring, sources, track
from .instruments import BY_ID, ETFS, INSTRUMENTS, MAJORS, PRICE_SYMBOLS
from .scoring import DEFAULTS, LIMITS, age, period_end

log = logging.getLogger("collector")
ROOT = Path(__file__).resolve().parent.parent
HISTORY_DAYS = 400
RUN_BUDGET = 300  # seconds; after this no new HTTP call starts

MACRO_ROWS = [("gdp", "GDP growth", "% y/y", "high", "B1GQ_Q"), ("retail_sales", "Retail sales", "% y/y", "high", "TOVM"),
              ("unemployment", "Unemployment", "%", "low", "UNEMP"), ("cpi", "CPI inflation", "% y/y", "high", "CP"),
              ("short_rate", "Overnight rate", "%", "high", "IRSTCI"), ("real_rate", "Real overnight rate", "%", "high", None),
              ("rate_3m", "3-month rate", "%", "none", "IR3TIB"), ("y10", "10-year yield", "%", "none", "IRLT")]
US_SERIES = [("DGS2", "US 2-year yield", "%", None), ("DGS10", "US 10-year yield", "%", None),
             ("DFII10", "US 10-year real yield", "%", None), ("T10YIE", "10-year breakeven inflation", "%", None),
             ("T10Y2Y", "10-year minus 2-year", "pts", None), ("PPIFIS", "Producer prices", "% y/y", "yoy"),
             ("CPIAUCSL", "CPI", "% y/y", "yoy"), ("CPILFESL", "Core CPI", "% y/y", "yoy"),
             ("PCEPILFE", "Core PCE", "% y/y", "yoy"), ("PAYEMS", "Payrolls change", "thousand", "diff"),
             ("UNRATE", "US unemployment", "%", None)]


# ---------------------------------------------------------------- settings

def _number(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and -1e12 < x < 1e12  # false for NaN too


def load_settings(path):
    """config/settings.json over the defaults. A bad value is warned about and replaced, never fatal."""
    out = json.loads(json.dumps(DEFAULTS))
    try:
        user = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        if not isinstance(user, dict):
            raise ValueError
    except (OSError, ValueError, RecursionError):
        log.warning("settings file is missing or is not valid JSON: using defaults")
        return out

    def bad(what):
        log.warning("settings: bad value for %s, using the default", what)

    for key in user:
        if key not in out and not key.startswith("_"):
            bad(f"{key} (unknown name)")
    for group in ("weights", "thresholds"):
        given = user.get(group, {})
        if not isinstance(given, dict):
            bad(group)
            continue
        for key, value in given.items():
            if key in out[group] and _number(value) and abs(value) <= 1000 and (group != "weights" or value >= 0):
                out[group][key] = value
            elif not key.startswith("_"):
                bad(f"{group}.{key}")
    if not any(out["weights"].values()):
        bad("weights (all zero)")
        out["weights"] = dict(DEFAULTS["weights"])
    t = out["thresholds"]
    if not t["strong_buy"] > t["buy"] > t["sell"] > t["strong_sell"]:
        bad("thresholds (must be strong_buy > buy > sell > strong_sell)")
        out["thresholds"] = dict(DEFAULTS["thresholds"])
    low = user.get("low_data_coverage", out["low_data_coverage"])
    if _number(low) and 0 <= low <= 1:
        out["low_data_coverage"] = low
    else:
        bad("low_data_coverage")
    flip = user.get("options_contrarian", False)
    if isinstance(flip, bool):
        out["options_contrarian"] = flip
    else:
        bad("options_contrarian")
    hidden = user.get("hidden", [])
    if isinstance(hidden, list):
        out["hidden"] = [h for h in hidden if isinstance(h, str) and h in BY_ID]
        if len(out["hidden"]) != len(hidden):
            bad("hidden (unknown ids dropped)")
    else:
        bad("hidden")
    return out


# ---------------------------------------------------------------- state checks (raise = treat as empty)

def _series(rows, width):
    for r in rows:
        date.fromisoformat(r[0])
        if len(r) != width or not all(_number(v) for v in r[1:]):
            raise ValueError
    return rows


def _check_cot(d):
    return {k: _series(v, 5) for k, v in d.items()}


def _check_fred(d):
    return {k: _series(v, 2) for k, v in d.items() if v}


def _check_oecd(d):
    for measures in d.values():
        for freqs in measures.values():
            for rows in freqs.values():
                for period, v in rows:
                    period_end(period)
                    if not _number(v):
                        raise ValueError
    return d


def _check_options(d):
    for s in d.values():
        date.fromisoformat(s["as_of"])
        if not (_number(s["call_oi"]) and _number(s["put_oi"]) and (s["pc_oi"] is None or _number(s["pc_oi"]))):
            raise ValueError
        s["thin"], s["pc_vol"], s["call_wall"], s["put_wall"], s["spot"]
    return d


def _check_opt_history(d):
    """Entry by entry: one bad one must not throw away the days already collected."""
    out = {}
    for etf, days in d.items():
        for day, v in days.items() if isinstance(days, dict) else [("", None)]:
            try:
                date.fromisoformat(day)
                good = _number(v)
            except ValueError:
                good = False
            if good:
                out.setdefault(etf, {})[day] = v
            else:
                log.warning("state options.json: bad put/call history entry for %s dropped", etf)
    return out


def _check_calendar(rows):
    for r in rows:
        datetime.fromisoformat(r["t"]).utcoffset().total_seconds()
        r["ccy"], r["title"], r["impact"], r["forecast"], r["previous"]
    return rows


def _check_history(d):
    return {day: {k: v for k, v in scores.items() if _number(v)} for day, scores in d.items()
            if date.fromisoformat(day) and isinstance(scores, dict)}


def _check_long(d):
    date.fromisoformat(d["as_of"])
    if not all(_number(v) for v in d["long"].values()):
        raise ValueError
    return d


def stored(state, filename, key, check, empty):
    raw = sources.load_json(state / filename).get(key)
    if raw is None:
        return empty
    try:
        return check(raw)
    except (ValueError, TypeError, KeyError, AttributeError, IndexError):
        log.warning("state %s has unexpected contents: treated as empty", filename)
        return empty


def attempt(name, fetch):
    """The source's result, or None. Only our own messages and error types are logged, never a URL."""
    try:
        return fetch()
    except Exception as e:  # one bad source must not stop the run
        sources.WHY[name] = sources.reason(e)
        log.warning("%s failed: %s", name, sources.WHY[name])
    return None


def source_entry(sid, name, url, fresh, newest, limit, today, note="", lacks=""):
    """ok: fetched now. partial: fetched, but lacks something the scores expect (`lacks` says what).
    stale: stored copy, or nothing newer than the limit. failed: nothing usable."""
    if newest is None:
        status = "failed"
    else:
        old = age(newest, today) > limit
        status = ("stale" if old else "ok") if fresh else ("failed" if old else "stale")
        if old:
            note = (note + " Newest data is older than the limit, so it is not scored.").strip()
        elif not fresh and not note:
            note = "Fetch failed; using the last good copy."
    if lacks and status != "failed":
        note = f"{note} {lacks}".strip()
        status = "partial" if status == "ok" else status
    return {"id": sid, "name": name, "url": url, "status": status, "as_of": newest, "note": note}


def gaps(data, today):
    """{source id: "No ... for ..."}: what the scores expect and do not have inside the freshness limits."""
    def names(ids):
        return ", ".join(BY_ID[i]["name"] for i in ids)

    out = {}

    def lack(sid, what, who):
        if who:
            out[sid] = f"{out.get(sid, '')} No {what} for {who}.".strip()

    prices = data.get("prices") or {}
    lack("prices", "close for the last session", names(i for i in PRICE_SYMBOLS if i in data.get("price_gaps", ())))
    lack("prices", "recent price", names(
        i for i in PRICE_SYMBOLS
        if i not in prices or age(prices[i].index[-1].date().isoformat(), today) > LIMITS["price"]))
    cot, owner = data.get("cot") or {}, {}
    for i in INSTRUMENTS:
        if i["cot"]:
            owner.setdefault(i["cot"], i["id"])
    lack("cot", "recent report", names(
        i for code, i in owner.items() if not cot.get(code) or age(cot[code][-1][0], today) > LIMITS["cot"]))
    for fid in scoring.CURRENCY_MACRO:
        without = {}
        for c in MAJORS:
            if (c, fid) == ("AUD", "growth.retail_sales"):
                continue  # OECD's series ended in 2025: not scored, shown as missing on AUD, but nothing is broken
            if not scoring.currency_reading(data.get("oecd"), c, fid, today):
                sid = scoring.macro_source(c, scoring.MEASURES[fid]).lower()
                if fid == "rates.real_rate" and (c, "CP") in scoring.EUROSTAT \
                        and not scoring.pick_series(data.get("oecd"), c, "CP", today):
                    sid = "eurostat"
                without.setdefault(sid, []).append(c)
        name = scoring.MACRO_NAMES[fid]
        for sid, who in without.items():
            lack(sid, f"{name if name.startswith('GDP') else name.lower()} figure", ", ".join(who))
    lack("fred", "recent figure", ", ".join(
        name for sid, name, _, _ in US_SERIES
        if not scoring.fred_series(data, sid, today, sid in sources.FRED_MONTHLY)))
    options = data.get("options") or {}
    lack("options", "recent option data", ", ".join(
        etf for etf in ETFS if etf not in options or age(options[etf]["as_of"], today) > LIMITS["options"]))
    return out


def newest_of(days):
    return max(days, default=None)


# ---------------------------------------------------------------- collect

# calls that fill what the main OECD call lacks: (source id, log name, fetch, what it supplies)
EXTRA_MACRO = [("oecd", "oecd cpi", sources.fetch_oecd_cpi, [("JPY", "CP"), ("CHF", "CP")]),
               ("eurostat", "eurostat cpi", sources.fetch_eurostat_cpi, [("EUR", "CP")]),
               ("eurostat", "eurostat unemployment", sources.fetch_eurostat_unemp, [("EUR", "UNEMP")])]


MEASURE_NAMES = {"B1GQ_Q": "GDP", "TOVM": "retail sales", "UNEMP": "unemployment", "CP": "inflation",
                 "IR3TIB": "3-month rate", "IRSTCI": "overnight rate", "IRLT": "10-year yield"}


def macro(state, today):
    """(macro readings, {source id: [what came from the stored copy]}, whether anything new arrived)."""
    old = stored(state, "oecd.json", "data", _check_oecd, {})
    main_call = attempt("oecd", lambda: sources.fetch_oecd(today)) or {}
    out, used, fetched_any = {}, {}, bool(main_call)

    def newest(freqs):
        return max((period_end(rows[-1][0]) for rows in freqs.values() if rows), default=date.min)

    def merge(sid, new, supplies):
        for area, measure in supplies:
            fresh, last = new.get(area, {}).get(measure), old.get(area, {}).get(measure)
            # the stored rows stay when the call failed, or came back with less than we had
            if last and (not fresh or newest(last) > newest(fresh)):
                out.setdefault(area, {})[measure] = last
                if not new or scoring.pick_series(out, area, measure, today):  # rows too old to use don't count
                    used.setdefault(sid, []).append(f"{area} {MEASURE_NAMES[measure]}")
            elif fresh:
                out.setdefault(area, {})[measure] = fresh

    def pairs(d):
        return {(area, measure) for area in d for measure in d[area]}

    # what the extra calls supply is left to them: the main answer's copy of it is older
    extra = {p for *_, supplies in EXTRA_MACRO for p in supplies}
    merge("oecd", main_call, (pairs(main_call) | pairs(old)) - extra)
    for sid, name, fetch, supplies in EXTRA_MACRO:
        new = attempt(name, lambda: fetch(today)) or {}
        fetched_any = fetched_any or bool(new)
        merge(sid, new, supplies)
    return out, used, fetched_any


def fresh_price_count(prices, today):
    return sum(1 for i in PRICE_SYMBOLS
               if i in prices and age(prices[i].index[-1].date().isoformat(), today) <= LIMITS["price"])


def collect(state, today, env):
    """Returns (data for scoring, source list, state files to write), or None if prices are too poor."""
    sources.WHY.clear()
    bars = attempt("prices", lambda: sources.download_prices(today, sorted(set(track.FUNDS.values())))) or {}
    # the track record's funds: kept apart so that they can never affect the prices or their status
    funds = {k: bars.pop(k) for k in set(track.FUNDS.values()) if k in bars}
    found = attempt("quotes", lambda: sources.fetch_quotes(bars)) or {}
    prices, quotes, price_gaps, lost = {}, {}, [], []
    for k, s in bars.items():
        crypto = BY_ID.get(k, {}).get("class") == "crypto"
        s = s[(s.index <= today.isoformat()) & (crypto | (s.index.day_of_week < 5))]
        if s.notna().any():
            prices[k], quotes[k], unknown = sources.settle(s, found.get(k), today, crypto, track.holidays(k))
            price_gaps += [k] if unknown else []
            if k in BY_ID and sources.lost_closes(s, prices[k], quotes[k], today, crypto,
                                                       track.holidays(k)):
                lost.append(BY_ID[k]["name"])
    have = fresh_price_count(prices, today)
    if have * 2 < len(PRICE_SYMBOLS):
        log.error("prices for only %d of %d instruments: nothing written, the last page stays live",
                  have, len(PRICE_SYMBOLS))
        return None
    data, listing, files = {"prices": prices, "quotes": quotes, "price_gaps": price_gaps, "funds": funds}, [], {}
    now = today.isoformat()

    def save(filename, **content):
        files[filename] = json.dumps(content, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"

    def add(sid, *args, kept="", **kw):
        lacks = f"{gaps(data, today).get(sid, '')} {kept}".strip()
        entry = source_entry(sid, *args, today=today, lacks=lacks, **kw)
        why = ", ".join(f"{k}: {v}" for k, v in sources.WHY.items() if k.split()[0] == sid)
        if why:
            entry["note"] = f"{entry['note']} Error ({why}).".strip()
        listing.append(entry)

    add("prices", "Prices (Yahoo Finance)", "https://finance.yahoo.com", True,
        newest_of(s.index[-1].date().isoformat() for s in prices.values()), LIMITS["price"],
        note=" ".join(filter(None, (
            f"No live quote for {n} markets: their daily closes are used."
            if (n := sum(q is None for q in quotes.values())) else "",
            f"A recent session has no close and cannot be filled for {', '.join(lost)}." if lost else ""))))

    def simple(name, filename, check, fetch):
        """A source kept as one block: the new one, else the stored one."""
        old = stored(state, filename, "data", check, None)
        new = attempt(name, fetch)
        if new is not None:
            save(filename, data=new)
        return (new if new is not None else old), new is not None

    data["cot"], ok = simple("cot", "cot.json", _check_cot, lambda: sources.fetch_cot(today))
    add("cot", "CFTC positioning", "https://publicreporting.cftc.gov", ok,
        newest_of(rows[-1][0] for rows in (data["cot"] or {}).values() if rows), LIMITS["cot"])

    data["oecd"], stored_used, fetched_any = macro(state, today)
    if fetched_any:
        save("oecd.json", data=data["oecd"])
    for sid, name, url, limit in (
            ("oecd", "OECD economic data", "https://data-explorer.oecd.org", LIMITS["Q"]),
            ("eurostat", "Eurostat", "https://ec.europa.eu/eurostat", LIMITS["M"])):
        failed_call = any(k.split()[0] == sid for k in sources.WHY)
        kept = ", ".join(sorted(stored_used.get(sid, [])))
        add(sid, name, url, not (kept and failed_call),
            newest_of(period_end(rows[-1][0]).isoformat()
                      for area, m in data["oecd"].items() for measure, f in m.items() for rows in f.values()
                      if rows and scoring.macro_source(area, measure).lower() == sid), limit,
            kept=f"Not in the latest answer, so the stored figures are used: {kept}." if kept and not failed_call else "")

    old = stored(state, "fred.json", "data", _check_fred, {})
    new, failed = attempt("fred", lambda: sources.fetch_fred(today)) or ({}, sources.FRED_DAILY + sources.FRED_MONTHLY)
    data["fred"] = {**old, **new}
    if new:
        save("fred.json", data=data["fred"])
    add("fred", "FRED (US data)", "https://fred.stlouisfed.org", not any(s in old for s in failed),
        newest_of(data["fred"][s][-1][0] for s in sources.FRED_DAILY if s in data["fred"]), LIMITS["fred_daily"],
        note=f"Failed: {', '.join(failed)}." if failed else "")

    latest = stored(state, "options.json", "latest", _check_options, {})
    opt_hist = stored(state, "options.json", "history", _check_opt_history, {})
    new, failed = attempt("options", lambda: sources.fetch_options(today, latest)) or ({}, ETFS)
    latest.update(new)
    for etf, summary in new.items():
        if not summary["thin"] and summary["pc_oi"] is not None:
            opt_hist.setdefault(etf, {})[now] = summary["pc_oi"]
    cutoff = (today - timedelta(days=HISTORY_DAYS)).isoformat()
    opt_hist = {k: {d: v for d, v in h.items() if d >= cutoff} for k, h in opt_hist.items()}
    save("options.json", latest=latest, history=opt_hist)
    data["options"], data["opt_hist"] = latest, opt_hist
    add("options", "Option chains (Yahoo Finance)", "https://finance.yahoo.com",
        not any(etf in latest for etf in failed),
        newest_of(s["as_of"] for s in latest.values()), LIMITS["options"],
        note=f"Failed: {', '.join(failed)}." if failed else "")

    archive = stored(state, "calendar.json", "rows", _check_calendar, [])
    fetched = sources.load_json(state / "calendar.json").get("fetched")
    new = attempt("calendar", sources.fetch_calendar)
    if new:
        fetched = now
        first, last = datetime.fromisoformat(new[0]["t"]), datetime.fromisoformat(new[-1]["t"])
        cutoff = (today - timedelta(days=HISTORY_DAYS)).isoformat()
        archive = [r for r in archive
                   if r["t"] >= cutoff and not first <= datetime.fromisoformat(r["t"]) <= last]
        archive += [r for r in new if r["impact"] in ("High", "Medium")]
        archive.sort(key=lambda r: (datetime.fromisoformat(r["t"]), r["ccy"], r["title"]))
        save("calendar.json", rows=archive, fetched=fetched)
        data["calendar"] = [r for r in new if r["impact"] != "Low"]
    else:
        sunday = (today - timedelta(days=(today.weekday() + 1) % 7)).isoformat()
        data["calendar"] = [r for r in archive if r["t"][:10] >= sunday]
    try:
        date.fromisoformat(fetched)
    except (TypeError, ValueError):
        fetched = None
    add("calendar", "Economic calendar (Forex Factory)", "https://www.forexfactory.com/calendar", bool(new),
        fetched if data["calendar"] else None, 7)

    data["gpr"], ok = simple("gpr", "gpr.json", lambda d: _series(d, 2), sources.fetch_gpr)
    add("gpr", "Geopolitical risk (Caldara & Iacoviello, CC BY)", "https://www.matteoiacoviello.com/gpr.htm", ok,
        data["gpr"][-1][0] if data["gpr"] else None, LIMITS["gpr"])

    data["fng"], ok = simple("fng", "fng.json", lambda d: _series(d, 2), sources.fetch_fng)
    add("fng", "Crypto fear & greed (alternative.me)", "https://alternative.me/crypto/fear-and-greed-index/", ok,
        data["fng"][-1][0] if data["fng"] else None, LIMITS["fng"])

    email, password = env.get("MYFXBOOK_EMAIL"), env.get("MYFXBOOK_PASSWORD")
    url = "https://www.myfxbook.com/community/outlook"
    if email and password:
        old = stored(state, "myfxbook.json", "data", _check_long, None)
        new = attempt("myfxbook", lambda: {"as_of": now, "long": sources.fetch_myfxbook(email, password)})
        if new:
            save("myfxbook.json", data=new)
        data["retail"] = new or old
        add("myfxbook", "Myfxbook outlook", url, bool(new),
            data["retail"]["as_of"] if data["retail"] else None, LIMITS["myfxbook"])
    else:
        listing.append({"id": "myfxbook", "name": "Myfxbook outlook", "url": url, "status": "off", "as_of": None,
                        "note": "No login set. Small-trader futures positions are used instead."})
    return data, listing, files


# ---------------------------------------------------------------- data.json

def macro_table(oecd, today):
    rows = []
    for rid, name, unit, better, measure in MACRO_ROWS:
        cells = {}
        for area in MAJORS:
            cells[area] = None
            got = scoring.pick_series(oecd, area, measure or "IRSTCI", today)
            if not got:
                continue
            series = got[0]
            period, v = series[-1]
            prev = series[-2][1] if len(series) > 1 else None
            if rid == "real_rate":
                cpi = scoring.pick_series(oecd, area, "CP", today)
                if not cpi:
                    continue
                by = cpi[0]
                v, prev = v - by[-1][1], None if prev is None or len(by) < 2 else prev - by[-2][1]
            cells[area] = {"v": round(v, 2), "prev": None if prev is None else round(prev, 2), "period": period}
        rows.append({"id": rid, "name": name, "unit": unit, "better": better, "cells": cells})
    return {"areas": MAJORS, "rows": rows}


def us_series(fred):
    out = []
    for sid, name, unit, how in US_SERIES:
        rows = (fred or {}).get(sid) or []
        if how == "yoy":
            rows = scoring.yoy(rows)
        elif how == "diff":
            rows = [[d, v - rows[i][1]] for i, (d, v) in enumerate(rows[1:])]
        rows = [[d, round(v, 3)] for d, v in rows][-(24 if rows and sid in sources.FRED_MONTHLY else 260):]
        out.append({"id": sid, "name": name, "unit": unit, "last": rows[-1][1] if rows else None,
                    "prev": rows[-2][1] if len(rows) > 1 else None, "as_of": rows[-1][0] if rows else None,
                    "hist": rows})
    return out


def gauges(data, today):
    def one(day, value, limit):
        return {"v": round(float(value), 2), "as_of": day} if age(day, today) <= limit else None

    vix = data["prices"].get("VIX")
    fng, gpr = data.get("fng"), data.get("gpr")
    return {"vix": one(vix.index[-1].date().isoformat(), vix.iloc[-1], LIMITS["price"]) if vix is not None else None,
            "crypto_fng": one(*fng[-1], LIMITS["fng"]) if fng else None,
            "gpr": one(*gpr[-1], LIMITS["gpr"]) if gpr else None}


def build(data, listing, settings, today, history, generated, sample=False, extra=None):
    """(data.json contents, history including today). history: {date: {id: score}}.
    extra: track.load()'s coverage, rules and start date, brought up to date in place."""
    instruments = scoring.score_all(data, settings, today)
    cutoff = (today - timedelta(days=HISTORY_DAYS)).isoformat()
    history = {d: v for d, v in history.items() if cutoff < d}
    history[today.isoformat()] = {i["id"]: i["score"] for i in instruments if i["score"] is not None}
    days = sorted(d for d in history if d <= today.isoformat())
    extra = track.load({}) if extra is None else extra
    track.note_day(extra, today, instruments, settings, days)
    out = {
        "sample": sample, "generated": generated, "version": 1, "settings": settings,
        "categories": [{"id": i, "name": n, "about": a} for i, n, a in scoring.CATEGORIES],
        "sources": listing, "instruments": instruments,
        "macro": macro_table(data.get("oecd"), today),
        "us": {"series": us_series(data.get("fred"))},
        "calendar": data.get("calendar") or [],
        "gauges": gauges(data, today),
        "track": track.record({d: history[d] for d in days}, extra, settings, data["prices"], data.get("funds") or {},
                              today),
        "history": {"dates": days, "scores": {i["id"]: [history[d].get(i["id"]) for d in days] for i in INSTRUMENTS}},
    }
    return out, history


def to_json(value):
    """Compact JSON with NaN and infinity turned into null."""
    def clean(x):
        if isinstance(x, dict):
            return {k: clean(v) for k, v in x.items()}
        if isinstance(x, (list, tuple)):
            return [clean(v) for v in x]
        if isinstance(x, float):
            return float(x) if math.isfinite(x) else None
        return x

    return json.dumps(clean(value), allow_nan=False, separators=(",", ":"))


def main(root=ROOT, env=os.environ, now=None):
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    started = time.monotonic()
    sources.DEADLINE[0] = started + RUN_BUDGET
    now = now or datetime.now(timezone.utc)
    today, state = now.date(), Path(root) / "state"
    settings = load_settings(Path(root) / "config" / "settings.json")
    got = collect(state, today, env)
    if got is None:
        return 1
    data, listing, files = got
    history = stored(state, "history.json", "scores", _check_history, {})
    extra = track.load(sources.load_json(state / "history.json"))
    out, history = build(data, listing, settings, today, history, now.strftime("%Y-%m-%dT%H:%M:%SZ"), extra=extra)
    text = to_json(out)
    files["history.json"] = to_json({"scores": history, **extra}) + "\n"
    sources.write_text(Path(root) / "site" / "data.json", text)
    for filename, content in files.items():
        sources.write_text(state / filename, content)
    for s in listing:
        log.info("%-9s %-6s %s %s", s["id"], s["status"], s["as_of"] or "-", s["note"])
    log.info("wrote site/data.json (%d KB) in %.0f s", len(text) // 1024, time.monotonic() - started)
    return 0


if __name__ == "__main__":
    sys.exit(main())
