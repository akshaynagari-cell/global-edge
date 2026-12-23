"""Does a call come true? Built on every run from the stored daily scores and today's price download.

A call is a market turning Buy or Sell. It is entered at the first close strictly after the day of the score
and judged 5, 10 and 20 sessions later. Only completed closes are used; nothing is back-filled.
"""
import hashlib
import json
from bisect import bisect_left, bisect_right
from datetime import date, timedelta
from statistics import mean, stdev

from . import scoring
from .instruments import BY_ID, PRICE_SYMBOLS

HORIZONS = (5, 10, 20)
ENOUGH = 30
# joined futures contracts jump at each switch, so these are measured on a fund instead
FUNDS = {"XAUUSD": "GLD", "XAGUSD": "SLV", "COPPER": "CPER", "PLATINUM": "PPLT", "PALLADIUM": "PALL",
         "USOIL": "USO", "UKOIL": "BNO", "NATGAS": "UNG", "US10Y": "TLT"}
FIXED_HOLIDAYS = ((12, 25), (1, 1))  # no market but crypto has a session then, except Tokyo on 25 December


def holidays(iid):
    return ((1, 1),) if iid == "JP225" else FIXED_HOLIDAYS


def fingerprint(settings):
    """Changes when anything that decides a call changes."""
    what = [scoring.RULES, settings["weights"], settings["thresholds"], settings["low_data_coverage"],
            settings["options_contrarian"]]
    return hashlib.sha1(json.dumps(what, sort_keys=True).encode()).hexdigest()[:8]


def load(raw):
    """The extra parts of state/history.json. The first version of the file has none; bad entries are dropped."""
    out = {"coverage": {}, "rules": {}, "start": None}
    for key, good in (("coverage", lambda v: isinstance(v, dict) and all(isinstance(x, (int, float))
                                                                         for x in v.values())),
                      ("rules", lambda v: isinstance(v, list) and len(v) == 4 and isinstance(v[0], str)
                       and all(isinstance(x, (int, float)) for x in v[1:]))):
        part = raw.get(key)
        out[key] = {d: v for d, v in part.items() if good(v)} if isinstance(part, dict) else {}
    try:
        out["start"] = date.fromisoformat(raw.get("start")).isoformat()
    except (TypeError, ValueError):
        pass
    return out


def note_day(extra, today, instruments, settings, days):
    """Adds today's coverage and rules to `extra` and drops what is older than the scores kept."""
    extra.setdefault("coverage", {})[today.isoformat()] = {i["id"]: i["coverage"] for i in instruments
                                                          if i["score"] is not None}
    t = settings["thresholds"]
    extra.setdefault("rules", {})[today.isoformat()] = [fingerprint(settings), t["buy"], t["sell"],
                                                        settings["low_data_coverage"]]
    for key in ("coverage", "rules"):
        extra[key] = {d: v for d, v in extra[key].items() if d in days}
    extra["start"] = extra.get("start") or min(days)


def calls(history, extra, settings):
    """([{id, side 1|-1, day, era}], [first day of each rules era])."""
    days, rules = sorted(history), extra["rules"]
    now = [fingerprint(settings), settings["thresholds"]["buy"], settings["thresholds"]["sell"],
           settings["low_data_coverage"]]
    known, filled = now, {}
    for d in reversed(days):  # a day from before rules were stored belongs with the next one that has them
        known = filled[d] = rules.get(d, known)
    out, side, eras, last = [], {}, [], None
    # once old days have been dropped, the oldest one left only says where each market stood
    baseline = days[0] if days and days[0] > (extra.get("start") or days[0]) else None
    for d in days:
        fp, buy, sell, low = filled[d]
        if fp != last:
            eras.append(d)
            last = fp
        for iid, score in history[d].items():
            if iid not in PRICE_SYMBOLS or extra["coverage"].get(d, {}).get(iid, 1) < low:
                continue  # low data: neither makes nor ends a call
            new = 1 if score >= buy else -1 if score <= sell else 0
            if new and new != side.get(iid) and (baseline is None or iid in side):
                out.append({"id": iid, "side": new, "day": d, "era": len(eras) - 1})
            side[iid] = new
    return out, eras


