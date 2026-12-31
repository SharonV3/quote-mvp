import os
import tempfile

os.environ.setdefault("DATABASE_URL", f"sqlite:///{tempfile.mkdtemp()}/test.db")

from fastapi.testclient import TestClient  # noqa: E402

from api import app  # noqa: E402
from quotecompare import llm  # noqa: E402
from quotecompare.db import Comparison, Quotation, Session  # noqa: E402
from quotecompare.score import WEIGHTS  # noqa: E402

client = TestClient(app)


def _seed_aed_comparison():
    required = [{"item": "Office chair", "quantity": 100, "unit": "pcs"}]
    quotes = [
        {
            "id": "A",
            "label": "A",
            "facts": {
                "supplier": "Supplier A",
                "valid_until": "2027-02-28",
                "prices_include_vat": "no",
                "currency": "AED",
                "discount_percent": "5",
                "shipping": "350",
                "lead_time_days": "21",
                "net_days": "30",
                "warranty_months": "24",
                "exclusions": "Assembly",
            },
            "lines": [
                {
                    "required_item": "Office chair",
                    "description": "Office chair",
                    "quantity": "100",
                    "unit": "pcs",
                    "pack_size": "",
                    "unit_price": "120",
                    "line_total": "",
                    "evidence": [],
                }
            ],
            "spec_ok": True,
            "imported": False,
            "verified": False,
            "overrides": [],
            "evidence": {},
            "warnings": [],
            "file": "sample data",
        },
        {
            "id": "B",
            "label": "B",
            "facts": {
                "supplier": "Supplier B",
                "valid_until": "2027-02-28",
                "prices_include_vat": "no",
                "currency": "AED",
                "shipping": "600",
                "lead_time_days": "35",
                "advance_percent": "50",
                "warranty_months": "12",
            },
            "lines": [
                {
                    "required_item": "Office chair",
                    "description": "Office chair",
                    "quantity": "100",
                    "unit": "pcs",
                    "pack_size": "",
                    "unit_price": "118",
                    "line_total": "",
                    "evidence": [],
                }
            ],
            "spec_ok": True,
            "imported": True,
            "verified": True,
            "overrides": [],
            "evidence": {},
            "warnings": [],
            "file": "sample data",
        },
    ]
    with Session() as s:
        c = Comparison(
            title="AED comparison",
            config={
                "base": "AED",
                "required": required,
                "weights": WEIGHTS,
                "max_days": 42,
                "min_warranty": 12,
                "rates": {"AED": 1.0},
                "rate_note": "AED only (FX disabled)",
            },
            quotations=[Quotation(data=q) for q in quotes],
        )
        s.add(c)
        s.commit()
        return c.id


def test_flow(monkeypatch):
    empty = llm.Narrative(summary=[], why=[], trade_offs=[], risks=[], clarification_questions=[])
    monkeypatch.setattr(llm, "narrate", lambda payload: empty)
    cid = _seed_aed_comparison()
    qid = client.get(f"/comparisons/{cid}/status").json()["quotations"][0]["id"]
    url = f"/comparisons/{cid}/evaluate"
    assert client.post(url, json={}).status_code == 409  # not verified yet
    for q in client.get(f"/comparisons/{cid}/status").json()["quotations"]:
        client.post(f"/quotations/{q['id']}/verify",
                    json={"user": "t", "spec_ok": True, "imported": q["label"] == "B"})
    evaluated = client.post(url, json={})
    assert evaluated.status_code == 200
    assert evaluated.json()["headline"] == "Recommended: Supplier A"
    rid = client.post(f"/comparisons/{cid}/reports").json()["id"]
    assert client.get(f"/reports/{rid}/export?format=xlsx").status_code == 200
    client.patch(f"/quotations/{qid}/fields/shipping", json={"value": "400", "reason": "typo", "user": "t"})
    assert client.post(f"/reports/{rid}/approve", json={"user": "t", "decision": "ok then"}).status_code == 409
    assert client.get(f"/quotations/{qid}").json()["overrides"][0]["old"] == "350"
    assert client.delete(f"/comparisons/{cid}").status_code == 204
