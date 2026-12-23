"""The track record, on hand-computed cases, and the small fixes that came with it."""
import json
from datetime import date

import pandas as pd
import pytest
import requests

from collector import run, sources, track
from collector.scoring import DEFAULTS

from . import fakes
from .test_quotes import NAN, bars, quote, settle, tail
from .test_run import go, project, status

# 20 moves of +1% and -1% before entry: mean 0, so the standard deviation is 0.01 * sqrt(20 / 19)
USUAL = 0.01 * (20 / 19) ** 0.5
DAY = "2026-10-30"  # a Friday: the call's day
TODAY = date(2026, 12, 23)


def market(after, day=DAY, skip=()):
    """21 closes ending on `day` that zig-zag 1%, then `after`: the closes of the following weekdays."""
    before = [100.0]
    for n in range(20):
        before.append(before[-1] * (0.99 if n % 2 else 1.01))  # ... -> entry is the next close
    days = [d for d in pd.bdate_range(pd.Timestamp(day) + pd.Timedelta(days=1), periods=len(after) + 5)
            if str(d.date()) not in skip][:len(after)]
    # before entry means before the entry session: `day` itself included
    index = pd.bdate_range(end=day, periods=21).append(pd.DatetimeIndex(days))
    return pd.Series(before + list(after), index=index)


def path(**at):
    """25 closes after the call, 200 at entry; at={s5: 210} sets the close 5 sessions after entry."""
    out = [200.0] * 26
    for k, v in at.items():
        out[int(k[1:])] = v
    return out


def record(history, prices, funds=None, coverage=None, rules=None, start=None, today=TODAY):
    extra = {"coverage": coverage or {}, "rules": rules or {}, "start": start}
    return track.record(history, extra, DEFAULTS, prices, funds or {}, today)


def test_buy_that_falls():
    got = record({DAY: {"SPX": 3.0}}, {"SPX": market(path(s5=190, s10=180, s20=170))})
    call = got["done"][0]
    assert (call["side"], call["entry"]) == (1, "2026-11-02")  # Monday: never the call's own close
    assert [r[0] for r in call["res"]] == [-5.0, -10.0, -15.0]
    assert call["res"][0][1] == round(-0.05 / USUAL, 2) == -4.87


def test_sell_that_falls():
    got = record({DAY: {"SPX": -2.0}}, {"SPX": market(path(s5=190, s10=210, s20=170))})
    assert [r[0] for r in got["done"][0]["res"]] == [5.0, -5.0, 15.0]


def test_staying_on_a_side_is_one_call_and_a_change_is_another():
    history = {"2026-10-26": {"SPX": 3.0}, "2026-10-27": {"SPX": 6.0}, "2026-10-28": {"SPX": -3.0},
               "2026-10-29": {"SPX": -6.0}, "2026-10-30": {"SPX": 0.0}, "2026-11-02": {"SPX": -3.0}}
    made, _ = track.calls(history, track.load({}), DEFAULTS)
    assert [(c["day"], c["side"]) for c in made] == [("2026-10-26", 1), ("2026-10-28", -1), ("2026-11-02", -1)]


def test_weekly_history_and_currencies():
    made, _ = track.calls({"2026-10-02": {"SPX": 3, "USD": 9}, "2026-10-30": {"SPX": 3}}, track.load({}), DEFAULTS)
    assert [(c["id"], c["day"]) for c in made] == [("SPX", "2026-10-02")]


def test_low_data_day_neither_makes_nor_ends_a_call():
    history = {f"2026-10-{d}": {"SPX": 3.0} for d in (26, 27, 28)}
    low = {"2026-10-26": {"SPX": 0.5}, "2026-10-28": {"SPX": 0.5}}
    made, _ = track.calls(history, track.load({"coverage": low}), DEFAULTS)
    assert [c["day"] for c in made] == ["2026-10-27"]


def test_dropping_old_days_makes_no_new_calls():
    extra = track.load({"start": "2026-01-05"})
    made, _ = track.calls({"2026-10-26": {"SPX": 3}, "2026-10-27": {"SPX": 3}}, extra, DEFAULTS)
    assert made == []


