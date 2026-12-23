"""Sessions Yahoo lists without a close, filled from its own quote. Shapes and numbers seen live on 23 Dec 2026."""
import json
from datetime import date

import pandas as pd
import pytest

from collector import run, scoring, sources
from collector.instruments import PRICE_SYMBOLS

from . import fakes
from .fakes import TODAY
from .test_run import go, project

NAN = float("nan")
N225 = {"regularMarketTime": 1798008303, "gmtoffset": 32400, "regularMarketPrice": 60196.63,
        "regularMarketChangePercent": -1.339, "fulldayChange": -816.973, "chartPreviousClose": 61013.6}


def bars(**closes):
    """d21=1.0 is 21 Dec 2026; d22=NAN: listed without a close. Ordinary weekdays come before the first one."""
    given = {pd.Timestamp(2026, 12, int(k[1:])): v for k, v in closes.items()}
    first = min(given)
    lead = pd.bdate_range(end=first - pd.Timedelta(days=1), periods=30)
    return pd.concat([pd.Series(100.0, index=lead), pd.Series(given)])


def quote(when, price, prev, symbol="^GSPC", offset=0, chg=None):
    return sources.parse_quote({"regularMarketTime": int(pd.Timestamp(when, tz="UTC").timestamp()),
                                "gmtoffset": offset, "regularMarketPrice": price, "chartPreviousClose": prev,
                                "regularMarketChangePercent": chg}, symbol)


def tail(series, n):
    return {d.day: v for d, v in series.iloc[-n:].items()}


def settle(series, q, today=TODAY, every_day=False):
    """(settled closes, price block, unknown)."""
    good, used, unknown = sources.settle(series, q, today, every_day)
    return good, scoring.price_block(good, today, used, unknown), unknown


def test_japan_two_sessions_without_a_close():
    good, price, unknown = settle(bars(d21=61438.76, d22=NAN, d23=NAN), sources.parse_quote(N225, "^N225"))
    assert tail(good, 3) == {21: 61438.76, 22: 61013.6, 23: 60196.63} and not unknown
    assert (price["last"], price["chg1d"], price["as_of"]) == (60196.6, -1.34, "2026-12-23")
    assert scoring.completed(good, TODAY).index[-1] == pd.Timestamp("2026-12-22")


def test_us_index_missing_only_yesterday():
    series = bars(d21=7349.16, d22=NAN, d23=7361.37)
    good, price, unknown = settle(series, quote("2026-12-23 20:20", 7363.58, 7318.07, offset=-18000, chg=0.622))
    assert tail(good, 3) == {21: 7349.16, 22: 7318.07, 23: 7361.37} and not unknown  # a real close is not replaced
    assert (price["last"], price["chg1d"]) == (7363.58, 0.62)
    # the same when the day isn't even listed: it is the only weekday missing
    assert settle(series.dropna(), quote("2026-12-23 20:20", 7363.58, 7318.07, offset=-18000))[0].equals(good)


@pytest.mark.parametrize("listed", [True, False])
def test_holiday_is_not_filled(listed):
    """Friday 25 December: the previous close on Monday is Thursday's."""
    series = bars(d23=10.0, d24=10.5, **({"d25": NAN} if listed else {}), d28=10.8)
    good, price, unknown = settle(series, quote("2026-12-28 12:00", 10.81, 10.501, "^FTSE"), date(2026, 12, 28))
    assert tail(good, 3) == {23: 10.0, 24: 10.5, 28: 10.8} and not unknown and price["chg1d"] == 2.94


def test_monday_before_the_open():
    q = quote("2026-12-18 21:00", 105.0, 104.0, offset=-18000)  # Friday's
    monday = date(2026, 12, 21)
    for friday in (105.0, NAN):
        good, price, unknown = settle(bars(d17=104.0, d18=friday), q, monday)
        assert tail(good, 2) == {17: 104.0, 18: 105.0} and not unknown
        assert (price["chg1d"], price["as_of"]) == (0.96, "2026-12-18")


def test_crypto_has_weekends():
    good, _, unknown = settle(bars(d18=100.0, d19=NAN), quote("2026-12-20 03:00", 103.0, 102.0, "BTC-USD"),
                              date(2026, 12, 20), every_day=True)
    assert tail(good, 3) == {18: 100.0, 19: 102.0, 20: 103.0} and not unknown


