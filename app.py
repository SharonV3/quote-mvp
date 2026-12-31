import os
import requests
import streamlit as st

API_URL = os.getenv("API_URL", "http://127.0.0.1:8000").rstrip("/")
CURRENCY = "AED"

st.set_page_config(page_title="Quotation Comparison", layout="wide")


def api(method: str, path: str, **kwargs):
    resp = requests.request(method, f"{API_URL}{path}", timeout=60, **kwargs)
    if resp.status_code == 204:
        return None
    try:
        payload = resp.json()
    except ValueError:
        payload = resp.text
    if not resp.ok:
        detail = payload.get("detail") if isinstance(payload, dict) else payload
        raise RuntimeError(f"{resp.status_code}: {detail}")
    return payload


def _extract_verdict(assessment: dict, body: str) -> str:
    groups = (assessment or {}).get("groups")
    if isinstance(groups, dict) and groups:
        parts = []
        for mat, g_eval in groups.items():
            h = (g_eval or {}).get("headline") or "Pending review"
            parts.append(f"{mat}: {h}")
        return " | ".join(parts)

    headline = (assessment or {}).get("headline")
    if headline:
        return str(headline)
    ranking = (assessment or {}).get("ranking") or []
    if ranking:
        top = ranking[0]
        label = top.get("id") or top.get("label") or ""
        supplier = top.get("supplier") or ""
        return f"Best: {label} — {supplier}".strip(" —")
    for line in (body or "").splitlines():
        clean = line.strip("#* ").strip()
        if clean and not clean.startswith("<!--"):
            return clean[:160]
    return "No clear winner yet (check missing fields or line matches)."


def _strip_material_comment(body: str) -> str:
    if not body:
        return ""
    lines = [ln for ln in body.splitlines() if not ln.strip().startswith("<!-- material:")]
    return "\n".join(lines).strip()


st.title("Quotation Comparison")

with st.sidebar:
    st.header("Reviewer & API")
    api_url_input = st.text_input("Backend URL", value=API_URL)
    if api_url_input.rstrip("/") != API_URL:
        API_URL = api_url_input.rstrip("/")
    reviewer = st.text_input("Your name (for audit & verify)", value="reviewer")
    cid = st.number_input("Comparison ID", min_value=1, value=4, step=1)

    st.divider()
    st.subheader("Create Comparison")
    with st.expander("New empty comparison"):
        title = st.text_input("Title", value="Quotation Comparison")
        st.caption(f"Currency: `{CURRENCY}` (AED only)")
        item_name = st.text_input("Required item", value="Rubberized Bitumen Emulsion (RBE)")
        item_qty = st.number_input("Quantity", min_value=0.1, value=8000.0)
        item_unit = st.text_input("Unit", value="Drum")
        if st.button("Create", key="create_cmp"):
            try:
                created = api(
                    "POST",
                    "/comparisons",
                    json={
                        "title": title,
                        "base": CURRENCY,
                        "required": [{"item": item_name, "quantity": item_qty, "unit": item_unit}],
                    },
                )
                st.success(f"Created #{created['id']}")
            except Exception as exc:
                st.error(str(exc))

try:
    status = api("GET", f"/comparisons/{cid}/status")
except Exception as exc:
    st.error(f"Could not load comparison #{cid} from {API_URL}: {exc}")
    st.info("Make sure FastAPI is running on 127.0.0.1:8000, or create a new comparison in the sidebar.")
    st.stop()

config = status["config"]
quotations_meta = status["quotations"]
reports_meta = status["reports"]

st.caption(f"#{cid} — **{status['title']}** | Currency: `{CURRENCY}`")

# --- Top summary metrics ---
verified_count = sum(1 for q in quotations_meta if q["verified"])
c1, c2, c3, c4 = st.columns(4)
c1.metric("Quotations", len(quotations_meta))
c2.metric("Verified", f"{verified_count}/{len(quotations_meta)}")
c3.metric("Reports", len(reports_meta))
c4.metric("Max Days / Min Warranty", f"{config.get('max_days', 42)}d / {config.get('min_warranty', 12)}m")

tab_review, tab_upload, tab_eval, tab_reports = st.tabs(
    ["Quotations (A–J)", "Upload Files", "Evaluate (AED)", "Reports & Export"]
)