def test_holiday_gap_counts_sessions_not_days():
    series = market(path(s5=210), skip=("2026-11-02", "2026-11-05"))
    call = record({DAY: {"SPX": 3}}, {"SPX": series})["done"][0]
    assert call["entry"] == "2026-11-03" and call["res"][0][0] == 5.0
    assert series[series == 210].index[0] == pd.Timestamp("2026-11-11")  # five sessions, eight days


def test_session_listed_without_a_close():
    series = market(path(s5=210))
    series.iloc[21] = NAN  # no close on the first day after the call: enter on the next one
    call = record({DAY: {"SPX": 3}}, {"SPX": series})["done"][0]
    assert call["entry"] == "2026-11-03"


def test_futures_market_is_measured_on_its_fund():
    futures, fund = market(path(s5=300)), market(path(s5=190))
    got = record({DAY: {"XAUUSD": 3}}, {"XAUUSD": futures}, {"GLD": fund})
    assert got["done"][0]["res"][0][0] == -5.0 and got["funds"]["XAUUSD"] == "GLD"
    lost = record({DAY: {"XAUUSD": 3}}, {"XAUUSD": futures})  # no fund prices: wait, never use the futures
    assert lost["done"] == [] and lost["open"][0]["entry"] is None


def test_compared_with_every_market_over_the_same_days():
    history = {DAY: {"SPX": -3}}
    got = record(history, {"SPX": market(path(s5=190)), "NAS100": market(path(s5=220))})
    extra = track.load({})
    made, _ = track.calls(history, extra, DEFAULTS)
    assert len(made) == 1 and got["done"][0]["res"][0][0] == 5.0
    # as if bought: SPX -5%, NAS100 +10%. A Sell is compared with selling both: -(−0.05 + 0.10) / 2 / USUAL
    units = track.pool([track.Closes(market(path(s5=p)), TODAY) for p in (190, 220)], date(2026, 10, 30),
                       date(2026, 11, 9))
    assert units == pytest.approx([-0.05 / USUAL, 0.10 / USUAL])


def many(n, up):
    """n Buy calls on n different days of one steadily moving market."""
    days = pd.bdate_range("2026-06-01", periods=n + 80)
    steps = [100.0]
    for i in range(len(days) - 1):
        steps.append(steps[-1] * (1.01 if i % 3 else 0.995) if up else steps[-1] * (0.99 if i % 3 else 1.005))
    history = {}
    for i in range(n):  # alternate Buy and Neutral, so that every Buy is a new call
        history[str(days[30 + 2 * i].date())] = {"SPX": 3.0}
        history[str(days[31 + 2 * i].date())] = {"SPX": 0.0}
    return history, {"SPX": pd.Series(steps, index=days)}


def test_too_early_until_thirty():
    history, prices = many(29, True)
    row = record(history, prices)["sets"][0]["buy"][0]
    assert row == {"h": 5, "n": 29, "right": None, "avg": None, "all_right": None, "all_avg": None}
    history, prices = many(30, True)
    row = record(history, prices)["sets"][0]["buy"][0]
    assert row["n"] == 30 and row["right"] == 100 and row["all_right"] == 100 and row["avg"] == row["all_avg"] > 0


def test_comparison_uses_every_market_and_sells_for_sell_calls():
    history, prices = many(30, True)
    prices["NAS100"] = many(30, False)[1]["SPX"]  # a second market that falls over the same days
    history = {d: {"SPX": -v["SPX"]} for d, v in history.items()}  # Sell calls on the rising one
    row = record(history, prices)["sets"][0]["sell"][0]
    assert row["right"] == 0 and row["avg"] < 0
    assert row["all_right"] == 50  # selling both: the faller was right, the riser was not
    both = [track.Closes(s, TODAY) for s in prices.values()]
    days = [date.fromisoformat(d) for d, v in history.items() if v["SPX"] < 0]
    want = []
    for day in days:
        k = both[0].entry(day)
        want.append(-sum(track.pool(both, day, both[0].days[k + 5])) / 2)
    assert row["all_avg"] == round(sum(want) / 30, 2)


