"""The whole run against fake hosts: isolation, state, exit codes, secrets."""
import json
import logging
from datetime import timedelta
from pathlib import Path

import requests

from collector import run

from . import fakes

APP = Path(__file__).resolve().parent.parent
ENV = {"MYFXBOOK_EMAIL": "me@example.test", "MYFXBOOK_PASSWORD": "s3cret-pass"}


def project(tmp_path):
    """An empty project: never the real state/ or settings, which change once the dashboard is live."""
    (tmp_path / "state").mkdir()
    (tmp_path / "config").mkdir()
    for name in ("history", "cot", "oecd", "fred", "options", "calendar", "gpr", "fng"):
        (tmp_path / "state" / f"{name}.json").write_text("{}\n")
    (tmp_path / "config" / "settings.json").write_text("{}")
    return tmp_path


def go(root, env=None, days=0):
    code = run.main(root=root, env=env or {}, now=fakes.NOW + timedelta(days=days))
    path = root / "site" / "data.json"
    doc = json.loads(path.read_text(), parse_constant=lambda c: 1 / 0) if path.exists() else None
    return code, doc


def status(doc):
    return {s["id"]: s["status"] for s in doc["sources"]}


def snapshot(root):
    return {p.name: p.read_bytes() for p in [*(root / "state").iterdir(), root / "site" / "data.json"]}


def down(url, **kw):
    raise requests.ConnectionError(f"cannot reach {url} {kw.get('params')}")


def test_good_run_then_same_day_again(tmp_path, monkeypatch):
    fakes.install(monkeypatch)
    root = project(tmp_path)
    code, doc = go(root)
    assert code == 0 and doc["sample"] is False and len(doc["instruments"]) == 56
    assert status(doc) == {**{k: "ok" for k in ("prices", "cot", "oecd", "eurostat", "fred", "options",
                                                 "calendar", "gpr", "fng")}, "myfxbook": "off"}
    assert [c["impact"] for c in doc["calendar"]] == ["High"]
    first = snapshot(root)
    code, doc = go(root)
    assert code == 0 and doc["history"]["dates"] == ["2026-12-23"]
    for name in ("history.json", "calendar.json", "options.json"):
        assert snapshot(root)[name] == first[name], name
    assert len(json.loads(first["calendar.json"])["rows"]) == 1


def test_every_extra_source_down_uses_stored_copies(tmp_path, monkeypatch):
    fakes.install(monkeypatch)
    root = project(tmp_path)
    go(root)
    fakes.install(monkeypatch, router=down)
    code, doc = go(root, days=1)
    assert code == 0
    got = status(doc)
    assert {got[k] for k in ("cot", "oecd", "eurostat", "fred", "calendar", "gpr", "fng")} == {"stale"}
    assert len(doc["history"]["dates"]) == 2
    # later the daily sources are past their limits and say so; the weekly ones are still inside
    code, doc = go(root, days=5)
    got = status(doc)
    assert code == 0 and got["fng"] == "failed" and got["cot"] == "stale" and doc["gauges"]["crypto_fng"] is None


def test_nothing_stored_and_every_source_down(tmp_path, monkeypatch):
    def html(url, **kw):
        return fakes.Response("<html>blocked</html>")

    fakes.install(monkeypatch, router=html)
    root = project(tmp_path)
    code, doc = go(root)
    assert code == 0
    assert {status(doc)[k] for k in ("cot", "oecd", "eurostat", "fred", "calendar", "gpr", "fng")} == {"failed"}
    gold = next(i for i in doc["instruments"] if i["id"] == "XAUUSD")
    assert all(f["points"] is None for f in gold["factors"] if f["cat"] in ("positioning", "growth", "risk"))
    assert gold["score"] is not None and gold["coverage"] < 1
    assert doc["gauges"]["gpr"] is None


def test_too_few_prices_writes_nothing(tmp_path, monkeypatch):
    fakes.install(monkeypatch)
    root = project(tmp_path)
    go(root)
    before = snapshot(root)
    fakes.install(monkeypatch, prices=lambda symbols, **kw: fakes.download(symbols[:20]) if len(symbols) > 60
                  else fakes.download([]))
    code, _ = go(root, days=1)
    assert code == 1 and snapshot(root) == before

    def boom(symbols, **kw):
        raise RuntimeError("yahoo")

    fakes.install(monkeypatch, prices=boom)
    assert go(root, days=1)[0] == 1 and snapshot(root) == before


