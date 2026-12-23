"""Scores worked out by hand, pair arithmetic and freshness limits."""
import json
from datetime import timedelta

import numpy as np
import pandas as pd

from collector import run, sample, scoring
from collector.instruments import ETFS
from collector.scoring import DEFAULTS

from .fakes import TODAY

DAYS = pd.bdate_range(end=pd.Timestamp(TODAY), periods=2900)
MONTHS = ["2026-07", "2026-08", "2026-09", "2026-10"]


def trend(rate):
    return pd.Series(100 * np.exp(np.arange(len(DAYS)) * rate), index=DAYS)


def cot(long_then, long_now, small_now=50):
    """60 weekly reports of 100 contracts a side total; the newest one differs."""
    rows = [[str(TODAY - timedelta(days=8 + 7 * w)), long_then, 100 - long_then, 50, 50] for w in range(59, 0, -1)]
    return rows + [[str(TODAY - timedelta(days=8)), long_now, 100 - long_now, small_now, 100 - small_now]]


def opt(pc):
    return {"pc_oi": pc, "pc_vol": pc, "call_oi": 5000, "put_oi": int(5000 * pc), "call_wall": 1.0, "put_wall": 1.0,
            "spot": 1.0, "thin": False, "as_of": str(TODAY)}


def put_call_days(*etfs, n=20):
    """n earlier days that average 1.0: 0.5 today is unusually low, 1.5 unusually high."""
    return {e: {str(TODAY - timedelta(days=d)): 1.0 for d in range(1, n + 1)} for e in etfs}


def monthly(values):
    return {"M": [list(r) for r in zip(MONTHS, values)]}


def by_id(data):
    return {i["id"]: i for i in scoring.score_all(data, DEFAULTS, TODAY)}


def points(inst):
    return {f["id"]: f["points"] for f in inst["factors"]}


def test_currency_and_pair_by_hand():
    """EUR is first on everything; USD is last on the economy and fifth on price."""
    order = ["EUR", "GBP", "AUD", "NZD", "USD", "CAD", "CHF", "JPY"]
    value = {c: trend(0.0001 * (8 - n)) for n, c in enumerate(order)}
    prices = {p["id"]: value[p["base"]] / value[p["quote"]] for p in scoring.INSTRUMENTS if p["class"] == "fx"}
    oecd = {}
    for n, c in enumerate(["EUR", "GBP", "AUD", "NZD", "CAD", "CHF", "JPY", "USD"]):
        level = 8 - n
        oecd[c] = {"B1GQ_Q": {"Q": [["2026-Q3", level]]}, "TOVM": monthly([level] * 4), "CP": monthly([level] * 4),
                   "IRSTCI": monthly([3 * level] * 4), "UNEMP": monthly([5, 5, 5, 5 + 0.1 * n]),
                   "IRLT": monthly([3, 3, 3, 3 - 0.1 * n])}
    got = by_id({"prices": prices, "oecd": oecd, "cot": {"099741": cot(70, 70), "098662": cot(30, 30)},
                 "options": {"FXE": opt(0.5), "UUP": opt(1.5)}, "opt_hist": put_call_days("FXE", "UUP")})

    eur, usd, pair = got["EUR"], got["USD"], got["EURUSD"]
    assert points(eur) == {"technical.trend": 2, "technical.momentum": 1, "seasonality.month": 1,
                           "positioning.cot_net": 1, "positioning.cot_change": 0, "retail.crowd": 0, "options.pc": 1,
                           "growth.gdp": 1, "growth.retail_sales": 1, "growth.jobs": 1, "rates.cpi": 1,
                           "rates.short_rate": 1, "rates.real_rate": 1, "rates.y10_change": 1}
    # 10 * (25*1 + 20*.5 + 10*0 + 10*1 + 10*1 + 20*1 + 5*1) / 100
    assert (eur["score"], eur["label"], eur["coverage"]) == (8.0, "Strong Buy", 1.0)
    # USD gains on 3 pairs and loses on 4: trend -2/7, momentum and season -1/7
    assert [points(usd)[k] for k in ("technical.trend", "technical.momentum", "seasonality.month")] == \
        [-0.29, -0.14, -0.14]
    # 10 * (25*(-.43/3) - 20*.5 - 10 - 10 - 20 - 5*.14) / 100 = -5.43
    assert (usd["score"], usd["label"]) == (-5.4, "Strong Sell")

    for f in pair["factors"]:
        if f["cat"] not in ("technical", "seasonality"):
            assert f["points"] == points(eur)[f["id"]] - points(usd)[f["id"]], f["id"]
            assert f["max"] == 2 * next(x for x in eur["factors"] if x["id"] == f["id"])["max"]
    # 10 * (25 + 20*.5 + 0 + 10 + 10 + 20 + 5) / 100
    assert (pair["score"], pair["label"]) == (8.0, "Strong Buy")
    for c in ("EUR", "GBP", "USD"):
        assert got[c]["factors"][0]["value"].startswith("Average of 7 pairs"), c