def test_rules_change_counts_apart_newest_first():
    history = {"2026-10-26": {"SPX": 3}, "2026-10-27": {"NAS100": 3}, "2026-10-28": {"SPX": 3, "US30": 3}}
    now = track.fingerprint(DEFAULTS)
    extra = track.load({"rules": {"2026-10-27": ["old", 2, -2, 0.6], "2026-10-28": [now, 2, -2, 0.6]}})
    made, eras = track.calls(history, extra, DEFAULTS)
    assert eras == ["2026-10-26", "2026-10-28"]  # the day without rules joins the next one
    assert [(c["id"], c["era"]) for c in made] == [("SPX", 0), ("NAS100", 0), ("US30", 1)]
    got = track.record(history, extra, DEFAULTS, {}, {}, TODAY)
    assert [s["from"] for s in got["sets"]] == ["2026-10-28", "2026-10-26"]
    changed = {**DEFAULTS, "weights": {**DEFAULTS["weights"], "rates": 30}}
    assert track.fingerprint(changed) != now


def test_thresholds_of_the_day_decide_the_label():
    extra = track.load({"rules": {DAY: ["a", 4, -4, 0.6]}})
    assert track.calls({DAY: {"SPX": 3.0}}, extra, DEFAULTS)[0] == []


def test_no_look_ahead():
    history = {DAY: {"SPX": 3}}
    series = market(path(s5=190, s10=180, s20=170))
    base = record(history, {"SPX": series})["done"][0]
    # prices before entry (the call's own day included) change the scale, never the % or the direction
    earlier = series.copy()
    earlier.iloc[:21] = [50 + n % 7 for n in range(21)]
    call = record(history, {"SPX": earlier})["done"][0]
    assert [r[0] for r in call["res"]] == [r[0] for r in base["res"]] and call["entry"] == base["entry"]
    # prices after the exit change nothing at all
    later = series.copy()
    later.iloc[-4:] = 999
    assert record(history, {"SPX": later})["done"][0] == base
    # labels after the call change nothing about it
    flipped = {**history, "2026-11-03": {"SPX": -9}, "2026-11-04": {"SPX": 0}}
    assert base in record(flipped, {"SPX": series})["done"]
    # today's unfinished bar is never a close
    early = record(history, {"SPX": series}, today=series.index[26].date())["open"][0]
    assert early["res"] == [None, None, None] and early["n"] == 4
    assert record(history, {"SPX": series}, today=series.index[27].date())["open"][0]["res"][0] == base["res"][0]
    assert record(history, {"SPX": series}, today=date(2026, 11, 2))["open"][0]["entry"] is None


def test_first_possible_result():
    series = market([], day="2026-12-23")
    got = record({"2026-12-23": {"SPX": 3}}, {"SPX": series}, today=date(2026, 12, 24))
    # entry 24 Dec; sessions 28, 29, 30, 31 Dec and 4 Jan (not 25 Dec or 1 Jan); a run sees it on 5 Jan
    assert got["first_due"] == "2027-01-05" and got["open_total"] == 1
    crypto = record({"2026-12-23": {"BTCUSD": 3}}, {"BTCUSD": series}, today=date(2026, 12, 24))
    assert crypto["first_due"] == "2026-12-30"
    assert record({}, {})["first_due"] is None


@pytest.mark.parametrize("shut", [(2026, 12, 25), (2027, 1, 1)])
def test_no_session_is_made_on_a_fixed_holiday(shut):
    day, eve = date(*shut), pd.Timestamp(*shut) - pd.Timedelta(days=1)
    series = pd.Series(100.0, index=pd.bdate_range(end=eve, periods=30))
    # a quote dated on the holiday adds nothing, unless the market is crypto
    q = quote(f"{day} 12:00", 101.0, 100.0, "EURUSD=X")
    assert settle(series, q, day)[0].index[-1] == eve
    assert settle(series, q, day, every_day=True)[0].index[-1] == pd.Timestamp(day)
    # the next quote's previous close never lands on it, listed empty or not
    monday = pd.Timestamp(day) + pd.Timedelta(days=3)
    listed = pd.concat([series, pd.Series([NAN], index=[pd.Timestamp(day)])])
    good = settle(listed, quote(f"{monday.date()} 12:00", 103.0, 102.0), monday.date())[0]
    assert pd.Timestamp(day) not in good.index


