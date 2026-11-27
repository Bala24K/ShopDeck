"""
Regression gate over the category evaluation suites (no DB).

These suites were also used during development to find bugs, so passing
them says nothing about accuracy on unseen listings; they guard against
regressions. The invariants below must hold regardless of tuning.
"""
from pathlib import Path

import pytest

from app.evaluation.discovery_eval import DATA, run


@pytest.fixture(scope="module")
def report():
    return run(sorted(DATA.glob("*.json")))


def test_all_three_required_suites_exist(report):
    assert {s["suite"] for s in report["suites"]} >= {"fashion", "electronics", "footwear"}
    assert all("pending independent human verification" in s["ground_truth_status"] for s in report["suites"])


@pytest.mark.parametrize("suite", ["fashion", "electronics", "footwear"])
def test_invariants(report, suite):
    s = next(x for x in report["suites"] if x["suite"] == suite)
    assert s["listings"]["attributes"]["wrong_values"] == 0          # never a confidently wrong value
    assert s["hard_filters"]["excluded_precision"] in (None, 1.0)      # never exclude on a non-contradiction
    assert s["hard_filters"]["match_precision"] in (None, 1.0)         # never claim a full match that isn't
    assert s["matching"]["same_product_precision"] in (None, 1.0)      # never merge different products
    assert s["reviews"]["quote_attribution_correct"] == s["reviews"]["quotes_checked"]
    assert s["queries"]["category_accuracy"] >= 0.85
    assert s["units"]["accuracy"] == 1.0
