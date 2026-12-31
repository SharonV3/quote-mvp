import copy
import hashlib
import io
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()  # before quotecompare imports; real environment variables win

from fastapi import Depends, FastAPI, HTTPException, Response, UploadFile
from openpyxl import Workbook
from pydantic import BaseModel, Field

from quotecompare import llm, report, review, sample
from quotecompare.db import AuditEvent, Base, Comparison, Quotation, Report, Session, engine
from quotecompare.extract import MAX_BYTES, ExtractionError, extract
from quotecompare.score import WEIGHTS

Base.metadata.create_all(engine)
FILES = Path(os.getenv("FILE_DIR", "data/files"))
app = FastAPI(title="Quotation comparison")

CURRENCY = "AED"


@app.get("/health")
def health():
    return {"status": "ok"}


class Item(BaseModel):
    item: str = Field(min_length=1)
    quantity: float = Field(gt=0)
    unit: str


class NewComparison(BaseModel):
    title: str
    base: str = CURRENCY
    required: list[Item] = Field(min_length=1)
    weights: dict[str, int] = WEIGHTS
    max_days: int = 42
    min_warranty: int = 12


class Change(BaseModel):
    value: str
    reason: str = Field(min_length=3)
    user: str = Field(min_length=1)


class Verify(BaseModel):
    user: str = Field(min_length=1)
    imported: bool = False
    spec_ok: bool = False


class EvaluateRequest(BaseModel):
    rates: dict[str, float] = Field(default_factory=dict)
    rate_note: str = ""


class Approval(BaseModel):
    user: str = Field(min_length=1)
    decision: str = Field(min_length=3)


def db():
    with Session() as session:
        yield session


def get(s, model, key):
    row = s.get(model, key)
    if row is None:
        raise HTTPException(404, f"{model.__name__} not found")
    return row


def changed(s, comparison, action):
    """Audit a change, mark reports out of date and commit."""
    for r in comparison.reports:
        r.stale = True
    s.add(AuditEvent(comparison_id=comparison.id, action=action))
    s.commit()


def verified_quotes(comparison):
    quotes = [{**q.data, "id": q.data["label"]} for q in comparison.quotations]
    if len(quotes) < 2 or not all(q.get("verified") for q in quotes):
        raise HTTPException(409, "At least two quotations are needed, all verified.")
    return quotes


def aed_config(config):
    cfg = dict(config or {})
    cfg["base"] = CURRENCY
    cfg["rates"] = {CURRENCY: 1.0}
    cfg["rate_note"] = "AED only (FX disabled)"
    return cfg


@app.post("/comparisons", status_code=201)
def create(body: NewComparison, s=Depends(db)):
    if set(body.weights) != set(WEIGHTS) or sum(body.weights.values()) != 100 or min(body.weights.values()) < 0:
        raise HTTPException(422, "Weights must cover all criteria, be non-negative and total 100.")
    payload = body.model_dump(exclude={"title"})
    payload["base"] = CURRENCY
    c = Comparison(title=body.title, config={**payload, "rates": {CURRENCY: 1.0}, "rate_note": "AED only (FX disabled)"})
    s.add(c)
    s.flush()
    changed(s, c, "created")
    return {"id": c.id}


@app.post("/comparisons/sample", status_code=201)
def create_sample(s=Depends(db)):
    c = Comparison(
        title="Invented sample",
        config={
            "base": CURRENCY,
            "required": sample.REQUIRED,
            "weights": WEIGHTS,
            "max_days": 42,
            "min_warranty": 12,
            "rates": {CURRENCY: 1.0},
            "rate_note": "AED only (FX disabled)",
        },
    )
    c.quotations = [Quotation(data={**q, "label": q["id"], "overrides": []}) for q in sample.QUOTES]
    s.add(c)
    s.flush()
    changed(s, c, "sample created")
    return {"id": c.id}