def test_fx_around_midnight_and_on_sunday():
    series = bars(d21=1.06, d22=1.07, d23=1.08)
    before = settle(series, quote("2026-12-23 23:59", 1.0801, 1.0702, "EURUSD=X"))
    after = settle(series, quote("2026-12-24 00:01", 1.0802, 1.0801, "EURUSD=X"), date(2026, 12, 24))
    assert before[0].equals(series) and before[1]["chg1d"] == 0.93
    assert tail(after[0], 3) == {22: 1.07, 23: 1.08, 24: 1.0802} and after[1]["chg1d"] == 0.01
    # British summer time: the quote is already tomorrow's, today's bar stays the last one
    summer = settle(series, quote("2026-12-23 23:30", 1.0802, 1.0801, "EURUSD=X", offset=3600))
    assert summer[0].equals(series) and summer[1]["as_of"] == "2026-12-23"
    # Sunday evening: a price to show, but no Sunday bar
    friday = bars(d17=1.05, d18=1.06)
    sunday = settle(friday, quote("2026-12-20 22:30", 1.061, 1.0601, "EURUSD=X"), date(2026, 12, 20))
    assert sunday[0].equals(friday) and (sunday[1]["last"], sunday[2]) == (1.061, False)


def test_futures_evening_belongs_to_the_next_session():
    q = quote("2026-12-24 01:17", 3630.0, 3626.0, "GC=F", offset=-18000)  # 20:17 on the 23rd in New York
    good, price, _ = settle(bars(d21=3600.0, d22=3610.0, d23=NAN), q, date(2026, 12, 24))
    assert tail(good, 3) == {22: 3610.0, 23: 3626.0, 24: 3630.0} and price["chg1d"] == 0.11
    assert quote("2026-12-23 21:59", 1, 1, "GC=F", -18000)["day"].day == 23
    assert quote("2026-12-23 23:30", 1, 1, "EURUSD=X", 3600)["day"].day == 24


def test_natural_gas_roll_is_not_a_fall():
    series = bars(d21=3.5, d22=3.579, d23=3.181)
    good, price, unknown = settle(series, quote("2026-12-23 20:10", 3.182, 3.181, "NG=F", -18000, chg=0.0314))
    assert good.equals(series) and not unknown and price["chg1d"] == 0.03 and price["last"] == 3.182


def test_no_quote():
    for q in (None, quote("2026-12-18 21:00", 9.0, 9.0)):  # none, or one older than the bars
        good, price, unknown = settle(bars(d21=100.0, d22=NAN, d23=101.0), q)
        assert unknown and price["chg1d"] is None and price["last"] == 101.0 and tail(good, 2) == {21: 100, 23: 101}
        assert settle(bars(d21=100.0, d22=NAN, d23=NAN), q)[1]["chg1d"] is None
        assert settle(bars(d18=100.0, d21=100.0, d22=102.0, d23=NAN), q)[1:][0]["chg1d"] == 2.0  # only today open
        # an old hole changes nothing
        assert settle(bars(d17=NAN, d21=100.0, d22=102.0), q)[1]["chg1d"] == 2.0


def test_two_sessions_missing():
    q = quote("2026-12-24 15:00", 110.0, 108.0)
    # listed without a close: the newer one is the quote's previous close, the older one stays out
    good, price, unknown = settle(bars(d21=100.0, d22=NAN, d23=NAN), q, date(2026, 12, 24))
    assert tail(good, 3) == {21: 100.0, 23: 108.0, 24: 110.0} and not unknown and price["chg1d"] == 1.85
    # not listed at all: no telling which day it was, so nothing is made up
    good, price, unknown = settle(bars(d21=100.0), q, date(2026, 12, 24))
    assert tail(good, 2) == {21: 100.0, 24: 110.0} and unknown and price["chg1d"] == 1.85


def test_unusable_quotes():
    for bad in ({}, {**N225, "chartPreviousClose": None}, {**N225, "regularMarketPrice": 0},
                {**N225, "regularMarketTime": None}):
        with pytest.raises(ValueError):
            sources.parse_quote(bad, "^N225")


# ---------------------------------------------------------------- through the real yfinance

SHAPES = {  # symbol: (time zone, hour of the bar, closes of 21, 22 and 23 Dec, quote)
    "^N225": ("Asia/Tokyo", 9, (61438.76, None, None), N225),
    "^GSPC": ("America/New_York", 9.5, (7349.16, None, 7361.37),
              {"regularMarketTime": 1798057200, "gmtoffset": -18000, "regularMarketPrice": 7363.58,
               "regularMarketChangePercent": 0.622, "chartPreviousClose": 7318.07}),
    "NG=F": ("America/New_York", 0, (3.5, 3.579, 3.181),
             {"regularMarketTime": 1798057200, "gmtoffset": -18000, "regularMarketPrice": 3.182,
              "regularMarketChangePercent": 0.0314, "chartPreviousClose": 3.181}),
}
PLAIN = ("Europe/London", 0, (100.0, 100.0, 101.0),
         {"regularMarketTime": 1798057200, "gmtoffset": 0, "regularMarketPrice": 101.0, "chartPreviousClose": 100.0})


