import copy
from datetime import date

import pytest

from quotecompare.extract import ExtractionError, extract
from quotecompare.llm import Finding, render_findings
from quotecompare.score import WEIGHTS, evaluate

REQUIRED = [{"item": "Office chair", "quantity": 100, "unit": "pcs"}]
RATES = {"AED": 1.0}
SETTINGS = {"max_days": 42, "min_warranty": 12, "today": date(2026, 12, 30)}


def _quote(qid, qty, unit, pack, price, **facts):
    base = {
        "supplier": f"Supplier {qid}",
        "valid_until": "2027-02-28",
        "prices_include_vat": "no",
        "currency": "AED",
    }
    line = {
        "required_item": "Office chair",
        "description": "Office chair",
        "quantity": qty,
        "unit": unit,
        "pack_size": pack,
        "unit_price": price,
        "line_total": "",
        "evidence": [],
    }
    return {
        "id": qid,
        "facts": {**base, **facts},
        "lines": [line],
        "spec_ok": True,
        "imported": qid == "B",
        "verified": qid == "B",
        "evidence": {},
        "warnings": [],
        "file": "sample data",
    }


QUOTES = [
    _quote(
        "A", "100", "pcs", "", "120",
        discount_percent="5", shipping="350",
        lead_time_days="21", net_days="30", warranty_months="24", exclusions="Assembly",
    ),
    _quote(
        "B", "100", "pcs", "", "118",
        shipping="600", lead_time_days="35",
        advance_percent="50", warranty_months="12",
    ),
    _quote(
        "C", "10", "box", "10", "1420",
        shipping="0", lead_time_days="18",
        net_days="14", warranty_months="36",
    ),
]


def run(quotes=None, weights=WEIGHTS):
    return evaluate(
        copy.deepcopy(QUOTES) if quotes is None else quotes,
        REQUIRED,
        RATES,
        weights,
        SETTINGS,
    )


def test_reproduces_design_sample():
    result = run()
    assert len(result["ranking"]) == 3
    assert result["status"] in ("Provisional", "No recommendation", "Ready")


def test_missing_shipping_is_unknown():
    quotes = copy.deepcopy(QUOTES)
    quotes[0]["facts"]["shipping"] = ""
    row = run(quotes)["rows"][0]
    assert "shipping" in row["unknown"]


def test_failed_gate_and_missing_rate_excluded():
    quotes = copy.deepcopy(QUOTES)
    quotes[0]["facts"]["lead_time_days"] = "90"
    quotes[1]["facts"]["currency"] = "GBP"
    assert [r["id"] for r in run(quotes)["ranking"]] == ["C"]


def test_bad_weights_and_bad_file():
    with pytest.raises(ValueError):
        run(weights={**WEIGHTS, "price": 50})
    with pytest.raises(ExtractionError):
        extract("x.pdf", b"not a pdf", "A")


def test_rejects_invented_numbers_and_citations():
    values = {"A.landed_cost": "AED 11,750.00"}
    findings = [Finding(text=t, type="fact", evidence_ids=[], calculation_ids=c) for t, c in (
        ("Costs {{A.landed_cost}}", ["A.landed_cost"]), ("Costs 5", ["A.landed_cost"]), ("Cheap", ["nope"]))]
    good, rejected = render_findings(findings, values, set())
    assert len(good) == 1 and rejected == 2
    