"""All documents and model output below are synthetic, not real supplier quotations."""
import csv
import io
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from test_api import client

from quotecompare import llm, review
from quotecompare.score import landed_cost

KEY = "k-test-123456"


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)


def quote(ref, total, lead, price, **line):
    facts = [llm.Fact(name=n, value=v, status="found") for n, v in
             (("reference", ref), ("stated_total", total), ("prices_include_vat", "no"), ("vat_rate", "5"))]
    return llm.Quotation(facts=facts, lines=[llm.Line(description=ref, quantity=1, unit_price=price,
                                                     line_total=price, lead_time_days=lead, **line)])


def test_two_quotes_duplicate_totals_and_export(monkeypatch):
    result = llm.Extraction(quotations=[quote("SYN-1", "10", "10", 10), quote("SYN-2", "99", "7", 5)])
    monkeypatch.setattr("api.extract", lambda name, data, label: ({"x:p1:l1": "SYN-1", "x:p2:l1": "SYN-2"}, []))
    monkeypatch.setattr(llm, "extract_quotation", lambda *a: result)
    cid = client.post("/comparisons", json={"title": "s", "required": [
        {"item": "widget", "quantity": 1, "unit": "pcs"}]}).json()["id"]
    send = lambda q="": client.post(f"/comparisons/{cid}/files{q}", files={"files": ("s.pdf", b"x")}).json()
    assert send() == {"errors": []}
    assert "already present" in send()["errors"][0]
    assert send("?reprocess=true") == {"errors": []}
    data = client.get(f"/comparisons/{cid}/export?format=json").json()
    assert [(d["lines"][0]["lead_time_days"], d["facts"]["warranty_months"]) for d in data] == [("10", ""), ("7", "")]
    assert review.reconcile(data[0]) == [] and "does not reconcile" in review.reconcile(data[1])[0]
    rows = list(csv.DictReader(io.StringIO(client.get(f"/comparisons/{cid}/export").text.lstrip("\ufeff"))))
    assert len(rows) == 2 and rows[0]["prices_include_vat"] == "no"


def test_pallet_price_is_not_converted():
    line = llm.Line(required_item="w", unit="pallet", pack_size="50", unit_price=500, quantity=2).model_dump()
    q = {"facts": {"prices_include_vat": "no", "shipping": "0"}, "lines": [line]}
    need = [{"item": "w", "quantity": 100, "unit": "pcs"}]
    assert landed_cost(q, need, 1, False)[0] == 1000
    row = review.rows([{**q, "label": "A"}])[0]
    assert row["unit_price"] == 500 and row["derived_price_per_piece"] == 10
    line.update(unit="pcs", price_basis="per pallet")
    assert landed_cost(q, need, 1, False)[0] is None


def fail(code):
    r = httpx.Response(code, request=httpx.Request("POST", "http://x"), text=KEY)
    return httpx.HTTPStatusError(KEY, request=r.request, response=r)


@pytest.mark.parametrize("code,kind,calls", [(401, "access", 1), (403, "access", 1), (400, "request", 1),
                                             (503, "transient", 3)])
def test_provider_errors(monkeypatch, code, kind, calls):
    seen = []

    def send(*a):
        seen.append(1)
        raise fail(code)
    monkeypatch.setattr(llm, "_send", send)
    with pytest.raises(llm.LLMError) as e:
        llm.narrate({})
    assert (e.value.kind, len(seen)) == (kind, calls) and KEY not in str(e.value)


@pytest.mark.parametrize("key", ["", "gsk_your_key_here", "your-gemini-key-here"])
def test_placeholder_key_sends_nothing(monkeypatch, key):
    monkeypatch.setenv("GEMINI_API_KEY", key)
    monkeypatch.setattr(llm, "_send", lambda *a: pytest.fail("request made"))
    with pytest.raises(llm.LLMError, match="GEMINI_API_KEY"):
        llm.narrate({})


def test_bad_json_is_repaired_once(monkeypatch):
    replies = iter(["nope", "{}", "nope", '{"summary": 1}'])
    monkeypatch.setattr(llm, "_send", lambda *a: next(replies))
    assert llm.narrate({}) == llm.Narrative()
    with pytest.raises(llm.LLMError, match="invalid JSON"):
        llm.narrate({})


def test_health_and_unavailable_ui():
    assert client.get("/health").json() == {"status": "ok"}
    root = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    env["API_URL"] = "http://127.0.0.1:9"
    code = (
        "import requests; from streamlit.testing.v1 import AppTest; "
        "requests.get = lambda *a, **k: (_ for _ in ()).throw(requests.ConnectionError('refused')); "
        "app = AppTest.from_file('app.py').run(timeout=10); "
        "msg = app.error[0].value if app.error else ''; "
        "assert app.error and ('not available' in msg or 'Could not load' in msg or 'refused' in msg.lower())"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_dotenv_loads_before_app_modules():
    source = Path("api.py").read_text(encoding="utf-8")
    assert source.index("load_dotenv()") < source.index("from quotecompare")
