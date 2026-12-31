"""Build the comparison table and the validated report."""
import re
from datetime import date

from . import llm
from .score import evaluate


def _clean_label(value, fallback="Not stated in quote"):
    if value is None:
        return fallback
    text = str(value).strip()
    if not text or text.lower() in {"unknown", "none", "n/a", "na"}:
        return fallback
    return text


def infer_material_group(quote, required_items=None):
    """Infer a normalized material bucket from a quote's lines, facts, or file name."""
    lines = quote.get("lines") or []
    facts = quote.get("facts") or {}
    file_name = str(quote.get("file") or "")

    text_blobs = [file_name, str(facts.get("supplier") or "")]
    for ln in lines:
        text_blobs.extend([
            str(ln.get("required_item") or ""),
            str(ln.get("description") or ""),
            str(ln.get("item") or ""),
            str(ln.get("unit") or ""),
        ])
    blob = " ".join(text_blobs).lower()

    if any(k in blob for k in ("bitumen", "rbe", "rheoseal", "igolflex", "weberdry", "ducoat", "drum")):
        return "RBE"
    if any(k in blob for k in ("tile", "tiles", "ceramic", "porcelain", "vitrified", "mosaic")):
        return "Tiles"

    for req in required_items or []:
        name = str(req.get("item") or "").strip()
        if name and name.lower() in blob:
            return re.sub(r"\s+", " ", name).title()

    return "Unclassified"


def group_quotes_by_material(config, quotes):
    """Return {material_name: (group_config, group_quotes)}."""
    base_req = (config or {}).get("required") or []
    buckets = {}
    for q in quotes or []:
        mat = infer_material_group(q, base_req)
        buckets.setdefault(mat, []).append(q)

    grouped = {}
    for mat, grp_quotes in buckets.items():
        grp_cfg = dict(config or {})
        if mat != "Unclassified":
            matched_req = [
                r for r in base_req
                if mat.lower() in str(r.get("item") or "").lower()
            ]
            if matched_req:
                grp_cfg["required"] = matched_req
            else:
                sample_unit = next(
                    (str(ln.get("unit")) for q in grp_quotes for ln in (q.get("lines") or []) if ln.get("unit")),
                    (base_req[0]["unit"] if base_req else "unit"),
                )
                sample_qty = next(
                    (float(ln["quantity"]) for q in grp_quotes for ln in (q.get("lines") or []) if ln.get("quantity") is not None),
                    (base_req[0]["quantity"] if base_req else 1.0),
                )
                grp_cfg["required"] = [{"item": mat, "quantity": sample_qty, "unit": sample_unit}]
        grouped[mat] = (grp_cfg, grp_quotes)
    return grouped


def _fallback_sections(a, quotes):
    suppliers = [f"{qid} ({row['Supplier']})" for qid, row in a["table"].items()]
    supplier_list = ", ".join(suppliers) if suppliers else "the submitted quotations"
    recommended = a["recommended"]
    winner_name = a["table"][recommended]["Supplier"] if recommended else None

    if winner_name:
        summary = [f"- {a['headline']} across {supplier_list}."]
        why = [f"- {recommended} ({winner_name}) leads on weighted AED evaluation."]
    else:
        summary = [f"- Reviewed {len(quotes)} quotations ({supplier_list}); final award is pending complete line/term verification."]
        why = ["- One or more quotations are missing matched lines, validity dates, delivery days, or warranty terms."]

    trade_offs = []
    risks = []
    for qid, row in a["table"].items():
        sup = row["Supplier"]
        if row["Landed cost"] == "Pending review":
            risks.append(f"- {qid} ({sup}): Landed cost could not be finalized yet; confirm quantity, unit, and VAT basis.")
        if row["Warranty (months)"] == "Not stated in quote":
            trade_offs.append(f"- {qid} ({sup}): Warranty duration was not stated in the quotation.")
        if row["Delivery (days)"] == "Not stated in quote":
            risks.append(f"- {qid} ({sup}): Lead time / delivery schedule needs confirmation before PO issuance.")

    return {
        "summary": summary,
        "why": why,
        "trade_offs": trade_offs or ["- Compare payment credit terms, exclusions, and VAT handling side by side before award."],
        "risks": risks or ["- Verify quote validity dates and site delivery terms prior to final approval."],
    }


