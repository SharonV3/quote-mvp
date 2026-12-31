"""Invented sample from the design document. Not real suppliers."""
from datetime import date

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