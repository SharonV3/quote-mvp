"""Build the comparison table and the validated report."""
from datetime import date

from . import llm
from .score import evaluate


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
        cost = "not comparable" if row["cost"] is None else (
            f"{'at least ' if row['unknown'] else ''}{config['base']} {row['cost']:,.2f}"
        )
        table[i] = {
            "Supplier": f.get("supplier") or i,
            "Landed cost": cost,
            "Delivery (days)": f.get("lead_time_days") or "unknown",
            "Advance %": f.get("advance_percent") or "none stated",
            "Net days": f.get("net_days") or "unknown",
            "Warranty (months)": f.get("warranty_months") or "unknown",
            "Score": f"{scored['total']:.1f}" if scored else "excluded",
            "Points": ", ".join(f"{k} {v:.1f}" for k, v in scored["points"].items()) if scored else "none",
            "Missing": ", ".join(row["unknown"]) or "none",
            "Gates failed or unknown": ", ".join(k for k, v in row["gates"].items() if v is not True) or "none",
            "Checks": "; ".join(row["notes"]) or "none",
        }
        for name, value in table[i].items():
            values[f"{i}.{name.lower().replace(' ', '_')}"] = value
    best = result["ranking"][0]["id"] if result["ranking"] else None
    headline = f"{result['status']}: {table[best]['Supplier']}" if best else "No recommendation"
    return {
        "headline": headline,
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
        f"Base {config['base']}. Rates: {config['rates']}. {config['rate_note']}",
        table_md,
        "## Status reasons",
        "\n".join(f"- {r}" for r in a["reasons"]) or "None",
    ]
    evidence = {k for q in quotes for k in (q.get("evidence") or {})}
    rejected = 0
    for title in ("summary", "why", "trade_offs", "risks"):
        good, bad = llm.render_findings(getattr(story, title), a["values"], evidence)
        rejected += bad
        parts += [f"## {title.replace('_', '-').title()}", "\n".join(good) or "No validated findings."]
    parts += [
        "## Clarification questions (unverified)",
        "\n".join(f"- {q}" for q in story.clarification_questions) or "None",
        f"AI findings removed by citation checks: {rejected}",
    ]
    return "\n\n".join(parts), a["table"]