@app.post("/comparisons/{cid}/files")
def upload(cid: int, files: list[UploadFile], reprocess: bool = False, s=Depends(db)):
    c = get(s, Comparison, cid)
    errors = []
    added_labels = []
    for file in files:
        content = file.file.read(MAX_BYTES + 1)
        if len(content) > MAX_BYTES:
            errors.append(f"{file.filename}: file exceeds maximum size of {MAX_BYTES} bytes.")
            continue
        digest = hashlib.sha256(content).hexdigest()
        old = [q for q in c.quotations if q.data.get("sha256") == digest]
        if old and not reprocess:
            errors.append(f"{file.filename}: already present, so the earlier extraction is kept. "
                          "Tick 'Process again' to replace it (corrections are lost).")
            continue
        used = {q.data["label"] for q in c.quotations if q not in old}
        free = [x for x in "ABCDEFGHIJ" if x not in used]
        try:
            if not free:
                raise ExtractionError("A comparison holds at most 10 quotations.")
            blocks, warnings = extract(file.filename, content, digest[:6])
            found_quotes = llm.extract_quotation(blocks, [i["item"] for i in c.config["required"]]).quotations
            if len(found_quotes) > len(free):
                raise ExtractionError("A comparison holds at most 10 quotations.")
        except (ExtractionError, RuntimeError) as exc:
            errors.append(f"{file.filename}: {exc}")
            continue
        folder = FILES / str(cid)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / digest).write_bytes(content)  # never use the supplier's file name as a path
        for q in old:
            c.quotations.remove(q)
        for label, result in zip(free, found_quotes):
            c.quotations.append(Quotation(data=record(label, file.filename, digest, blocks, warnings, result,
                                                      len(found_quotes))))
            added_labels.append(label)
    if added_labels:
        changed(s, c, f"uploaded {', '.join(added_labels)}")
    return {"errors": errors}


def record(label, filename, digest, blocks, file_warnings, result, count):
    warnings, found = list(file_warnings), {f.name: f for f in result.facts}
    if count > 1:
        warnings.append(f"This file was split into {count} quotations: check each item is in the right one.")
    if result.split_uncertain:
        warnings.append("The split between quotations is uncertain. Review against the source.")
    cited = set()
    for f in result.facts:
        ev = list(f.evidence or [])
        val = f.value or ""
        cited.update(ev)
        if f.status not in ("found", "not_stated"):
            warnings.append(f"{f.name} is {f.status}: check the source.")
        if not set(ev) <= blocks.keys() or (val and not ev):
            warnings.append(f"{f.name}: missing or invalid citation.")
    for n, line in enumerate(result.lines, 1):
        ev = list(line.evidence or [])
        cited.update(ev)
        if not ev or not set(ev) <= blocks.keys():
            warnings.append(f"Line {n}: missing or invalid citation.")
    ref_fact = found.get("reference")
    ref = (ref_fact.value or "") if ref_fact is not None else ""
    if ref and not any(ref in text for text in blocks.values()):
        warnings.append("Quote reference was not found verbatim in the source.")
    statuses = {n: found[n].status if n in found else "not_stated" for n in llm.FACTS}
    return {
        "label": label, "file": filename, "sha256": digest, "warnings": warnings, "overrides": [],
        "evidence": {k: v for k, v in blocks.items() if k in cited},
        "source": blocks, "statuses": statuses, "lines": [x.model_dump() for x in result.lines],
        # ambiguous and conflicting values are kept for review, with their status
        "facts": {
            n: (found[n].value or "") if n in found and statuses[n] != "not_stated" else ""
            for n in llm.FACTS
        },
        "cites": {f.name: list(f.evidence or []) for f in result.facts},
    }


@app.get("/comparisons/{cid}/export")
def export_data(cid: int, format: str = "csv", s=Depends(db)):
    quotes = [q.data for q in get(s, Comparison, cid).quotations]
    if format == "json":
        return [{k: v for k, v in q.items() if k != "source"} for q in quotes]
    if format != "csv":
        raise HTTPException(422, "Format must be csv or json.")
    if not quotes:
        raise HTTPException(409, "Upload a quotation first.")
    return Response(review.to_csv(quotes), media_type="text/csv; charset=utf-8")


@app.get("/comparisons/{cid}/status")
def status(cid: int, s=Depends(db)):
    c = get(s, Comparison, cid)
    cfg = aed_config(c.config)
    return {
        "title": c.title,
        "config": cfg,
        "quotations": [
            {"id": q.id, "label": q.data["label"], "verified": q.data.get("verified", False)}
            for q in c.quotations
        ],
        "reports": [{"id": r.id, "stale": r.stale, "approval": r.approval} for r in c.reports],
    }


@app.get("/quotations/{qid}")
def quotation(qid: int, s=Depends(db)):
    data = get(s, Quotation, qid).data
    return {**data, "warnings": data["warnings"] + review.reconcile(data)}


def edit(s, qid, action, apply):
    q = get(s, Quotation, qid)
    data = copy.deepcopy(q.data)  # reassign so SQLAlchemy sees the JSON change
    apply(data)
    q.data = data
    changed(s, get(s, Comparison, q.comparison_id), f"{action} {data['label']}")
    return {"ok": True, "id": q.id, "label": data["label"]}