def market_data():
    rising = trend(0.0005)
    macro = {"B1GQ_Q": {"Q": [["2025-Q4", 2], ["2026-Q1", 2], ["2026-Q2", 2], ["2026-Q3", 3]]},
             "UNEMP": monthly([4, 4, 4, 4.3]), "CP": monthly([2, 2, 2, 2.5]), "IRLT": monthly([7, 7, 7, 7.05])}
    months = [str(d.date()) for d in pd.date_range("2024-01-01", "2026-11-01", freq="MS")]
    daily = [str(d.date()) for d in pd.bdate_range(end=pd.Timestamp(TODAY - timedelta(days=1)), periods=30)]
    cpi = [[d, 100 * 1.02 ** (i / 12)] for i, d in enumerate(months)]
    cpi[-1][1] *= 1.005  # inflation half a point up in the last month
    fred = {"UNRATE": [[d, 4.0] for d in months[:-1]] + [[months[-1], 4.4]], "CPIAUCSL": cpi,
            "DGS2": [[d, 4.0] for d in daily[:-1]] + [[daily[-1], 4.3]], "DFII10": [[d, 2.0] for d in daily]}
    block = cot(60, 70, small_now=90)  # net +40% (from +20%), small traders at their most long
    return {"prices": {"XAUUSD": rising, "SPX": rising, "GER40": rising, "DXY": rising},
            "cot": {"088691": block, "13874A": block}, "options": {"GLD": opt(0.5), "SPY": opt(0.5)},
            "opt_hist": put_call_days("GLD", "SPY"),
            "oecd": {"USD": macro, "EUR": {k: macro[k] for k in ("CP", "IRLT")}}, "fred": fred,
            "gpr": [[str(TODAY - timedelta(days=d)), 100 + (700 - d)] for d in range(700, 0, -1)]}


def test_gold_by_hand():
    gold = by_id(market_data())["XAUUSD"]
    assert points(gold) == {"technical.trend": 2, "technical.momentum": 1, "seasonality.month": 1,
                            "positioning.cot_net": 1, "positioning.cot_change": 1, "retail.crowd": -1,
                            "options.pc": 1, "growth.gdp": -1, "growth.jobs": 1, "rates.cpi": 1, "rates.y2": -1,
                            "rates.real10": 0, "rates.dxy": -1, "risk.gpr": 1}
    # 10 * (25 + 20 - 10 + 10 + 10*0 + 20*(-1/4) + 5 + 10) / 110
    assert (gold["score"], gold["label"], gold["coverage"]) == (5.0, "Strong Buy", 1.0)


def test_us_index_by_hand():
    spx = by_id(market_data())["SPX"]
    assert [points(spx)[k] for k in ("growth.gdp", "growth.jobs", "rates.cpi", "rates.y2", "rates.real10",
                                     "rates.dxy")] == [1, -1, -1, -1, 0, -1]
    # 10 * (25 + 20 - 10 + 10 + 0 - 20*3/4 + 5) / 100
    assert (spx["score"], spx["label"]) == (3.5, "Buy")


def test_index_with_a_missing_category():
    dax = by_id(market_data())["GER40"]
    got = points(dax)
    assert got["growth.gdp"] is None and got["growth.jobs"] is None and got["positioning.cot_net"] is None
    assert (got["rates.cpi"], got["rates.y10"]) == (-1, 0)
    # available: technical 25*1, rates 20*-.5, seasonality 5*1 -> 10 * 20 / 50; only growth (10) missing of 60
    assert (dax["score"], dax["coverage"]) == (4.0, 0.833)