def test_close_that_can_never_be_filled():
    series = bars(d18=NAN, d21=100.0, d22=NAN, d23=101.0)
    q = quote("2026-12-23 20:00", 101.0, 99.0)
    good = settle(series, q)[0]
    assert tail(good, 2) == {22: 99.0, 23: 101.0}
    assert sources.lost_closes(series, good, q, TODAY, False)  # the 18th is beyond the quote's reach
    recent = bars(d21=100.0, d22=NAN, d23=101.0)
    assert not sources.lost_closes(recent, settle(recent, q)[0], q, TODAY, False)
    old = pd.concat([pd.Series([NAN], index=[pd.Timestamp("2026-10-01")]), bars(d23=101.0)])
    assert not sources.lost_closes(old, old.dropna(), q, TODAY, False)  # more than 25 sessions ago
    xmas = bars(d24=100.0, d25=NAN, d28=101.0)
    assert not sources.lost_closes(xmas, xmas.dropna(), None, date(2026, 12, 30), False)


def test_live_history_file_carries_on(tmp_path, monkeypatch):
    fakes.install(monkeypatch)
    root = project(tmp_path)
    (root / "state" / "history.json").write_text('{"scores":{"2026-12-22":{"SPX":3.0}}}')
    code, doc = go(root)
    saved = json.loads((root / "state" / "history.json").read_text())
    assert code == 0 and saved["scores"]["2026-12-22"] == {"SPX": 3.0} and saved["start"] == "2026-12-22"
    assert list(saved["rules"]) == list(saved["coverage"]) == ["2026-12-23"]
    assert doc["track"]["since"] == "2026-12-22" and doc["track"]["days"] == 2 and len(doc["track"]["sets"]) == 1
    assert any(c["id"] == "SPX" and c["day"] == "2026-12-22" for c in doc["track"]["open"])
    (root / "state" / "history.json").write_text('{"scores":{},"coverage":3,"rules":{"x":[1]},"start":"soon"}')
    assert go(root)[0] == 0


@pytest.mark.parametrize("how", ["absent", "raise"])
def test_funds_never_affect_prices(tmp_path, monkeypatch, how):
    funds = set(track.FUNDS.values())

    def download(symbols, **kw):
        if how == "raise" and funds & set(symbols):
            raise RuntimeError("bad symbol")
        return fakes.download([s for s in symbols if s not in funds])

    fakes.install(monkeypatch, prices=download)
    code, doc = go(project(tmp_path))
    assert code == 0 and status(doc)["prices"] == "ok" and len(doc["instruments"]) == 56


def test_failure_reason_in_the_note_without_the_url(tmp_path, monkeypatch, caplog):
    def web(url, params=None, **kw):
        if "DF_KEI" in url:
            raise requests.ConnectionError(f"{url}?password=hunter2")
        if "alternative.me" in url:
            return fakes.Response("", 503)
        return fakes.web(url, params=params, **kw)

    fakes.install(monkeypatch, router=web)
    _, doc = go(project(tmp_path))
    notes = {s["id"]: s["note"] for s in doc["sources"]}
    assert "Error (oecd: ConnectionError)." in notes["oecd"] and "Error (fng: HTTP 503)." in notes["fng"]
    assert "hunter2" not in caplog.text + json.dumps(doc["sources"])


def test_tokyo_trades_on_25_december():
    xmas, monday = pd.Timestamp(2026, 12, 25), date(2026, 12, 28)
    series = pd.Series(100.0, index=pd.bdate_range(end=xmas, periods=30))
    series[xmas] = NAN
    q = quote("2026-12-28 05:00", 103.0, 102.0, "^N225", offset=32400)
    tokyo = sources.settle(series, q, monday, False, track.holidays("JP225"))[0]
    assert tokyo[xmas] == 102.0
    assert xmas not in sources.settle(series, q, monday, False, track.holidays("SPX"))[0].index
    assert sources.lost_closes(series, series.dropna(), None, date(2026, 12, 30), False, track.holidays("JP225"))


def test_no_call_is_invented_when_old_days_are_dropped():
    settings = {**DEFAULTS}
    days = {"2027-01-04": {"EURUSD": 3.0, "GBPUSD": 3.0}, "2027-01-05": {"EURUSD": 3.0, "GBPUSD": 3.0},
            "2027-01-06": {"EURUSD": -3.0, "GBPUSD": 3.0}}
    extra = {"coverage": {"2027-01-04": {"EURUSD": 1.0, "GBPUSD": 0.3}}, "rules": {}, "start": "2026-01-01"}
    made = [(c["id"], c["side"], c["day"]) for c in track.calls(days, extra, settings)[0]]
    assert made == [("EURUSD", -1, "2027-01-06")]  # GBPUSD was low data on the oldest day kept: no new call