@app.patch("/quotations/{qid}/fields/{name}")
def correct(qid: int, name: str, body: Change, s=Depends(db)):
    if name not in llm.FACTS:
        raise HTTPException(422, "Unknown field.")

    def apply(data):
        data["overrides"].append({"field": name, "old": data["facts"].get(name, ""), **body.model_dump(),
                                  "at": datetime.now(timezone.utc).isoformat()})
        data["facts"][name] = body.value
        data.setdefault("statuses", {})[name] = "found" if body.value else "not_stated"
        data["verified"] = False
    return edit(s, qid, f"{body.user} corrected {name} on", apply)


@app.put("/comparisons/{cid}/line-matches")
def line_matches(cid: int, body: dict[int, list[llm.Line]], s=Depends(db)):
    ids = {q.id for q in get(s, Comparison, cid).quotations}
    if not body.keys() <= ids:
        raise HTTPException(404, "Quotation is not part of this comparison.")
    results = []
    for qid, lines in body.items():
        results.append(edit(s, qid, "lines changed on",
                            lambda d: d.update(lines=[x.model_dump() for x in lines], verified=False)))
    return {"updated": results}


@app.post("/quotations/{qid}/verify")
def verify(qid: int, body: Verify, s=Depends(db)):
    return edit(s, qid, f"{body.user} verified",
                lambda d: d.update(verified=True, imported=body.imported, spec_ok=body.spec_ok))


@app.delete("/quotations/{qid}", status_code=204)
def delete_quotation(qid: int, s=Depends(db)):
    q = get(s, Quotation, qid)
    c = get(s, Comparison, q.comparison_id)
    label = q.data.get("label", str(qid))
    s.delete(q)
    changed(s, c, f"deleted {label}")
    return Response(status_code=204)


@app.post("/comparisons/{cid}/evaluate")
def run_evaluation(cid: int, body: EvaluateRequest | None = None, s=Depends(db)):
    c = get(s, Comparison, cid)
    cfg = aed_config(c.config)
    if cfg != c.config:
        c.config = cfg
        changed(s, c, "normalized currency to AED")
    return report.assess(cfg, verified_quotes(c))


@app.post("/comparisons/{cid}/reports", status_code=201)
def make_report(cid: int, s=Depends(db)):
    c = get(s, Comparison, cid)
    cfg = aed_config(c.config)
    try:
        body, table = report.write(cfg, verified_quotes(c))
    except RuntimeError as exc:
        raise HTTPException(502, str(exc))
    r = Report(body=body, table=table)
    c.reports.append(r)
    s.add(AuditEvent(comparison_id=cid, action="report generated"))
    s.commit()
    return {"id": r.id, "body": body}


@app.post("/reports/{rid}/approve")
def approve(rid: int, body: Approval, s=Depends(db)):
    r = get(s, Report, rid)
    if r.stale or r.approval:
        raise HTTPException(409, "Report is out of date or already approved.")
    r.approval = f"{body.user} at {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC: {body.decision}"
    s.add(AuditEvent(comparison_id=r.comparison_id, action=f"report {rid} approved by {body.user}"))
    s.commit()
    return {"id": r.id, "approval": r.approval}


@app.get("/reports/{rid}/export")
def export(rid: int, format: str = "md", s=Depends(db)):
    r = get(s, Report, rid)
    note = ("OUT OF DATE. " if r.stale else "") + (r.approval or "DRAFT, not approved")
    if format == "md":
        return Response(f"{note}\n\n{r.body}", media_type="text/markdown")
    if format != "xlsx":
        raise HTTPException(422, "Format must be md or xlsx.")
    book = Workbook()
    ids = list(r.table or {})
    measures = list(r.table[ids[0]]) if ids else []
    rows = [
        ["Approval", note],
        ["Measure", *ids],
        *[[m, *(r.table.get(i, {}).get(m, "") for i in ids)] for m in measures],
    ]
    for row in rows:  # block spreadsheet formula injection
        book.active.append(["'" + str(x) if str(x).startswith(("=", "+", "-", "@")) else str(x) for x in row])
    buffer = io.BytesIO()
    book.save(buffer)
    return Response(buffer.getvalue(),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@app.delete("/comparisons/{cid}", status_code=204)
def delete(cid: int, s=Depends(db)):
    c = get(s, Comparison, cid)
    s.add(AuditEvent(comparison_id=cid, action="deleted"))
    s.flush()
    s.delete(c)
    s.commit()
    shutil.rmtree(FILES / str(cid), ignore_errors=True)
    return Response(status_code=204)