def test_corrupt_and_missing_state(tmp_path, monkeypatch, caplog):
    fakes.install(monkeypatch, router=down)
    root = project(tmp_path)
    (root / "state" / "history.json").write_text("{not json")
    (root / "state" / "cot.json").write_text('{"data": {"099741": [["yesterday", 1]]}}')
    (root / "state" / "options.json").write_text('[1, 2]')
    (root / "state" / "calendar.json").write_text('{"rows": [{"t": 5}], "fetched": 7}')
    (root / "state" / "oecd.json").write_text('{"data": {"USD": 3}}')
    (root / "state" / "gpr.json").unlink()
    with caplog.at_level(logging.WARNING):
        code, doc = go(root)
    assert code == 0 and doc["history"]["dates"] == ["2026-12-23"]
    for name in ("history.json", "cot.json", "options.json", "calendar.json", "oecd.json", "gpr.json"):
        assert name in caplog.text, name


def test_myfxbook_used_and_password_never_leaks(tmp_path, monkeypatch, caplog):
    seen = []
    fakes.install(monkeypatch, router=lambda url, **kw: seen.append(url) or fakes.web(url, **kw))
    root = project(tmp_path)
    code, doc = go(root, env=ENV)
    pair = next(i for i in doc["instruments"] if i["id"] == "EURUSD")
    crowd = next(f for f in pair["factors"] if f["id"] == "retail.crowd")
    assert status(doc)["myfxbook"] == "ok" and (crowd["points"], crowd["max"]) == (-2, 2)
    assert any(u.endswith("get-community-outlook.json?session=abc%2F123") for u in seen)
    assert any("logout.json" in u for u in seen)

    def leaky(url, params=None, **kw):
        if "myfxbook" in url:
            raise requests.ConnectionError(f"{url}?password={params['password']}")
        return fakes.web(url, params=params, **kw)

    fakes.install(monkeypatch, router=leaky)
    with caplog.at_level(logging.DEBUG, logger="collector"):
        code, doc = go(root, env=ENV)
    assert code == 0 and status(doc)["myfxbook"] == "stale"
    everything = caplog.text + "".join(v.decode() for v in snapshot(root).values())
    assert "s3cret" not in everything and "me@example" not in everything


def test_settings_bad_values_fall_back(tmp_path, caplog):
    path = tmp_path / "s.json"
    path.write_text(json.dumps({"weights": {"technical": -1, "rates": 50, "nope": 1}, "thresholds": {"buy": 9},
                                "low_data_coverage": "x", "options_contrarian": 1, "hidden": ["EURUSD", "ZZZ"]}))
    with caplog.at_level(logging.WARNING):
        s = run.load_settings(path)
    assert s["weights"]["technical"] == 25 and s["weights"]["rates"] == 50
    assert s["thresholds"] == run.DEFAULTS["thresholds"] and s["low_data_coverage"] == 0.6
    assert s["options_contrarian"] is False and s["hidden"] == ["EURUSD"]
    assert caplog.text.count("settings:") >= 5
    path.write_text("{oops")
    assert run.load_settings(path) == run.DEFAULTS
    caplog.clear()
    path.write_text('{"weights": {"technical": 1e999, "rates": 1' + "0" * 400 + '}, "wieghts": {}}')
    assert run.load_settings(path) == run.DEFAULTS and "wieghts" in caplog.text
    caplog.clear()
    run.load_settings(APP / "config" / "settings.json")  # the shipped file, or his edit of it, is valid
    assert "settings" not in caplog.text


def test_no_nan_in_json():
    assert run.to_json({"a": float("nan"), "b": [float("inf"), 1.5]}) == '{"a":null,"b":[null,1.5]}'


def test_settings_from_before_still_load(tmp_path):
    path = tmp_path / "s.json"
    path.write_text('{"weights": {"flows": 15, "rates": 30}, "hidden": ["NIFTY", "EURUSD"]}')
    s = run.load_settings(path)
    assert s["weights"] == {**run.DEFAULTS["weights"], "rates": 30} and s["hidden"] == ["EURUSD"]
