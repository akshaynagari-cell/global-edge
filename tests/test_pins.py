"""Signs, codes and date windows, written out by hand from records/design.md and never read from the code."""
import logging
from datetime import timedelta

import pandas as pd

from collector import run, scoring, sources

from . import fakes
from .fakes import TODAY, oecd_doc
from .test_run import down, go, project
from .test_scoring import DAYS, by_id, points, trend

FACTORS = ["growth.gdp", "growth.jobs", "rates.cpi", "rates.y2", "rates.real10", "rates.dxy", "rates.y10"]
# points when the reading goes UP, in FACTORS order; "." = this market does not use it
US_INDEX = "+ - - - - - ."
PRECIOUS = "- + + - - - ."
COMMODITY = "+ - + . . - ."
CRYPTO = ". . . - - - ."
NOTE_10Y = "- + - - . . ."
OTHER_INDEX = "+ - - . . . -"
TABLE = {
    "SPX": US_INDEX, "NAS100": US_INDEX, "US30": US_INDEX, "RUSSELL": US_INDEX,
    "GER40": OTHER_INDEX, "UK100": OTHER_INDEX, "JP225": OTHER_INDEX, "EU50": OTHER_INDEX,
    "XAUUSD": PRECIOUS, "XAGUSD": PRECIOUS, "COPPER": COMMODITY, "PLATINUM": COMMODITY, "PALLADIUM": COMMODITY,
    "USOIL": COMMODITY, "UKOIL": COMMODITY, "NATGAS": COMMODITY, "BTCUSD": CRYPTO, "ETHUSD": CRYPTO,
    "US10Y": NOTE_10Y,
}
CODES = {
    "USD": "098662", "EUR": "099741", "GBP": "096742", "JPY": "097741", "AUD": "232741", "NZD": "112741",
    "CAD": "090741", "CHF": "092741", "DXY": "098662", "SPX": "13874A", "NAS100": "209742",
    "US30": "124603", "RUSSELL": "239742", "GER40": None, "UK100": None, "JP225": None, "EU50": None,
    "XAUUSD": "088691", "XAGUSD": "084691", "COPPER": "085692", "PLATINUM": "076651",
    "PALLADIUM": "075651", "USOIL": "067651", "UKOIL": None, "NATGAS": "023651", "BTCUSD": "133741",
    "ETHUSD": "146021", "US10Y": "043602",
}


def test_every_macro_direction():
    """Every reading rises, so each factor's points are the table's sign."""
    quarters = ["2025-Q4", "2026-Q1", "2026-Q2", "2026-Q3"]
    months = ["2026-07", "2026-08", "2026-09", "2026-10"]
    rising = {m: {"M": [[p, v] for p, v in zip(months, (2, 2, 2, 3))]} for m in ("UNEMP", "CP", "IRLT")}
    rising["B1GQ_Q"] = {"Q": [[p, v] for p, v in zip(quarters, (2, 2, 2, 3))]}
    starts = [str(d.date()) for d in pd.date_range("2024-01-01", "2026-11-01", freq="MS")]
    daily = [str(d.date()) for d in pd.bdate_range(end=pd.Timestamp(TODAY - timedelta(days=1)), periods=30)]
    up = [[d, 4.0] for d in daily[:-1]] + [[daily[-1], 4.5]]
    fred = {"DGS2": up, "DFII10": up, "UNRATE": [[d, 4.0] for d in starts[:-1]] + [[starts[-1], 4.5]],
            "CPIAUCSL": [[d, 100.0] for d in starts[:-1]] + [[starts[-1], 101.0]]}
    got = by_id({"prices": {"DXY": trend(0.001)}, "fred": fred,
                 "oecd": {c: rising for c in ("USD", "EUR", "GBP", "JPY")}})
    assert set(TABLE) == {i for i, v in got.items() if v["class"] not in ("currency", "fx", "dollar")}
    for iid, row in TABLE.items():
        want = {f: {"+": 1, "-": -1}[s] for f, s in zip(FACTORS, row.split()) if s != "."}
        assert {k: v for k, v in points(got[iid]).items() if k in FACTORS} == want, iid


def test_fear_greed_and_geopolitical_risk_signs():
    for reading, want in ((10, 1), (90, -1)):
        got = by_id({"prices": {}, "fng": [[str(TODAY), reading]]})
        assert [points(got[i])["retail.crowd"] for i in ("BTCUSD", "ETHUSD")] == [want, want]
    for step, want in ((1, 1), (-1, -1)):  # risk rising to a two-year high, falling to a low
        gpr = [[str(TODAY - timedelta(days=d)), 1000 - step * d] for d in range(700, -1, -1)]
        got = by_id({"prices": {}, "gpr": gpr})
        assert [points(got[i])["risk.gpr"] for i in ("XAUUSD", "XAGUSD")] == [want, want]


def test_cftc_codes():
    assert {i["id"]: i["cot"] for i in scoring.INSTRUMENTS if i["class"] != "fx"} == CODES


