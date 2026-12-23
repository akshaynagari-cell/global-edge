"""The inflation and unemployment figures KEI does not carry, and honest source status."""
import json
from datetime import date

import pytest
import requests

from collector import run, sources

from . import fakes
from .fakes import TODAY, eurostat_cpi, eurostat_unemp
from .test_run import go, project, status

KEY = {"geo": "EA21", "s_adj": "SA", "age": "TOTAL", "sex": "T", "unit": "PC_ACT"}


def factor(doc, iid, fid):
    return next(f for f in next(i for i in doc["instruments"] if i["id"] == iid)["factors"] if f["id"] == fid)


def source(doc, sid):
    return next(s for s in doc["sources"] if s["id"] == sid)


def test_kei_cpi_with_activity_z():
    out = sources.parse_oecd(fakes.oecd_doc())
    assert out["USD"]["CP"]["M"][-1] == ["2026-10", 1.25]
    assert out["NZD"]["CP"]["Q"][-1][0] == "2026-Q3" and "M" not in out["NZD"]["CP"]
    assert not any("CP" in out[c] for c in ("EUR", "JPY", "CHF")) and "UNEMP" not in out["EUR"]


def test_oecd_national_cpi():
    out = sources.parse_oecd_cpi(fakes.oecd_cpi_doc())
    assert out["JPY"]["CP"]["M"][-1] == ["2026-11", 2.5] and out["CHF"]["CP"]["M"][-1] == ["2026-11", 1.397518]
    with pytest.raises(ValueError):
        sources.parse_oecd_cpi(fakes.oecd_doc())


def test_jsonstat():
    pick = {"geo": "EA", "unit": "RT12", "indic": "TOTAL"}
    for doc in (eurostat_cpi(), eurostat_cpi(indic=("TOTAL", "FOOD", "NRG")), eurostat_cpi(indic=("FOOD", "TOTAL"))):
        assert sources.parse_jsonstat(doc, **pick) == [["2026-09", 3.8], ["2026-10", 4.0], ["2026-11", 3.7]]
    # the newest month is listed but has no value: left out, not zero
    assert sources.parse_jsonstat(eurostat_unemp(), **KEY)[-1] == ["2026-10", 6.6]
    with pytest.raises(ValueError):  # several indicators and none asked for
        sources.parse_jsonstat(eurostat_cpi(indic=("TOTAL", "FOOD")))
    with pytest.raises(KeyError):
        sources.parse_jsonstat(eurostat_unemp("EA20"), **KEY)
    with pytest.raises(ValueError):
        sources.parse_jsonstat(eurostat_unemp(series=(None, None)), **KEY)


@pytest.mark.parametrize("answers,want", [
    ({"EA21": (6.4, 6.5), "EA20": (6.2,)}, 6.5),            # EA21 goes further
    ({"EA21": (6.4, None), "EA20": (6.2, 6.3)}, 6.3),       # EA20 does: a year before the next one joins
    ({"EA21": (6.4, 6.5), "EA20": (6.2, 6.3)}, 6.5),        # tie
    ({"EA20": (6.2, 6.3)}, 6.3),                            # EA21 call fails
])
def test_euro_area_code_with_the_newest_value(monkeypatch, answers, want):
    def web(url, params=None, **kw):
        geo = params["geo"]
        return fakes.Response(eurostat_unemp(geo, answers[geo])) if geo in answers else fakes.Response("", 400)

    fakes.install(monkeypatch, router=web)
    assert sources.fetch_eurostat_unemp(TODAY)["EUR"]["UNEMP"]["M"][-1][1] == want


def test_every_major_gets_inflation_real_rate_and_jobs(tmp_path, monkeypatch):
    fakes.install(monkeypatch)
    _, doc = go(project(tmp_path))
    for c in run.MAJORS:
        for fid in ("rates.cpi", "rates.real_rate", "growth.jobs"):
            assert factor(doc, c, fid)["points"] is not None, (c, fid)
    assert factor(doc, "EUR", "rates.cpi")["source"] == "Eurostat"
    assert factor(doc, "EUR", "rates.real_rate")["source"] == "OECD, Eurostat"
    assert factor(doc, "JPY", "rates.cpi")["source"] == "OECD"
    assert factor(doc, "EURUSD", "growth.jobs")["source"] == "Eurostat, OECD"
    assert factor(doc, "GER40", "growth.jobs")["source"] == "Eurostat"
    assert source(doc, "eurostat")["as_of"] == "2026-11-30"


@pytest.mark.parametrize("broken,sid,area,measure", [
    ("DF_PRICES", "oecd", "JPY", "CP"), ("ei_cphi_m", "eurostat", "EUR", "CP"),
    ("une_rt_m", "eurostat", "EUR", "UNEMP")])
def test_one_extra_call_failing(tmp_path, monkeypatch, broken, sid, area, measure):
    def web(url, **kw):
        if broken in url:
            raise requests.ConnectionError("down")
        return fakes.web(url, **kw)

    fid = {"CP": "rates.cpi", "UNEMP": "growth.jobs"}[measure]
    # nothing stored: the source answered in part, and says what is missing
    fakes.install(monkeypatch, router=web)
    root = project(tmp_path)
    _, doc = go(root)
    other = "eurostat" if sid == "oecd" else "oecd"
    assert factor(doc, area, fid)["points"] is None and status(doc)[other] == "ok"
    assert area in source(doc, sid)["note"]
    assert status(doc)[sid] == "partial"
    # after one good run the stored rows carry it
    fakes.install(monkeypatch)
    go(root)
    fakes.install(monkeypatch, router=web)
    _, doc = go(root, days=1)
    assert factor(doc, area, fid)["points"] is not None
    assert status(doc)[sid] == "stale" and status(doc)[other] == "ok"


