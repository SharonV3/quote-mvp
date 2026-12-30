"""Checks and flat export of reviewed data. Source values are never altered."""
import csv
import io
import re

from .score import UNITS, num


def reconcile(data):
    """Return warnings about totals; an empty list means they agree or no total is stated."""
    f, lines = data["facts"], data["lines"]
    stated = num(str(f.get("stated_total", "")).replace(",", ""))
    if stated is None:
        return []
    totals = [num(l.get("line_total")) for l in lines]
    if not totals or None in totals:
        return ["Total cannot be checked: a line total is missing."]
    net = sum(totals) * (1 - (num(f.get("discount_percent")) or 0) / 100) - (num(f.get("discount_amount")) or 0)
    net += sum(num(f.get(k)) or 0 for k in ("shipping", "fees", "duty", "nonrecoverable_tax"))
    options = [sum(totals), net]
    if str(f.get("prices_include_vat", "")).lower() == "no":
        options.append(net * (1 + (num(str(f.get("vat_rate", "")).rstrip("%")) or 0) / 100))
    if any(abs(x - stated) <= 0.01 for x in options):
        return []
    return [f"Stated total {f['stated_total']} does not reconcile with line items (sum {sum(totals):.2f})."]


def rows(quotations):
    """One row per line item, with the quotation's facts and source pages."""
    out = []
    for d in quotations:
        for line in d["lines"] or [{}]:
            ids = line.get("evidence") or [i for c in d.get("cites", {}).values() for i in c]
            pages = sorted({int(m[1]) for i in ids if (m := re.search(r":p(\d+):", i))})
            price, pack = num(line.get("unit_price")), num(line.get("pack_size"))
            is_pack = UNITS.get(str(line.get("unit", "")).lower().strip(), ("",))[0] == "pack"
            out.append({
                "quotation": d["label"], "source_file": d.get("file", ""), "pages": " ".join(map(str, pages)),
                "verified": d.get("verified", False), **d["facts"],
                **{k: v for k, v in line.items() if k not in ("evidence", "lead_time_days")},
                "line_lead_time_days": line.get("lead_time_days", ""),
                "derived_price_per_piece": round(price / pack, 4) if is_pack and price is not None and pack else "",
                "missing_or_unclear": "; ".join(f"{k}: {v}" for k, v in d.get("statuses", {}).items() if v != "found"),
                "source_text": " | ".join(d.get("evidence", {}).get(i, "") for i in line.get("evidence", [])),
                "warnings": "; ".join(d.get("warnings", []) + reconcile(d))})
    return out


def to_csv(quotations):
    data = rows(quotations)
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, list(dict.fromkeys(k for r in data for k in r)))
    writer.writeheader()
    for r in data:  # block spreadsheet formula injection
        writer.writerow({k: "'" + v if isinstance(v, str) and v.startswith(("=", "+", "-", "@")) else v
                         for k, v in r.items()})
    return "\ufeff" + buffer.getvalue()  # BOM so Excel shows Arabic correctly