def test_not_applicable_is_not_missing():
    data = market_data()
    got = by_id(data)
    assert not any(f.get("na") for f in got["SPX"]["factors"])
    assert all(f.get("na") for f in got["GER40"]["factors"] if f["cat"] == "retail")
    # a Myfxbook reading applies even with no futures market; a stale one is missing, not na
    for days in (0, 9):
        book = {"as_of": str(TODAY - timedelta(days=days)), "long": {"GER40": 80, "UKOIL": 80}}
        got = by_id({**data, "retail": book})
        for iid in ("GER40", "UKOIL"):
            assert not next(f for f in got[iid]["factors"] if f["cat"] == "retail").get("na"), (iid, days)


def test_labels_and_rounding():
    t = DEFAULTS["thresholds"]
    assert [scoring.label(s, t) for s in (5, 4.9, 2, 1.9, -1.9, -2, -4.9, -5, None)] == \
        ["Strong Buy", "Buy", "Buy", "Neutral", "Neutral", "Sell", "Sell", "Strong Sell", None]
    assert (scoring.half_up(0.25), scoring.half_up(-0.25), scoring.half_up(-0.04)) == (0.3, -0.2, 0.0)
    assert scoring.combine([scoring.missing("technical.trend", "t", 2, "x")], DEFAULTS["weights"]) == (None, 0.0)


def test_ranking_ties():
    majors = [9, 9, 9, 9, 5, 4, 3, 2]
    assert [scoring.rank_points(v, majors, True) for v in majors] == [1, 1, 1, 1, 0, -1, -1, -1]
    assert scoring.rank_points(2, majors, False) == 1  # lower is better
    assert scoring.rank_points(1, [1, 2, 3, 4, 5], True) is None


def test_recompute_from_points_matches_on_the_whole_sample():
    """What the page does with points and weights, written again independently of combine()."""
    doc = sample.build_sample()
    order = [c["id"] for c in doc["categories"]]
    weights, t = doc["settings"]["weights"], doc["settings"]["thresholds"]
    for inst in doc["instruments"]:
        total = used = applies = 0
        for cat in order:
            fs = [f for f in inst["factors"] if f["cat"] == cat]
            have = [f for f in fs if f["points"] is not None]
            applies += weights[cat] if any(not f.get("na") for f in fs) else 0
            if have:
                used += weights[cat]
                total += weights[cat] * (sum(f["points"] for f in have) / sum(f["max"] for f in have))
        score = np.floor(10 * total / used * 10 + 0.5) / 10
        assert score == inst["score"], inst["id"]
        assert round(used / applies, 3) == inst["coverage"]
        assert scoring.label(score, t) == inst["label"]
        assert all(f["points"] is None or abs(f["points"]) <= f["max"] for f in inst["factors"])
    json.dumps(doc, allow_nan=False)


def test_freshness_limits():
    ago = lambda n: str(TODAY - timedelta(days=n))
    block = scoring.cot_block(cot(60, 60), TODAY)
    for days, ok in ((21, True), (22, False)):
        assert (scoring.positioning({**block, "as_of": ago(days)}, TODAY, "")[0]["points"] is not None) == ok
    for days, ok in ((5, True), (6, False)):
        series = trend(0.001)[:pd.Timestamp(ago(days))]
        assert (scoring.technicals(series, TODAY)[0]["points"] is not None) == ok, days
    old = {ago(d): 1.0 for d in range(8, 28)}
    for days, ok in ((7, True), (8, False)):
        assert (scoring.options_factor("GLD", {**opt(1), "as_of": ago(days)}, old, TODAY, False)["points"]
                is not None) == ok
    for days, ok in ((21, True), (22, False)):
        assert (scoring.gpr_factor([[ago(days), 1.0]], TODAY)["points"] is not None) == ok
    inst = scoring.BY_ID["BTCUSD"]
    for days, ok in ((4, True), (5, False)):
        assert (scoring.retail_factor(inst, None, {"fng": [[ago(days), 10]]}, TODAY)["points"] is not None) == ok
    for days, points_ in ((3, -2), (4, None)):
        book = {"retail": {"as_of": ago(days), "long": {"XAUUSD": 80}}}
        assert scoring.retail_factor(scoring.BY_ID["XAUUSD"], None, book, TODAY)["points"] == points_
    # OECD: months from the month end (120), quarters from the quarter end (230)
    for period, freq, ok in (("2026-08", "M", True), ("2026-07", "M", False), ("2026-Q2", "Q", True),
                             ("2026-Q1", "Q", False)):
        got = scoring.pick_series({"USD": {"X": {freq: [[period, 1]]}}}, "USD", "X", TODAY)
        assert (got is not None) == ok, period
    for days, ok in ((10, True), (11, False)):
        assert (scoring.fred_series({"fred": {"DGS2": [[ago(days), 1]]}}, "DGS2", TODAY, False) is not None) == ok
    for month, ok in (("2026-10-01", True), ("2026-09-01", False)):  # 75 days from the month end
        assert (scoring.fred_series({"fred": {"X": [[month, 1]]}}, "X", TODAY, True) is not None) == ok