def chart(symbol, params):
    """Yahoo's v8 chart answer: 300 weekdays, or the last one with the quote in `meta`."""
    zone, hour, last, meta = SHAPES.get(symbol, PLAIN)
    days = pd.bdate_range(end="2026-12-23", periods=300)
    flat = last[0] * 0.998
    closes = [flat * 0.9] * 200 + [flat] * 97 + list(last)
    meta = {"symbol": symbol, "exchangeTimezoneName": zone, "instrumentType": "INDEX", "currency": "USD",
            "validRanges": ["1d", "5d", "max"], **meta}
    if params.get("range") == "1d":
        days, closes = days[-1:], closes[-1:]
    else:
        meta["chartPreviousClose"] = 1.0  # the close before the whole range: must never be used
    stamps = [int((d.tz_localize(zone) + pd.Timedelta(hours=hour)).timestamp()) for d in days]
    ohlcv = {k: closes for k in ("open", "high", "low", "close")}
    ohlcv["volume"] = [None if c is None else 0 for c in closes]
    return {"chart": {"error": None, "result": [{"meta": meta, "timestamp": stamps, "indicators": {"quote": [ohlcv]}}]}}


def real_yfinance(monkeypatch, tmp_path, quotes_fail=()):
    import yfinance
    from yfinance.data import YfData
    calls = []

    def get(self, url, params=None, timeout=None):
        if "/v8/finance/chart/" not in url:
            raise RuntimeError("options are not part of this test")
        symbol = url.rsplit("/", 1)[1]
        single = params.get("range") == "1d" and "events" in params  # the other one only asks for the time zone
        calls.append((symbol, single))
        if single and symbol in quotes_fail:
            raise RuntimeError("refused")
        doc = chart(symbol, params)
        return type("Answer", (), {"text": json.dumps(doc), "json": lambda self: doc})()

    with monkeypatch.context() as m:  # keep the real yfinance, fake every other host
        fakes.install(m)
        router = sources.requests.get
    monkeypatch.setattr(sources.requests, "get", router)
    monkeypatch.setattr(sources.time, "sleep", lambda s: None)
    monkeypatch.setattr(YfData, "get", get)
    yfinance.set_tz_cache_location(str(tmp_path / "tz"))
    return calls


def instrument(doc, iid):
    return next(i for i in doc["instruments"] if i["id"] == iid)


def test_whole_run_through_the_real_yfinance(tmp_path, monkeypatch):
    calls = real_yfinance(monkeypatch, tmp_path)
    code, doc = go(project(tmp_path))
    japan, spx, gas = (instrument(doc, i) for i in ("JP225", "SPX", "NATGAS"))
    assert code == 0 and sum(single for _, single in calls) == len(PRICE_SYMBOLS) + 1
    assert (japan["price"]["last"], japan["price"]["chg1d"]) == (60196.6, -1.34)
    assert japan["price"]["spark"][-3:] == [61438.8, 61013.6, 60196.6]
    trend = japan["factors"][0]
    assert (trend["as_of"], trend["points"], trend["value"]) == ("2026-12-22", 0, "below 50-day, above 200-day average")
    assert (spx["price"]["last"], spx["price"]["chg1d"]) == (7363.58, 0.62)
    assert spx["price"]["spark"][-3:] == [7349.16, 7318.07, 7363.58]
    assert (gas["price"]["last"], gas["price"]["chg1d"], gas["futures"]) == (3.182, 0.03, True)
    prices = doc["sources"][0]
    assert (prices["status"], prices["note"]) == ("ok", "")


def test_one_quote_failing(tmp_path, monkeypatch):
    calls = real_yfinance(monkeypatch, tmp_path, quotes_fail=("^GSPC", "^DJI"))
    code, doc = go(project(tmp_path))
    spx, dow = instrument(doc, "SPX"), instrument(doc, "US30")
    assert code == 0 and calls.count(("^GSPC", True)) == 2
    assert spx["price"]["chg1d"] is None and spx["price"]["last"] == 7361.37
    assert dow["price"]["chg1d"] == 1.0  # its bars are complete
    prices = doc["sources"][0]
    assert prices["status"] == "partial"
    assert prices["note"] == "No live quote for 2 markets: their daily closes are used. " \
                             "No close for the last session for S&P 500."


def test_quotes_give_up_when_all_fail(tmp_path, monkeypatch):
    calls = real_yfinance(monkeypatch, tmp_path, quotes_fail=(*PRICE_SYMBOLS.values(), "^VIX"))
    code, doc = go(project(tmp_path))
    assert code == 0 and sum(single for _, single in calls) == 8
    assert "S&P 500, Japan 225" in doc["sources"][0]["note"]
    assert run.gaps({"prices": {}, "price_gaps": ["VIX"]}, TODAY)["prices"].count("last session") == 0


def test_crypto_change_is_since_the_last_close_not_24_hours():
    meta = {"regularMarketTime": 1798056703, "gmtoffset": 0, "regularMarketPrice": 47043.91,
            "chartPreviousClose": 47862.4, "regularMarketChangePercent": 0.34}
    assert round(sources.parse_quote(meta, "BTC-USD")["chg"], 2) == -1.71
    assert sources.parse_quote(meta, "^GSPC")["chg"] == 0.34