def test_partial_names_what_is_missing(tmp_path, monkeypatch):
    def web(url, params=None, **kw):
        if "DF_PRICES" in url or "ei_cphi_m" in url:
            return fakes.Response("", 404)
        return fakes.web(url, params=params, **kw)

    fakes.install(monkeypatch, router=web)
    _, doc = go(project(tmp_path))
    assert status(doc)["oecd"] == "partial"
    assert source(doc, "oecd")["note"] == ("No inflation figure for JPY, CHF. No real rate figure for JPY, CHF. "
                                            "Error (oecd cpi: HTTP 404).")
    assert status(doc)["eurostat"] == "partial"  # unemployment arrived
    assert source(doc, "eurostat")["note"] == ("No inflation figure for EUR. No real rate figure for EUR. "
                                                "Error (eurostat cpi: HTTP 404).")
    assert status(doc)["options"] == "ok"  # FXA-style thin funds are not "missing"


def test_partial_never_hides_stale_or_failed():
    def entry(fresh, newest):
        return run.source_entry("x", "X", "u", fresh, newest, 10, TODAY, lacks="No y for z.")

    assert entry(True, "2026-12-22")["status"] == "partial"
    assert entry(False, "2026-12-22")["status"] == "stale" and "No y for z." in entry(False, "2026-12-22")["note"]
    assert entry(True, "2026-01-01")["status"] == "stale"
    assert entry(False, "2026-01-01")["status"] == entry(True, None)["status"] == "failed"


def test_gaps_for_the_other_sources():
    got = run.gaps({"options": {"GLD": {"as_of": str(TODAY), "thin": True}}}, TODAY)
    assert "Gold" in got["prices"] and "Gold" in got["cot"] and "Core CPI" in got["fred"]
    assert "GLD" not in got["options"] and "SPY" in got["options"]


def test_answers_with_less_keep_the_stored_rows(tmp_path, monkeypatch):
    """The main answer without a country, a measure or the newest months; an extra one a month shorter."""
    fakes.install(monkeypatch)
    root = project(tmp_path)
    _, good = go(root)

    def without(keep):
        return lambda url, **kw: fakes.Response(fakes.oecd_doc(keep=keep)) if "DF_KEI" in url \
            else fakes.web(url, **kw)

    def newest(area, measure):
        freqs = json.loads((root / "state" / "oecd.json").read_text())["data"][area][measure]
        return next(iter(freqs.values()))[-1][0]

    for keep, area, measure, fid in (
            (lambda r: r["REF_AREA"] != "AUS", "AUD", "CP", "rates.cpi"),
            (lambda r: (r["REF_AREA"], r["MEASURE"]) != ("GBR", "UNEMP"), "GBP", "UNEMP", "growth.jobs"),
            (lambda r: r["TIME_PERIOD"] < "2026-09" or r["REF_AREA"] != "CAN", "CAD", "CP", "rates.cpi")):
        fakes.install(monkeypatch, router=without(keep))
        _, doc = go(root, days=1)
        assert newest(area, measure) == "2026-10" and factor(doc, area, fid) == factor(good, area, fid)
        assert (status(doc)["oecd"], status(doc)["eurostat"]) == ("partial", "ok")
        note = next(x["note"] for x in doc["sources"] if x["id"] == "oecd")
        assert "Not in the latest answer" in note and area in note and "Fetch failed" not in note

    def shorter(url, **kw):
        return fakes.Response(eurostat_cpi((3.8, 4.0, None))) if "ei_cphi_m" in url else fakes.web(url, **kw)

    fakes.install(monkeypatch, router=shorter)
    _, doc = go(root, days=1)
    assert newest("EUR", "CP") == "2026-11" and (status(doc)["oecd"], status(doc)["eurostat"]) == ("ok", "partial")
    # rows past the limit are kept but neither scored nor called a stored copy in use
    fakes.install(monkeypatch, router=without(lambda r: r["MEASURE"] != "TOVM"))
    for day, used in ((date(2027, 2, 28), {"oecd"}), (date(2027, 3, 1), set())):
        out, stored, _ = run.macro(root / "state", day)
        assert out["USD"]["TOVM"]["M"][-1][0] == "2026-10" and set(stored) == used


def test_older_inflation_in_the_main_answer_is_no_alarm(tmp_path, monkeypatch):
    """Live 24 Dec 2026: the main OECD answer also has CHF and EUR inflation, older than the extra calls' figures."""
    root = tmp_path
    fakes.install(monkeypatch)
    go(root)
    real = sources.fetch_oecd

    def with_old_copy(today):
        out = real(today)
        for c in ("CHF", "EUR"):
            out.setdefault(c, {})["CP"] = {"M": [["2026-07", 9.9], ["2026-08", 9.9]]}
        return out

    monkeypatch.setattr(sources, "fetch_oecd", with_old_copy)
    _, doc = go(root, days=1)
    assert (status(doc)["oecd"], status(doc)["eurostat"]) == ("ok", "ok")
    assert "9.9" not in factor(doc, "CHF", "rates.cpi")["value"] + factor(doc, "EUR", "rates.cpi")["value"]