class Closes:
    """One market's completed closes. A session listed without a close still counts as a session."""

    def __init__(self, series, today):
        series = series[series.index < today.isoformat()]
        self.sessions = [d.date() for d in series.index]
        good = series.dropna()
        self.days, self.v = [d.date() for d in good.index], [float(x) for x in good.values]

    def entry(self, day):
        k = bisect_right(self.days, day)
        return k if k < len(self.days) else None

    def after(self, k, sessions):
        at = bisect_left(self.sessions, self.days[k]) + sessions
        if at >= len(self.sessions):
            return None
        j = bisect_left(self.days, self.sessions[at])
        return j if j < len(self.days) else None

    def usual(self, k):
        """Standard deviation of the daily moves over the 20 sessions before entry, or None."""
        v = self.v[max(0, k - 21):k]
        return (stdev(b / a - 1 for a, b in zip(v, v[1:])) or None) if len(v) == 21 else None


def pool(markets, day, end):
    """Every market's move over the same days, in typical days, as if bought."""
    out = []
    for m in markets:
        k, j = m.entry(day), bisect_right(m.days, end) - 1
        if k is not None and j > k and (usual := m.usual(k)):
            out.append((m.v[j] / m.v[k] - 1) / usual)
    return out


def due(iid, day, entry, today):
    """Earliest day a run can show the 5-session result (exchange holidays can push it later)."""
    crypto = BY_ID[iid]["class"] == "crypto"
    left, d = HORIZONS[0] + (0 if entry else 1), entry or day
    while left:
        d += timedelta(days=1)
        if crypto or (d.weekday() < 5 and (d.month, d.day) not in holidays(iid)):
            left -= 1
    return max(d + timedelta(days=1), today)


def record(history, extra, settings, prices, funds, today):
    """The `track` block of data.json."""
    markets = {}
    for iid in PRICE_SYMBOLS:
        series = funds.get(FUNDS[iid]) if iid in FUNDS else prices.get(iid)
        if series is not None:
            markets[iid] = Closes(series, today)
    made, eras = calls(history, extra, settings)
    stats, pools, open_calls, done, dues = {}, {}, [], [], []
    for c in made:
        m, day = markets.get(c["id"]), date.fromisoformat(c["day"])
        k = m.entry(day) if m else None
        usual = m.usual(k) if k is not None else None
        res = []
        for h in HORIZONS:
            j = m.after(k, h) if usual else None
            if j is None:
                res.append(None)
                continue
            move = c["side"] * (m.v[j] / m.v[k] - 1)
            res.append([round(100 * move, 2), round(move / usual, 2)])
            key = (day, m.days[j])
            if key not in pools:
                pools[key] = pool(markets.values(), *key)
            same = [c["side"] * u for u in pools[key]]
            if same:
                stats.setdefault((c["era"], c["side"], h), []).append(
                    (move > 0, move / usual, mean(u > 0 for u in same), mean(same)))
        row = {"id": c["id"], "side": c["side"], "day": c["day"],
               "entry": m.days[k].isoformat() if k is not None else None, "res": res}
        if res[-1] is not None:
            done.append(row)
            continue
        if res[0] is None and m:
            dues.append(due(c["id"], day, m.days[k] if k is not None else None, today))
        row["n"], row["so_far"] = 0, None
        if usual:
            move = c["side"] * (m.v[-1] / m.v[k] - 1)
            row["n"] = len(m.sessions) - 1 - bisect_left(m.sessions, m.days[k])
            row["so_far"] = [round(100 * move, 2), round(move / usual, 2)]
        open_calls.append(row)

    def summary(era, side, h):
        got = stats.get((era, side, h), [])
        out = {"h": h, "n": len(got), "right": None, "avg": None, "all_right": None, "all_avg": None}
        if len(got) >= ENOUGH:
            right, units, all_right, all_units = (mean(x) for x in zip(*got))
            out.update(right=round(100 * right), avg=round(units, 2), all_right=round(100 * all_right),
                       all_avg=round(all_units, 2))
        return out

    newest = lambda rows: sorted(rows, key=lambda r: (r["day"], r["id"]), reverse=True)
    return {"since": min(history, default=None), "days": len(history), "enough": ENOUGH,
            "first_due": min(dues).isoformat() if dues else None,
            "sets": [{"from": first, "buy": [summary(n, 1, h) for h in HORIZONS],
                      "sell": [summary(n, -1, h) for h in HORIZONS]} for n, first in reversed(list(enumerate(eras)))],
            "open": newest(open_calls)[:100], "open_total": len(open_calls),
            "done": newest(done)[:50], "done_total": len(done), "funds": FUNDS}