def test_todays_partial_bar_is_shown_but_not_scored():
    series = trend(0.001)
    series.iloc[-1] = 1.0  # a crash that has not closed yet
    assert scoring.technicals(series, TODAY)[0]["points"] == 2
    assert scoring.price_block(series, TODAY)["last"] == 1.0


def test_options_history_and_contrarian():
    past = put_call_days("GLD")["GLD"]
    f = scoring.options_factor("GLD", opt(0.9), past, TODAY, False)
    assert f["points"] == 1 and "percentile" in f["value"]
    assert scoring.options_factor("GLD", opt(1.0), past, TODAY, False)["points"] == 0  # no change, no signal
    assert scoring.options_factor("GLD", opt(0.9), past, TODAY, True)["points"] == -1
    assert scoring.options_factor("GLD", {**opt(0.5), "thin": True}, {}, TODAY, False)["points"] is None


def test_options_not_scored_before_20_days():
    data = market_data()
    data["opt_hist"] = {**put_call_days("GLD", n=19), "SPY": {str(TODAY): 0.5}}  # today's own reading is no history
    got = by_id({**data, "options": {**data["options"], "UUP": opt(0.26)}})
    for iid, text in (("XAUUSD", "Put/call 0.50, collecting history: 19 of 20 days"),
                      ("SPX", "Put/call 0.50, collecting history: 0 of 20 days")):
        f = next(f for f in got[iid]["factors"] if f["id"] == "options.pc")
        assert (f["points"], f["value"], f.get("na")) == (None, text, None)
        assert got[iid]["options"]["pc_oi"] == 0.5 and got[iid]["options"]["call_wall"] == 1.0
    assert got["XAUUSD"]["coverage"] == round(100 / 110, 3) and got["SPX"]["coverage"] == 0.9
    assert "options" not in run.gaps({"options": {e: opt(1) for e in ETFS}, "opt_hist": {}}, TODAY)


def test_unusual_positioning_says_what_is_unusual():
    flat = lambda long, n: [[str(TODAY - timedelta(days=8 + 7 * w)), long, 100 - long, 50, 50] for w in range(n, 0, -1)]
    for before, now, words, side in (
            (55, 60, "unusually long", "buy"), (35, 40, "unusually lightly short", "sell"),
            (45, 40, "unusually short", "sell"), (65, 60, "unusually lightly long", "buy")):
        block = scoring.cot_block(flat(before, 60) + [[str(TODAY - timedelta(days=8)), now, 100 - now, 50, 50]], TODAY)
        assert block["crowded"] == words
        end = "(99th percentile)." if now > before else "(1st percentile)."
        assert scoring.positioning(block, TODAY, "")[0]["why"] == \
            f"Large speculators are on the {side} side. {words.capitalize()} compared with the last 3 years {end}"
    assert scoring.cot_block(cot(50, 50), TODAY)["crowded"] is None
    assert [scoring.unusual(-1, p) for p in (89.9, 90, 10, 10.1, None)] == \
        [None, "unusually lightly short", "unusually short", None, None]
