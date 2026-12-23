"""The page recomputes scores with the user's weights; prove its maths equals the collector's."""
import json
import random
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from collector import scoring

APP = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(not NODE, reason="node is not installed")


def run_page(cases):
    """cases: [[factors, weights, thresholds]] -> [[score, label, coverage]] from the page's own code."""
    page = (APP / "site" / "index.html").read_text(encoding="utf-8")
    code = re.search(r"/\*SCORING\*/(.*?)/\*END SCORING\*/", page, re.S).group(1)
    code += """
const cases=JSON.parse(require("fs").readFileSync(0,"utf8"));
console.log(JSON.stringify(cases.map(([f,w,t])=>{const r=combine(f,w);return[r.score,labelFor(r.score,t),r.coverage]})));
"""
    done = subprocess.run([NODE, "-e", code], input=json.dumps(cases), capture_output=True, text=True, check=True)
    return json.loads(done.stdout)


def python_answer(factors, weights, thresholds):
    score, coverage = scoring.combine(factors, weights)
    return [score, scoring.label(score, thresholds), coverage]


def sample():
    return json.loads((APP / "sample" / "data.json").read_text(encoding="utf-8"))


def test_matches_stored_scores_with_file_weights():
    data = sample()
    s = data["settings"]
    got = run_page([[i["factors"], s["weights"], s["thresholds"]] for i in data["instruments"]])
    for inst, (score, label, coverage) in zip(data["instruments"], got):
        assert (score, label) == (inst["score"], inst["label"]), inst["id"]
        assert round(coverage, 3) == inst["coverage"], inst["id"]  # the collector stores 3 places


def test_matches_python_with_changed_weights():
    data, rng, cases = sample(), random.Random(7), []
    cats = list(scoring.DEFAULTS["weights"])
    for trial in range(60):
        weights = {c: rng.choice([0, 1, 3, 5, 7, 10, 13, 20, 33, 50]) for c in cats}
        if trial == 0:
            weights = dict.fromkeys(cats, 0)
        buy = rng.choice([0.5, 1, 2, 3.5])
        thresholds = {"strong_buy": buy + 2, "buy": buy, "sell": -buy, "strong_sell": -buy - 1.5}
        cases += [[i["factors"], weights, thresholds] for i in data["instruments"]]
    for case, got in zip(cases, run_page(cases)):
        want = python_answer(*case)
        assert got[:2] == want[:2]
        assert got[2] == pytest.approx(want[2], abs=1e-12)


def test_matches_python_on_awkward_fractions():
    """Fractional points near a rounding edge: both sides must add in the same order."""
    rng, cases = random.Random(11), []
    t = scoring.DEFAULTS["thresholds"]
    for _ in range(4000):
        factors = [{"cat": rng.choice(["technical", "growth", "rates"]), "max": rng.choice([1, 2]),
                    "points": rng.choice([None, -1, 0, 1, 0.14, -0.43, 0.57, 0.71, -0.86, 0.1, 0.2, 0.3]),
                    "na": rng.random() < 0.3}
                   for _ in range(rng.randint(1, 9))]
        cases.append([factors, scoring.DEFAULTS["weights"], t])
    for case, got in zip(cases, run_page(cases)):
        assert got[:2] == python_answer(*case)[:2], case[0]
