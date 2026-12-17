import streamlit as st
from auditor import audit_html, fetch_html

st.set_page_config(page_title="SEO Schema Auditor", page_icon="🔍", layout="wide")

st.title("🔍 SEO Schema Markup Auditor")
st.caption(
    "Audit JSON-LD & Microdata for syntax errors, missing properties, duplicates, and rich-result risks."
)

if "audit_report" not in st.session_state:
    st.session_state.audit_report = None

mode = st.radio("Input Source", ["Live URL", "Paste HTML"], horizontal=True)

if mode == "Live URL":
    target_url = st.text_input(
        "Enter a page URL",
        placeholder="https://example.com/article",
    )
    if st.button("Audit URL", type="primary"):
        clean_url = target_url.strip()
        if not clean_url:
            st.warning("Please enter a URL first.")
        else:
            if not clean_url.startswith(("http://", "https://")):
                clean_url = f"https://{clean_url}"
            with st.spinner("Fetching page and analyzing structured data..."):
                try:
                    html_content, final_url = fetch_html(clean_url)
                    st.session_state.audit_report = audit_html(
                        html_content, base_url=final_url
                    )
                except Exception as exc:
                    st.error(f"Could not fetch URL: {exc}")
else:
    context_url = st.text_input(
        "Optional page URL (for context)",
        placeholder="https://example.com",
    )
    pasted_html = st.text_area("Paste raw HTML", height=220)
    if st.button("Audit HTML", type="primary"):
        if not pasted_html.strip():
            st.warning("Please paste some HTML before running the audit.")
        else:
            with st.spinner("Analyzing pasted HTML..."):
                st.session_state.audit_report = audit_html(
                    pasted_html, base_url=context_url.strip()
                )

report = st.session_state.audit_report

if report:
    if report.get("url"):
        st.caption(f"Audited URL: `{report['url']}`")
    if report.get("page_title"):
        st.caption(f"Page `<title>`: `{report['page_title']}`")

    errors = [i for i in report["issues"] if i["severity"] == "Error"]
    warnings = [i for i in report["issues"] if i["severity"] == "Warning"]
    infos = [i for i in report["issues"] if i["severity"] == "Info"]

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("JSON-LD Scripts", report["jsonld_script_count"])
    c2.metric("Errors", len(errors))
    c3.metric("Warnings", len(warnings))
    c4.metric("Notes", len(infos))

    st.subheader("Detected Schema Types")
    if report["type_counts"]:
        st.json(report["type_counts"])
    else:
        st.info("No JSON-LD `@type` entities detected.")

    st.subheader("Audit Findings")
    if not report["issues"]:
        st.success("No schema issues found by the current rule set!")
    else:
        for issue in report["issues"]:
            msg = f"**[{issue['type']}]** {issue['message']}"
            if issue["severity"] == "Error":
                st.error(msg)
            elif issue["severity"] == "Warning":
                st.warning(msg)
            else:
                st.info(msg)

    with st.expander("Inspect Parsed JSON-LD Payloads"):
        st.json(report["parsed_jsonld"])
