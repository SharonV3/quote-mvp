"""Deterministic normalisation, gates, weighted scoring and status."""
import math
from datetime import date

WEIGHTS = {"price": 45, "delivery": 20, "completeness": 15, "payment": 10, "warranty": 10}
UNITS = {
    "pcs": ("count", 1),
    "each": ("count", 1),
    "nos": ("count", 1),
    "box": ("pack", 1),
    "set": ("pack", 1),
    "pallet": ("pack", 1),
    "drum": ("volume", 200_000),
    "drums": ("volume", 200_000),
    "pail": ("volume", 20_000),
    "pails": ("volume", 20_000),
    "carton": ("pack", 1),
    "cartons": ("pack", 1),
    "g": ("mass", 1),
    "kg": ("mass", 1000),
    "mm": ("length", 1),
    "cm": ("length", 10),
    "m": ("length", 1000),
    "ml": ("volume", 1),
    "l": ("volume", 1000),
}


def num(value):
    """Parse a reviewed value; None means unknown (never zero)."""
    try:
        n = float(str(value).strip())
        return n if math.isfinite(n) and n >= 0 else None
    except (ValueError, TypeError):
        return None


def landed_cost(quote, required, rate, imported):
    """Return (cost in base currency or None, unknown components, notes)."""
    f, unknown, notes, goods = quote["facts"], [], [], 0.0
    for item in required:
        lines = [l for l in quote["lines"] if l["required_item"] == item["item"]]
        if len(lines) != 1:
            return None, [f"{item['item']}: line item match pending review"], notes
        line = lines[0]
        price, pack = num(line["unit_price"]), num(line["pack_size"])
        have = UNITS.get(str(line["unit"]).lower().strip())
        want = UNITS.get(str(item["unit"]).lower().strip())
        if price is None or not have or not want:
            return None, [f"{item['item']}: unit price or unit not stated"], notes
        basis = str(line.get("price_basis", "")).lower()
        if have[0] == "count" and any(w in basis for w in ("pallet", "box", "pack", "carton")):
            return None, [f"{item['item']}: pack pricing needs manual review"], notes
        if have[0] == "pack":
            if not pack or want[0] != "count":
                return None, [f"{item['item']}: pack size not stated"], notes
            size = pack
        elif have[0] == want[0]:
            size = have[1] / want[1]
        else:
            return None, [f"{item['item']}: unit mismatch with requirement"], notes
        units = math.ceil(round(float(item["quantity"]) / size, 6))
        goods += units * price
        total, qty = num(line["line_total"]), num(line["quantity"])
        if total is not None and qty is not None and abs(qty * price - total) > 0.01:
            notes.append(f"{item['item']}: quoted total differs from quantity x unit price")
        if units * size > float(item["quantity"]):
            notes.append(f"{item['item']}: rounded up to full order unit")
    cost = goods * (1 - (num(f.get("discount_percent")) or 0) / 100) - (num(f.get("discount_amount")) or 0)
    for key in ("shipping", "fees", "duty", "nonrecoverable_tax"):
        amount = num(f.get(key))
        cost += amount or 0
        if amount is None and (key == "shipping" or (key == "duty" and imported)):
            unknown.append(key)
    vat = str(f.get("prices_include_vat", "")).lower()
    if vat == "yes" and num(f.get("vat_rate")) is not None:
        cost /= 1 + num(f["vat_rate"]) / 100
    elif vat != "no":
        unknown.append("tax basis")
    if rate is None or rate <= 0:
        return None, unknown + ["currency rate"], notes
    return round(cost * rate, 2), unknown, notes


def payment_score(f):
    advance, net = num(f.get("advance_percent")), num(f.get("net_days"))
    if advance:
        return 0 if advance >= 100 else 30
    if net is None:
        return None
    return 100 if net >= 30 else 75 if net > 0 else 60