# --- Tab 1: Review & Verify Quotations ---
with tab_review:
    if not quotations_meta:
        st.info("No quotations attached yet. Upload files in the Upload Files tab.")
    else:
        labels = [
            f"{q['label']} — {q.get('material') or 'Unclassified'} (id={q['id']}, {'verified' if q['verified'] else 'unverified'})"
            for q in quotations_meta
        ]
        selected_idx = st.selectbox("Select quotation", range(len(quotations_meta)), format_func=lambda i: labels[i])
        q_meta = quotations_meta[selected_idx]
        qid = q_meta["id"]

        try:
            qdata = api("GET", f"/quotations/{qid}")
        except Exception as exc:
            st.error(f"Failed to load quotation {qid}: {exc}")
            qdata = None

        if qdata:
            col_left, col_right = st.columns([2, 1])

            with col_left:
                st.subheader(
                    f"Quotation {qdata.get('label', q_meta['label'])} — {qdata.get('file', '')} "
                    f"[{q_meta.get('material') or 'Unclassified'}]"
                )
                if qdata.get("warnings"):
                    for w in qdata["warnings"]:
                        st.warning(w)

                facts = qdata.get("facts", {})
                statuses = qdata.get("statuses", {})
                if facts:
                    st.markdown("**Extracted Facts**")
                    st.dataframe(
                        [{"field": k, "value": v, "status": statuses.get(k, "")} for k, v in facts.items()],
                        width="stretch",
                        hide_index=True,
                    )

                lines = qdata.get("lines", [])
                if lines:
                    st.markdown("**Line Items**")
                    st.dataframe(lines, width="stretch")

                overrides = qdata.get("overrides", [])
                if overrides:
                    with st.expander(f"Override history ({len(overrides)})"):
                        st.json(overrides)

            with col_right:
                st.subheader("Verification")
                imported = st.checkbox("Imported cleanly", value=bool(qdata.get("imported", False)), key=f"imp_{qid}")
                spec_ok = st.checkbox("Specs match requirements", value=bool(qdata.get("spec_ok", False)), key=f"spec_{qid}")
                if st.button("Mark Verified", type="primary", width="stretch", key=f"ver_{qid}"):
                    try:
                        api("POST", f"/quotations/{qid}/verify", json={"user": reviewer, "imported": imported, "spec_ok": spec_ok})
                        st.success(f"Verified {qdata.get('label')}")
                        st.rerun()
                    except Exception as exc:
                        st.error(str(exc))

                st.divider()
                st.subheader("Correct a Field")
                field_names = list(facts.keys()) or [
                    "vendor", "reference", "currency", "total", "delivery_days", "warranty_months"
                ]
                fname = st.selectbox("Field", field_names, key=f"fname_{qid}")
                fval = st.text_input("New value", value=str(facts.get(fname, "")), key=f"fval_{qid}")
                freason = st.text_input("Reason", key=f"freason_{qid}")
                if st.button("Save Correction", width="stretch", key=f"fsave_{qid}"):
                    try:
                        api(
                            "PATCH",
                            f"/quotations/{qid}/fields/{fname}",
                            json={"value": fval, "reason": freason, "user": reviewer},
                        )
                        st.success("Field updated (verification reset).")
                        st.rerun()
                    except Exception as exc:
                        st.error(str(exc))

                st.divider()
                if st.button("Delete Quotation", width="stretch", key=f"del_{qid}"):
                    try:
                        api("DELETE", f"/quotations/{qid}")
                        st.success("Deleted.")
                        st.rerun()
                    except Exception as exc:
                        st.error(str(exc))

# --- Tab 2: Upload Files ---
with tab_upload:
    uploads = st.file_uploader("Upload quotation files", accept_multiple_files=True)
    reprocess = st.checkbox("Process again (overwrite existing SHA-256 matches)")
    if st.button("Upload & Extract", disabled=not uploads):
        files_payload = [("files", (f.name, f.getvalue(), f.type or "application/octet-stream")) for f in uploads]
        try:
            res = api("POST", f"/comparisons/{cid}/files", params={"reprocess": reprocess}, files=files_payload)
            if res.get("errors"):
                for err in res["errors"]:
                    st.warning(err)
            else:
                st.success("Uploaded and extracted.")
            st.rerun()
        except Exception as exc:
            st.error(str(exc))

# --- Tab 3: Evaluate (AED only) ---
with tab_eval:
    st.subheader("Evaluation (AED only)")
    st.caption("FX and exchange rates are disabled; quotations are auto-grouped by material and evaluated in AED.")

    if st.button("Evaluate", type="primary"):
        try:
            assessment = api("POST", f"/comparisons/{cid}/evaluate", json={})
            st.session_state[f"last_eval_{cid}"] = assessment
            st.success("Evaluation complete.")
            groups = assessment.get("groups")
            if isinstance(groups, dict) and groups:
                for mat, g_eval in groups.items():
                    st.markdown(f"### {mat} — {g_eval.get('headline', '')}")
                    st.json(g_eval)
            else:
                st.json(assessment)
        except Exception as exc:
            st.error(str(exc))