def assess(config, quotes):
    settings = {"max_days": config["max_days"], "min_warranty": config["min_warranty"], "today": date.today()}
    rates = {**config["rates"], config["base"]: 1.0}
    result = evaluate(quotes, config["required"], rates, config["weights"], settings)
    scores = {r["id"]: r for r in result["ranking"]}
    quotes_by_id = {q["id"]: q for q in quotes}
    table, values = {}, {}
    for row in result["rows"]:
        i, scored = row["id"], scores.get(row["id"])
        quote = quotes_by_id.get(i)
        f = (quote or {}).get("facts") or {}
        cost = "Pending review" if row["cost"] is None else (
            f"{'At least ' if row['unknown'] else ''}{config['base']} {row['cost']:,.2f}"
        )
        missing_clean = [m for m in row["unknown"] if "index" not in m.lower()]
        table[i] = {
            "Supplier": _clean_label(f.get("supplier"), i),
            "Landed cost": cost,
            "Delivery (days)": _clean_label(f.get("lead_time_days"), "Not stated in quote"),
            "Advance %": _clean_label(f.get("advance_percent"), "Not stated in quote"),
            "Net days": _clean_label(f.get("net_days"), "Not stated in quote"),
            "Warranty (months)": _clean_label(f.get("warranty_months"), "Not stated in quote"),
            "Score": f"{scored['total']:.1f}" if scored else "Pending review",
            "Points": ", ".join(f"{k} {v:.1f}" for k, v in scored["points"].items()) if scored else "Pending review",
            "Missing": ", ".join(missing_clean) if missing_clean else "No missing fields noted",
            "Gates failed or unknown": ", ".join(k for k, v in row["gates"].items() if v is not True) or "All gates clear",
            "Checks": "; ".join(row["notes"]) if row["notes"] else "Standard review",
        }
        for name, value in table[i].items():
            values[f"{i}.{name.lower().replace(' ', '_')}"] = value
    best = result["ranking"][0]["id"] if result["ranking"] else None
    recommendation = f"{best} — {table[best]['Supplier']}" if best else "Pending — confirm matched lines & terms"
    headline = f"{result['status']}: {table[best]['Supplier']}" if best else "Pending review — no final winner yet"
    return {
        "headline": headline,
        "recommendation": recommendation,
        "recommended": best,
        "status": result["status"],
        "reasons": result["reasons"] + result["flips"],
        "table": table,
        "values": values,
    }


def write(config, quotes):
    a = assess(config, quotes)
    story = llm.narrate({
        "result": {k: a[k] for k in ("recommended", "status", "reasons")},
        "weights": config["weights"],
        "values": a["values"],
        "quotes": [{k: q.get(k) for k in ("id", "facts", "cites", "lines")} for q in quotes],
    })
    ids = list(a["table"])
    measures = list(a["table"][ids[0]]) if ids else []
    clean = lambda x: str(x).replace("|", "/").replace("<", "&lt;")
    if ids and measures:
        rows = [
            "| Measure | " + " | ".join(clean(i) for i in ids) + " |",
            "|---" * (len(ids) + 1) + "|",
        ]
        rows += [
            "| " + " | ".join(clean(x) for x in [m, *(a["table"].get(i, {}).get(m, "") for i in ids)]) + " |"
            for m in measures
        ]
        table_md = "\n".join(rows)
    else:
        table_md = "No comparison rows available."

    parts = [
        f"# {a['headline']}",
        f"**Recommendation:** {a['recommendation']}",
        f"Base {config['base']}. Rates: {config['rates']}. {config['rate_note']}",
        table_md,
        "## Status reasons",
        "\n".join(f"- {r}" for r in a["reasons"]) or "- Evaluation completed.",
    ]
    evidence = {k for q in quotes for k in (q.get("evidence") or {})}
    fallbacks = _fallback_sections(a, quotes)
    rejected = 0
    for title in ("summary", "why", "trade_offs", "risks"):
        good, bad = llm.render_findings(getattr(story, title), a["values"], evidence)
        rejected += bad
        section_lines = good or fallbacks[title]
        parts += [f"## {title.replace('_', '-').title()}", "\n".join(section_lines)]
    parts += [
        "## Clarification questions (unverified)",
        "\n".join(f"- {q}" for q in story.clarification_questions) or "- Confirm final delivery schedule, VAT basis, and validity.",
        f"AI findings removed by citation checks: {rejected}",
    ]
    return "\n\n".join(parts), a["table"]


def write_by_material(config, quotes):
    """Generate one report payload per detected material group."""
    groups = group_quotes_by_material(config, quotes)
    reports = []
    for mat, (grp_cfg, grp_quotes) in groups.items():
        if len(grp_quotes) < 2:
            body = (
                f"# Pending review: {mat}\n\n"
                f"**Recommendation:** Needs at least 2 quotations in `{mat}` to compare.\n\n"
                f"Found {len(grp_quotes)} quotation(s): "
                + ", ".join(str(q.get("label") or q.get("id") or "?") for q in grp_quotes)
            )
            reports.append({
                "material": mat,
                "headline": f"Pending review: {mat}",
                "recommendation": "Needs at least 2 quotes",
                "body": body,
                "table": {},
            })
            continue
        body, table = write(grp_cfg, grp_quotes)
        a = assess(grp_cfg, grp_quotes)
        reports.append({
            "material": mat,
            "headline": a["headline"],
            "recommendation": a["recommendation"],
            "body": body,
            "table": table,
        })
    return reports