def prepare(quote, required, rate, settings):
    f = quote["facts"]
    cost, unknown, notes = landed_cost(quote, required, rate, quote.get("imported", False))
    days, warranty = num(f.get("lead_time_days")), num(f.get("warranty_months"))
    per_line = [num(l.get("lead_time_days")) for l in quote["lines"]]
    if days is None and per_line and None not in per_line:
        days = max(per_line)
    try:
        valid = date.fromisoformat(str(f.get("valid_until", ""))) >= settings["today"]
    except ValueError:
        valid = None
    matched = {l["required_item"] for l in quote["lines"]}
    gates = {
        "all items": all(i["item"] in matched for i in required),
        "specification": True if quote.get("spec_ok") else None,
        "delivery": None if days is None else days <= settings["max_days"],
        "validity": valid,
        "warranty": True if not settings["min_warranty"] else
                    None if warranty is None else warranty >= settings["min_warranty"],
    }
    lines = [l for l in quote["lines"] if l["required_item"]]
    stated = [
        gates["all items"], bool(lines) and all(num(l["unit_price"]) is not None for l in lines),
        bool(f.get("currency")), str(f.get("prices_include_vat", "")).lower() in ("yes", "no"),
        cost is not None and not {"shipping", "duty"} & set(unknown), days is not None,
        payment_score(f) is not None, warranty is not None, valid is not None, bool(f.get("exclusions")),
    ]
    return {
        "id": quote["id"],
        "cost": cost,
        "unknown": unknown,
        "notes": notes,
        "days": days,
        "warranty": warranty,
        "payment": payment_score(f),
        "completeness": 10 * sum(stated),
        "gates": gates,
        "eligible": cost is not None and False not in gates.values(),
    }


def rank(rows, weights, price_ref=None):
    pool = [r for r in rows if r["eligible"]]
    if not pool:
        return []
    low = price_ref or min(r["cost"] for r in pool)
    fast = min((r["days"] for r in pool if r["days"] is not None), default=None)
    longest = max((r["warranty"] or 0 for r in pool), default=0)
    out = []
    for r in pool:
        raw = {
            "price": 100 * low / r["cost"] if r["cost"] else 100,
            "delivery": 0 if r["days"] is None else 100 * fast / r["days"] if r["days"] else 100,
            "completeness": r["completeness"],
            "payment": r["payment"] or 0,
            "warranty": 100 * (r["warranty"] or 0) / longest if longest else 0,
        }
        points = {k: raw[k] * weights[k] / 100 for k in weights}
        out.append({**r, "points": points, "total": sum(points.values())})
    return sorted(out, key=lambda r: -r["total"])


def evaluate(quotes, required, rates, weights, settings):
    if sum(weights.values()) != 100 or min(weights.values()) < 0:
        raise ValueError("Weights must be non-negative and total 100.")
    rows = [prepare(q, required, rates.get(q["facts"].get("currency")), settings) for q in quotes]
    ranking = rank(rows, weights)
    result = {"rows": rows, "ranking": ranking, "status": "No recommendation", "reasons": [], "flips": []}
    if not ranking:
        result["reasons"] = ["Complete line-item matching and commercial terms are needed before selecting a winner."]
        return result
    best, reasons = ranking[0]["id"], result["reasons"]
    for src in weights:
        for dst in weights:
            if src != dst and weights[src] >= 10:
                moved = {**weights, src: weights[src] - 10, dst: weights[dst] + 10}
                winner = rank(rows, moved)[0]["id"]
                if winner != best:
                    result["flips"].append(f"10 points from {src} to {dst}: {winner} ranks first")
    if None in ranking[0]["gates"].values():
        reasons.append("Leader has an unconfirmed gate.")
    if len(ranking) > 1 and ranking[0]["total"] - ranking[1]["total"] < 5:
        reasons.append("Lead is under 5 points.")
    if result["flips"]:
        reasons.append("Winner changes in the sensitivity test.")
    if ranking[0]["unknown"]:
        reasons.append("Leader's cost is only a lower bound.")
    complete = [r["cost"] for r in ranking if not r["unknown"]]
    if complete and rank(rows, weights, min(complete))[0]["id"] != best:
        reasons.append("Unknown costs could reverse the result.")
    result["status"] = "Provisional" if reasons else "Recommended"
    return result