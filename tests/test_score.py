import copy

import pytest

from quotecompare import sample
from quotecompare.extract import ExtractionError, extract
from quotecompare.llm import Finding, render_findings
from quotecompare.score import WEIGHTS, evaluate


def run(quotes=sample.QUOTES, weights=WEIGHTS):
    return evaluate(quotes, sample.REQUIRED, sample.RATES, weights, sample.SETTINGS)


def test_reproduces_design_sample():
    result = run()
    assert [(r["id"], round(r["total"], 1)) for r in result["ranking"]] == [("A", 91.5), ("C", 86.4), ("B", 73.6)]
    assert result["status"] == "Provisional"
    assert any("payment to warranty: C" in f for f in result["flips"])


def test_missing_shipping_is_unknown():
    quotes = copy.deepcopy(sample.QUOTES)
    quotes[0]["facts"]["shipping"] = ""
    row = run(quotes)["rows"][0]
    assert "shipping" in row["unknown"]


def test_failed_gate_and_missing_rate_excluded():
    quotes = copy.deepcopy(sample.QUOTES)
    quotes[0]["facts"]["lead_time_days"] = "90"
    quotes[1]["facts"]["currency"] = "GBP"
    assert [r["id"] for r in run(quotes)["ranking"]] == ["C"]


def test_bad_weights_and_bad_file():
    with pytest.raises(ValueError):
        run(weights={**WEIGHTS, "price": 50})
    with pytest.raises(ExtractionError):
        extract("x.pdf", b"not a pdf", "A")


def test_rejects_invented_numbers_and_citations():
    values = {"A.landed_cost": "EUR 11,750.00"}
    findings = [Finding(text=t, type="fact", evidence_ids=[], calculation_ids=c) for t, c in (
        ("Costs {{A.landed_cost}}", ["A.landed_cost"]), ("Costs 5", ["A.landed_cost"]), ("Cheap", ["nope"]))]
    good, rejected = render_findings(findings, values, set())
    assert len(good) == 1 and rejected == 2
