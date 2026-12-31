import copy
import hashlib
import io
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()  # before quotecompare imports; real environment variables win

from fastapi import Depends, FastAPI, HTTPException, Response, UploadFile
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from pydantic import BaseModel, Field

from quotecompare import llm, report, review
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


def verified_quotes(comparison, material=None):
    quotes = [{**q.data, "id": q.data["label"]} for q in comparison.quotations]
    if material:
        base_req = (comparison.config or {}).get("required") or []
        quotes = [q for q in quotes if report.infer_material_group(q, base_req) == material]
    if len(quotes) < 2 or not all(q.get("verified") for q in quotes):
        raise HTTPException(409, f"At least two verified quotations are needed for {material or 'comparison'}.")
    return quotes


def aed_config(config):
    cfg = dict(config or {})
    cfg["base"] = CURRENCY
    cfg["rates"] = {CURRENCY: 1.0}
    cfg["rate_note"] = "AED only (FX disabled)"
    return cfg


def _parse_aed_number(val):
    if isinstance(val, (int, float)):
        return float(val)
    if not isinstance(val, str):
        return None
    cleaned = val.replace("AED", "").replace(",", "").strip()
    if re.fullmatch(r"-?\d+(\.\d+)?", cleaned):
        return float(cleaned)
    return None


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
            {
                "id": q.id,
                "label": q.data["label"],
                "verified": q.data.get("verified", False),
                "material": report.infer_material_group(q.data, cfg.get("required") or []),
            }
            for q in c.quotations
        ],
        "reports": [
            {
                "id": r.id,
                "stale": r.stale,
                "approval": r.approval,
                "material": (r.table or {}).get("_material", "Comparison"),
            }
            for r in c.reports
        ],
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
    all_quotes = [{**q.data, "id": q.data["label"]} for q in c.quotations]
    grouped = report.group_quotes_by_material(cfg, all_quotes)

    evaluations = {}
    for mat, (grp_cfg, grp_quotes) in grouped.items():
        if len(grp_quotes) >= 2 and all(q.get("verified") for q in grp_quotes):
            evaluations[mat] = report.assess(grp_cfg, grp_quotes)

    if not evaluations:
        raise HTTPException(409, "No material group has at least two verified quotations.")

    if len(evaluations) == 1:
        only_mat, only_eval = next(iter(evaluations.items()))
        return {**only_eval, "material": only_mat, "groups": evaluations}
    return {"groups": evaluations}


@app.post("/comparisons/{cid}/reports", status_code=201)
def make_report(cid: int, s=Depends(db)):
    c = get(s, Comparison, cid)
    cfg = aed_config(c.config)
    all_quotes = [{**q.data, "id": q.data["label"]} for q in c.quotations]
    grouped = report.group_quotes_by_material(cfg, all_quotes)

    created = []
    for mat, (grp_cfg, grp_quotes) in grouped.items():
        if len(grp_quotes) < 2 or not all(q.get("verified") for q in grp_quotes):
            continue
        try:
            body, table = report.write(grp_cfg, grp_quotes)
        except RuntimeError as exc:
            raise HTTPException(502, str(exc))
        tagged_body = f"<!-- material: {mat} -->\n\n{body}"
        r = Report(body=tagged_body, table={"_material": mat, **table})
        c.reports.append(r)
        s.flush()
        created.append({"id": r.id, "material": mat, "body": body})

    if not created:
        raise HTTPException(409, "No material group has at least two verified quotations.")

    s.add(AuditEvent(comparison_id=cid, action=f"reports generated ({', '.join(x['material'] for x in created)})"))
    s.commit()
    return {"id": created[0]["id"], "body": created[0]["body"], "reports": created}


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

    table = dict(r.table or {})
    material = str(table.pop("_material", "Comparison"))
    safe_material = re.sub(r"[\\/*?:\[\]]", "_", material).strip() or "Comparison"
    sheet_title = f"{safe_material}_Comparison"[:31]

    book = Workbook()
    ws = book.active
    ws.title = sheet_title

    ids = list(table.keys())
    measures = list(table[ids[0]].keys()) if ids else []
    total_cols = max(2, 1 + len(ids))

    navy = PatternFill("solid", fgColor="1F4E78")
    sub_fill = PatternFill("solid", fgColor="D9E1F2")
    thin = Side(border_style="thin", color="BFBFBF")
    grid = Border(left=thin, right=thin, top=thin, bottom=thin)

    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=total_cols)
    ws["A1"] = f"{material} Comparison — Report #{rid}"
    ws["A1"].font = Font(bold=True, size=14, color="1F4E78")

    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=total_cols)
    ws["A2"] = f"Currency: {CURRENCY} | Status: {note}"
    ws["A2"].font = Font(italic=True, size=10)

    headers = ["Criteria / Measure", *ids]
    for col_idx, h in enumerate(headers, start=1):
        cell = ws.cell(row=4, column=col_idx, value=h)
        cell.fill = navy
        cell.font = Font(bold=True, color="FFFFFF", size=11)
        cell.border = grid
        cell.alignment = Alignment(horizontal="center" if col_idx > 1 else "left", vertical="center", wrap_text=True)

    for row_idx, m in enumerate(measures, start=5):
        m_cell = ws.cell(row=row_idx, column=1, value=m)
        m_cell.font = Font(bold=True, size=10)
        m_cell.fill = sub_fill
        m_cell.border = grid
        m_cell.alignment = Alignment(vertical="center", wrap_text=True)

        for col_idx, qid in enumerate(ids, start=2):
            raw = table.get(qid, {}).get(m, "")
            text = str(raw)
            num = _parse_aed_number(raw) if any(k in m.lower() for k in ("cost", "price", "total", "shipping")) else None
            if num is not None:
                cell = ws.cell(row=row_idx, column=col_idx, value=num)
                cell.number_format = '"AED "#,##0.00'
            else:
                safe = "'" + text if text.startswith(("=", "+", "-", "@")) else text
                cell = ws.cell(row=row_idx, column=col_idx, value=safe)
            cell.border = grid
            cell.alignment = Alignment(horizontal="right" if num is not None else "left", vertical="center", wrap_text=True)

    for col_idx in range(1, total_cols + 1):
        letter = get_column_letter(col_idx)
        widest = max(
            (len(str(ws.cell(row=row, column=col_idx).value or "")) for row in range(4, ws.max_row + 1)),
            default=14,
        )
        ws.column_dimensions[letter].width = min(max(widest + 5, 18), 42)

    ws.freeze_panes = "B5"
    buffer = io.BytesIO()
    book.save(buffer)
    return Response(
        buffer.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{safe_material}_Comparison_report_{rid}.xlsx"'},
    )


@app.delete("/reports/{rid}", status_code=204)
def delete_report(rid: int, s=Depends(db)):
    r = get(s, Report, rid)
    cid = r.comparison_id
    s.delete(r)
    s.add(AuditEvent(comparison_id=cid, action=f"deleted report {rid}"))
    s.commit()
    return Response(status_code=204)


@app.delete("/comparisons/{cid}", status_code=204)
def delete(cid: int, s=Depends(db)):
    c = get(s, Comparison, cid)
    s.add(AuditEvent(comparison_id=cid, action="deleted"))
    s.flush()
    s.delete(c)
    s.commit()
    shutil.rmtree(FILES / str(cid), ignore_errors=True)
    return Response(status_code=204)