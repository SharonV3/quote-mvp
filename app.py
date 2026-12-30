import os
import requests
import streamlit as st

API_URL = os.getenv("API_URL", "http://127.0.0.1:8000").rstrip("/")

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


st.title("Quotation Comparison")

with st.sidebar:
    st.header("Reviewer & API")
    api_url_input = st.text_input("Backend URL", value=API_URL)
    if api_url_input.rstrip("/") != API_URL:
        API_URL = api_url_input.rstrip("/")
    reviewer = st.text_input("Your name (for audit & verify)", value="reviewer")
    cid = st.number_input("Comparison ID", min_value=1, value=1, step=1)

    st.divider()
    st.subheader("Create Comparison")
    if st.button("Load Sample Comparison", use_container_width=True):
        try:
            created = api("POST", "/comparisons/sample")
            st.success(f"Created comparison #{created['id']}")
            cid = created["id"]
            st.rerun()
        except Exception as exc:
            st.error(str(exc))

    with st.expander("New empty comparison"):
        title = st.text_input("Title", value="Quotation Comparison #2")
        base = st.text_input("Base currency", value="EUR")
        item_name = st.text_input("Required item", value="Server Node")
        item_qty = st.number_input("Quantity", min_value=0.1, value=1.0)
        item_unit = st.text_input("Unit", value="unit")
        if st.button("Create", key="create_cmp"):
            try:
                created = api(
                    "POST",
                    "/comparisons",
                    json={
                        "title": title,
                        "base": base,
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
    st.info("Make sure FastAPI is running on 127.0.0.1:8000, or click 'Load Sample Comparison' in the sidebar.")
    st.stop()

config = status["config"]
quotations_meta = status["quotations"]
reports_meta = status["reports"]

st.caption(f"#{cid} — **{status['title']}** | Base currency: `{config.get('base', 'EUR')}`")

# --- Top summary metrics ---
verified_count = sum(1 for q in quotations_meta if q["verified"])
c1, c2, c3, c4 = st.columns(4)
c1.metric("Quotations", len(quotations_meta))
c2.metric("Verified", f"{verified_count}/{len(quotations_meta)}")
c3.metric("Reports", len(reports_meta))
c4.metric("Max Days / Min Warranty", f"{config.get('max_days', 42)}d / {config.get('min_warranty', 12)}m")

tab_review, tab_upload, tab_eval, tab_reports = st.tabs(
    ["Quotations (A–J)", "Upload Files", "Evaluate & FX", "Reports & Export"]
)

# --- Tab 1: Review & Verify Quotations ---
with tab_review:
    if not quotations_meta:
        st.info("No quotations attached yet. Upload files or create a sample comparison.")
    else:
        labels = [f"{q['label']} (id={q['id']}, {'verified' if q['verified'] else 'unverified'})" for q in quotations_meta]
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
                st.subheader(f"Quotation {qdata.get('label', q_meta['label'])} — {qdata.get('file', '')}")
                if qdata.get("warnings"):
                    for w in qdata["warnings"]:
                        st.warning(w)

                facts = qdata.get("facts", {})
                statuses = qdata.get("statuses", {})
                if facts:
                    st.markdown("**Extracted Facts**")
                    st.dataframe(
                        [{"field": k, "value": v, "status": statuses.get(k, "")} for k, v in facts.items()],
                        use_container_width=True,
                        hide_index=True,
                    )

                lines = qdata.get("lines", [])
                if lines:
                    st.markdown("**Line Items**")
                    st.dataframe(lines, use_container_width=True)

                overrides = qdata.get("overrides", [])
                if overrides:
                    with st.expander(f"Override history ({len(overrides)})"):
                        st.json(overrides)

            with col_right:
                st.subheader("Verification")
                imported = st.checkbox("Imported cleanly", value=bool(qdata.get("imported", False)), key=f"imp_{qid}")
                spec_ok = st.checkbox("Specs match requirements", value=bool(qdata.get("spec_ok", False)), key=f"spec_{qid}")
                if st.button("Mark Verified", type="primary", use_container_width=True, key=f"ver_{qid}"):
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
                if st.button("Save Correction", use_container_width=True, key=f"fsave_{qid}"):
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
                if st.button("Delete Quotation", use_container_width=True, key=f"del_{qid}"):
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

# --- Tab 3: Evaluate & FX ---
with tab_eval:
    st.subheader("Exchange Rates")
    current_rates = config.get("rates", {})
    rate_note = st.text_input("Rate source & date note", value=config.get("rate_note", ""))
    rates_text = st.text_area(
        "Rates JSON (relative to base currency)",
        value=json_str if (json_str := __import__("json").dumps(current_rates, indent=2)) else "{}",
        height=120,
    )

    if st.button("Evaluate", type="primary"):
        try:
            parsed_rates = __import__("json").loads(rates_text or "{}")
            assessment = api("POST", f"/comparisons/{cid}/evaluate", json={"rates": parsed_rates, "rate_note": rate_note})
            st.success("Evaluation complete.")
            st.json(assessment)
        except Exception as exc:
            st.error(str(exc))

# --- Tab 4: Reports & Export ---
with tab_reports:
    col_a, col_b, col_c = st.columns(3)
    with col_a:
        if st.button("Generate Report", type="primary", use_container_width=True):
            try:
                rep = api("POST", f"/comparisons/{cid}/reports")
                st.success(f"Generated report #{rep['id']}")
                st.rerun()
            except Exception as exc:
                st.error(str(exc))

    with col_b:
        try:
            csv_bytes = requests.get(f"{API_URL}/comparisons/{cid}/export", params={"format": "csv"}, timeout=30)
            if csv_bytes.ok:
                st.download_button("Download Quotations CSV", data=csv_bytes.content, file_name=f"comparison_{cid}.csv", use_container_width=True)
        except Exception:
            pass

    with col_c:
        try:
            json_resp = requests.get(f"{API_URL}/comparisons/{cid}/export", params={"format": "json"}, timeout=30)
            if json_resp.ok:
                st.download_button("Download Quotations JSON", data=json_resp.content, file_name=f"comparison_{cid}.json", use_container_width=True)
        except Exception:
            pass

    st.divider()
    if not reports_meta:
        st.info("No reports generated yet.")
    else:
        for r in reports_meta:
            rid = r["id"]
            badge = "STALE" if r["stale"] else ("APPROVED" if r["approval"] else "DRAFT")
            with st.expander(f"Report #{rid} — {badge}", expanded=True):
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