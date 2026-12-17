import streamlit as st
from auditor import audit_html, fetch_html

st.set_page_config(page_title="SEO Schema Auditor", page_icon="🔍", layout="wide")

st.title("🔍 SEO Schema Markup Auditor")
st.caption("Audit JSON-LD & Microdata for syntax errors, missing properties, duplicates, and rich-result risks.")

mode = st.radio("Input Source", ["Live URL", "Paste HTML"], horizontal=True)

html_input = ""
target_url = ""

if mode == "Live URL":
    target_url = st.text_input("Enter a page URL", placeholder="https://example.com/article")
    run_btn = st.button("Audit URL", type="primary")
    if run_btn and target_url:
        with st.spinner("Fetching page and analyzing structured data..."):
            try:
                html_input, target_url = fetch_html(target_url.strip())
            except Exception as exc:
                st.error(f"Could not fetch URL: {exc}")
else:
    target_url = st.text_input("Optional page URL (for context)", placeholder="https://example.com")
    html_input = st.text_area("Paste raw HTML", height=220)
    run_btn = st.button("Audit HTML", type="primary")

if html_input:
    report = audit_html(html_input, base_url=target_url)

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
