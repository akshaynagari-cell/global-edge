"""Every source: the good shape, and empty / HTML error page / changed columns."""
import io

import pandas as pd
import pytest

from collector import sources

from . import fakes

HTML = "<!DOCTYPE html><html><body>Access Denied</body></html>"


def test_prices_both_column_layouts_tz_and_nan():
    frame = fakes.download(["GC=F", "EURUSD=X"])
    s = sources.extract_closes(frame, "GC=F")
    assert len(s) == 3999 and s.index.tz is None and s.index[-1] == pd.Timestamp("2026-12-23")
    assert sources.extract_closes(frame.swaplevel(axis=1), "GC=F").equals(s)
    assert sources.extract_closes(frame, "NOPE") is None
    assert sources.extract_closes(pd.DataFrame(), "GC=F") is None
    assert sources.clean_series(pd.Series([-37.0, float("nan")], index=pd.date_range("2020-04-20", periods=2))) is None


def test_cot():
    out = sources.parse_cot(fakes.cot_rows(["099741"], 3))
    assert out["099741"][-1] == ["2026-12-15", 60000.0, 40000.0, 20000.0, 21000.0]
    assert out["099741"][0][0] == "2026-12-01"
    for bad in ([], {"error": "x"}, [{"date": "2026-01-01", "longs": "1"}], HTML):
        with pytest.raises(ValueError):
            sources.parse_cot(bad)


@pytest.mark.parametrize("wrapped", [False, True])
def test_oecd(wrapped):
    out = sources.parse_oecd(fakes.oecd_doc(wrapped))
    assert set(out) == {"USD", "EUR", "GBP", "JPY", "AUD", "NZD", "CAD", "CHF"}
    assert out["USD"]["CP"]["M"][-1] == ["2026-10", 1.25]
    assert [p for p, _ in out["EUR"]["B1GQ_Q"]["Q"]] == ["2026-Q1", "2026-Q2", "2026-Q3"]


def test_oecd_bad():
    for bad in ({}, {"dataSets": [{"observations": {}}], "structure": {"dimensions": {"observation": []}}},
                {"errors": ["rate limit"]}):
        with pytest.raises((ValueError, KeyError)):
            sources.parse_oecd(bad)


def test_fred():
    assert sources.parse_fred("observation_date,DGS2\n2026-12-21,4.2\n2026-12-22,.\n2026-12-23,\n") == \
        [["2026-12-21", 4.2]]
    assert sources.parse_fred("\ufeffDATE,DGS2\n2026-12-21,4.2\n") == [["2026-12-21", 4.2]]
    for bad in ("", HTML, "foo,bar\n1,2\n", "observation_date,DGS2\n"):
        with pytest.raises(ValueError):
            sources.parse_fred(bad)


def test_calendar():
    out = sources.parse_calendar(fakes.CALENDAR)
    assert out[0]["ccy"] == "USD" and out[0]["t"] == "2026-12-22T08:30:00-05:00"
    for bad in ([], {}, [{"name": "x"}], HTML):
        with pytest.raises(ValueError):
            sources.parse_calendar(bad)


def test_gpr():
    out = sources.parse_gpr_xls(fakes.GPR_XLS)
    assert out[-1] == ["2026-12-19", 159.0] and len(out) == 40
    days = pd.DataFrame({"DAY": [20261200 + d for d in range(1, 32)], "GPRD": range(31)})
    assert sources.parse_gpr(days)[-1] == ["2026-12-31", 15.5]  # no MA30 column: computed
    for bad in (b"", HTML.encode()):
        with pytest.raises(ValueError):
            sources.parse_gpr_xls(bad)
    with pytest.raises(ValueError):
        sources.parse_gpr(pd.read_csv(io.StringIO("month,value\n1,2\n")))


def test_fng():
    assert sources.parse_fng(fakes.FNG) == [["2026-12-22", 40.0], ["2026-12-23", 22.0]]
    for bad in ({}, {"data": []}, {"data": [{"val": 1}]}, HTML):
        with pytest.raises(ValueError):
            sources.parse_fng(bad)


def test_myfxbook():
    assert sources.parse_outlook(fakes.OUTLOOK) == {"EURUSD": 78.0, "XAUUSD": 35.0}
    for bad in ({"error": True, "message": "Invalid session"}, {"error": False, "symbols": []}, {}, HTML):
        with pytest.raises(ValueError):
            sources.parse_outlook(bad)


def test_options_summary(monkeypatch):
    fakes.install(monkeypatch)
    out = sources.fetch_options_one("GLD", fakes.TODAY, pause=0)
    # three expiries inside 7-60 days, each calls 1300 and puts 900
    assert (out["call_oi"], out["put_oi"], out["pc_oi"]) == (3900, 2700, round(2700 / 3900, 3))
    assert (out["call_wall"], out["put_wall"], out["spot"], out["thin"]) == (100.0, 90.0, 101.5, False)
    # ether fund at 34 with most puts at 1, long bond fund at 80 with most calls at 115: absurd walls
    chain = lambda strikes, oi: pd.DataFrame({"strike": strikes, "openInterest": oi, "volume": oi})
    out = sources.summarise_options([(chain([60.0, 100.0, 115.0], [5, 700, 9000]), chain([1.0, 75.0], [9000, 800]))],
                                    80.0, fakes.TODAY)
    assert (out["call_wall"], out["put_wall"], out["call_oi"], out["put_oi"]) == (100.0, 75.0, 9705, 9800)
    out = sources.summarise_options([(chain([115.0], [900]), chain([75.0], [0]))], 80.0, fakes.TODAY)
    assert (out["call_wall"], out["put_wall"], out["call_oi"]) == (None, None, 900)
    assert sources.summarise_options([(chain([1.0], [9]), chain([1.0], [9]))], None, fakes.TODAY)["call_wall"] is None
    zero = pd.DataFrame({"strike": [1.0], "openInterest": [0], "volume": [0]})
    with pytest.raises(ValueError):
        sources.summarise_options([(zero, zero)], 1.0, fakes.TODAY)


def test_get_retries_server_errors_only_and_hides_url(monkeypatch):
    calls = []
    fakes.install(monkeypatch, router=lambda url, **kw: calls.append(1) or fakes.Response("", 503))
    with pytest.raises(sources.FetchError, match="HTTP 503"):
        sources.get("https://x.test/?password=hunter2")
    assert len(calls) == 3
    calls.clear()
    fakes.install(monkeypatch, router=lambda url, **kw: calls.append(1) or fakes.Response("", 403))
    with pytest.raises(sources.FetchError) as e:
        sources.get("https://x.test/?password=hunter2")
    assert len(calls) == 1 and "hunter2" not in str(e.value)