# --- Tab 4: Reports & Export ---
with tab_reports:
    col_a, col_b, col_c = st.columns(3)
    with col_a:
        if st.button("Generate Report", type="primary", width="stretch"):
            try:
                assessment = api("POST", f"/comparisons/{cid}/evaluate", json={})
                rep = api("POST", f"/comparisons/{cid}/reports")
                created_reports = rep.get("reports") or [{"id": rep["id"], "material": "Group", "body": rep.get("body", "")}]
                verdicts = st.session_state.setdefault(f"report_verdicts_{cid}", {})
                groups = (assessment or {}).get("groups") or {}

                for item in created_reports:
                    rid = item["id"]
                    mat = item.get("material") or "Group"
                    body = _strip_material_comment(item.get("body", ""))
                    g_eval = groups.get(mat) or assessment
                    verdicts[rid] = {
                        "material": mat,
                        "headline": _extract_verdict(g_eval, body),
                        "status": (g_eval or {}).get("status", ""),
                        "ranking": (g_eval or {}).get("ranking", []),
                        "body": body,
                    }
                st.session_state[f"last_eval_{cid}"] = assessment
                st.rerun()
            except Exception as exc:
                st.error(str(exc))

    with col_b:
        try:
            csv_bytes = requests.get(f"{API_URL}/comparisons/{cid}/export", params={"format": "csv"}, timeout=30)
            if csv_bytes.ok:
                st.download_button("Download Quotations CSV", data=csv_bytes.content, file_name=f"comparison_{cid}.csv", width="stretch")
        except Exception:
            pass

    with col_c:
        try:
            json_resp = requests.get(f"{API_URL}/comparisons/{cid}/export", params={"format": "json"}, timeout=30)
            if json_resp.ok:
                st.download_button("Download Quotations JSON", data=json_resp.content, file_name=f"comparison_{cid}.json", width="stretch")
        except Exception:
            pass

    verdicts = st.session_state.get(f"report_verdicts_{cid}", {})
    if verdicts:
        latest_rid = max(verdicts)
        latest = verdicts[latest_rid]
        st.success(f"Report #{latest_rid} ({latest.get('material', 'Group')}) — {latest['headline']}")
        if latest.get("ranking"):
            st.dataframe(latest["ranking"], width="stretch", hide_index=True)

    st.divider()
    if not reports_meta:
        st.info("No reports generated yet.")
    else:
        for r in reports_meta:
            rid = r["id"]
            mat = r.get("material") or "Group"
            badge = "STALE" if r["stale"] else ("APPROVED" if r["approval"] else "DRAFT")
            with st.expander(f"Report #{rid} — {mat} ({badge})", expanded=True):
                cached = verdicts.get(rid)
                if not cached:
                    try:
                        md_resp = requests.get(f"{API_URL}/reports/{rid}/export", params={"format": "md"}, timeout=30)
                        if md_resp.ok:
                            raw_md = md_resp.text
                            parts = raw_md.split("\n\n", 1)
                            body_md = _strip_material_comment(parts[1] if len(parts) > 1 else raw_md)
                            cached = {
                                "material": mat,
                                "headline": _extract_verdict({}, body_md),
                                "ranking": [],
                                "body": body_md,
                            }
                    except Exception:
                        cached = None
                if cached:
                    st.info(f"**Recommendation ({mat}):** {cached['headline']}")
                    if cached.get("body"):
                        st.markdown(cached["body"])
                if r["approval"]:
                    st.success(r["approval"])
                d1, d2 = st.columns(2)
                d1.link_button("Export Markdown (.md)", f"{API_URL}/reports/{rid}/export?format=md")
                d2.link_button("Export Excel (.xlsx)", f"{API_URL}/reports/{rid}/export?format=xlsx")

                if not r["stale"] and not r["approval"]:
                    decision = st.text_input("Approval decision note", value="Approved for procurement", key=f"dec_{rid}")
                    if st.button("Approve Report", key=f"app_{rid}"):
                        try:
                            api("POST", f"/reports/{rid}/approve", json={"user": reviewer, "decision": decision})
                            st.success("Report approved.")
                            st.rerun()
                        except Exception as exc:
                            st.error(str(exc))

                if st.button("Delete Report", key=f"del_rep_{rid}"):
                    try:
                        api("DELETE", f"/reports/{rid}")
                        verdicts.pop(rid, None)
                        st.success(f"Deleted report #{rid}.")
                        st.rerun()
                    except Exception as exc:
                        st.error(str(exc))