def test_cot_change_uses_a_report_at_least_25_days_older():
    rows = [[str(TODAY - timedelta(days=8 + ago)), long, 100 - long, 50, 50]
            for ago, long in ((25, 50), (24, 60), (14, 70), (0, 80))]
    assert scoring.cot_block(rows, TODAY)["chg"] == 60.0  # +60 net now, 0 net 25 days earlier


def test_seasonality_leaves_out_the_current_year():
    series = trend(0.001)
    this_year = DAYS.year == TODAY.year
    series[this_year] = [100 * 0.99 ** i for i in range(this_year.sum())]
    rows = scoring.season_table(series, TODAY)
    assert [r["n"] for r in rows] == [10] * 12
    assert all(r["hit"] == 1.0 for r in rows[1:])  # January also holds the one step down into this year


def test_adjusted_unemployment_wins_over_a_newer_unadjusted_one():
    doc = oecd_doc()
    dims = doc["structure"]["dimensions"]["observation"]
    dims[-1]["values"].append({"id": "2026-11"})
    next(d for d in dims if d["id"] == "ADJUSTMENT")["values"].append({"id": "N"})
    index = {d["id"]: [v["id"] for v in d["values"]] for d in dims}
    row = {"REF_AREA": "USA", "FREQ": "M", "MEASURE": "UNEMP", "UNIT_MEASURE": "PT_LF", "ACTIVITY": "_Z",
           "ADJUSTMENT": "N", "TRANSFORMATION": "_Z", "TIME_PERIOD": "2026-11"}
    doc["dataSets"][0]["observations"][":".join(str(index[d["id"]].index(row[d["id"]])) for d in dims)] = [9.9, 0]
    assert sources.parse_oecd(doc)["USD"]["UNEMP"]["M"][-1][0] == "2026-10"


def test_one_bad_put_call_entry_keeps_the_rest(caplog):
    good = {str(TODAY - timedelta(days=d)): 1.0 for d in range(1, 61)}
    with caplog.at_level(logging.WARNING):
        got = run._check_opt_history({"GLD": {**good, "bad key": 1.0, "2026-01-01": "x"}, "SPY": [1]})
    assert got == {"GLD": good} and len(caplog.records) == 3


def test_percentile_words():
    assert [scoring.rank_text(n) for n in (0, 1, 2, 3, 4, 11, 12, 13, 21, 52, 93, 100)] == [
        "lowest percentile", "1st percentile", "2nd percentile", "3rd percentile", "4th percentile",
        "11th percentile", "12th percentile", "13th percentile", "21st percentile", "52nd percentile",
        "93rd percentile", "highest percentile"]


NO_FUTURES = ["GER40", "UK100", "JP225", "EU50", "UKOIL"]
NO_OPTIONS = ["NZD", "NZDUSD", "EURNZD", "GBPNZD", "AUDNZD", "NZDJPY", "NZDCHF", "NZDCAD",
              "GER40", "UK100", "JP225", "EU50", "PALLADIUM", "UKOIL"]


def test_only_these_are_not_applicable_when_every_source_but_prices_is_dead(tmp_path, monkeypatch):
    """A failed source must never pass as "doesn't apply", which would not lower coverage."""
    def dead(symbol):
        raise RuntimeError("no options")

    fakes.install(monkeypatch, router=down)
    monkeypatch.setattr("yfinance.Ticker", dead)
    code, doc = go(project(tmp_path))
    assert code == 0
    got = {(i["id"], f["cat"]) for i in doc["instruments"] for f in i["factors"] if f.get("na")}
    assert got == {(i, c) for i in NO_FUTURES for c in ("positioning", "retail")} | {(i, "options") for i in NO_OPTIONS}


def test_adjusted_quarterly_unemployment_drops_the_unadjusted_monthly_one():
    obs = [("NZL", "M", "N", "2026-10", 9.9), ("NZL", "Q", "Y", "2026-Q3", 5.0),
           ("CHE", "M", "N", "2026-10", 2.5)]  # no adjusted series at all: the unadjusted one is kept
    names = ["REF_AREA", "FREQ", "ADJUSTMENT", "TIME_PERIOD"]
    values = {n: sorted({o[k] for o in obs}) for k, n in enumerate(names)}
    dims = [{"id": n, "values": [{"id": v} for v in values[n]]} for n in names]
    dims += [{"id": "MEASURE", "values": [{"id": "UNEMP"}]}, {"id": "UNIT_MEASURE", "values": [{"id": "PT_LF"}]}]
    data = {":".join([*(str(values[n].index(o[k])) for k, n in enumerate(names)), "0", "0"]): [o[4]] for o in obs}
    out = sources.parse_oecd({"dataSets": [{"observations": data}], "structure": {"dimensions": {"observation": dims}}})
    assert out == {"NZD": {"UNEMP": {"Q": [["2026-Q3", 5.0]]}}, "CHF": {"UNEMP": {"M": [["2026-10", 2.5]]}}}
