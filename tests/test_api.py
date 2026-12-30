import os
import tempfile

os.environ.setdefault("DATABASE_URL", f"sqlite:///{tempfile.mkdtemp()}/test.db")

from fastapi.testclient import TestClient  # noqa: E402

from api import app  # noqa: E402
from quotecompare import llm  # noqa: E402

client = TestClient(app)


def test_flow(monkeypatch):
    empty = llm.Narrative(summary=[], why=[], trade_offs=[], risks=[], clarification_questions=[])
    monkeypatch.setattr(llm, "narrate", lambda payload: empty)
    cid = client.post("/comparisons/sample").json()["id"]
    qid = client.get(f"/comparisons/{cid}/status").json()["quotations"][0]["id"]
    url = f"/comparisons/{cid}/evaluate"
    assert client.post(url, json={}).status_code == 409  # not verified yet
    for q in client.get(f"/comparisons/{cid}/status").json()["quotations"]:
        client.post(f"/quotations/{q['id']}/verify",
                    json={"user": "t", "spec_ok": True, "imported": q["label"] == "B"})
    assert client.post(url, json={}).json()["headline"] == "Provisional: Supplier A"
    rid = client.post(f"/comparisons/{cid}/reports").json()["id"]
    assert client.get(f"/reports/{rid}/export?format=xlsx").status_code == 200
    client.patch(f"/quotations/{qid}/fields/shipping", json={"value": "400", "reason": "typo", "user": "t"})
    assert client.post(f"/reports/{rid}/approve", json={"user": "t", "decision": "ok then"}).status_code == 409
    assert client.get(f"/quotations/{qid}").json()["overrides"][0]["old"] == "350"
    assert client.delete(f"/comparisons/{cid}").status_code == 204
