import pandas as pd
import streamlit as st
from auditor import audit_html, crawl_website, fetch_html

st.set_page_config(page_title="Whole-Site SEO Schema Auditor", page_icon="🕸️", layout="wide")

st.title("🕸️ Whole-Site SEO Schema Auditor")
st.caption(
    "Crawl internal pages across a website—or audit a single page/HTML snippet—for JSON-LD & Microdata issues."
)

if "site_report" not in st.session_state:
    st.session_state.site_report = None

mode = st.radio(
    "Audit Mode",
    ["Entire Website (Crawler)", "Single Page URL", "Paste Raw HTML"],
    horizontal=True,
)

if mode == "Entire Website (Crawler)":
    c_url, c_pages, c_delay = st.columns([3, 1, 1])
    with c_url:
        start_url = st.text_input("Website Start URL", placeholder="https://example.com")
    with c_pages:
        max_pages = st.number_input("Max Pages", min_value=1, max_value=200, value=25, step=5)
    with c_delay:
        delay_seconds = st.number_input("Delay (sec)", min_value=0.0, max_value=3.0, value=0.2, step=0.1)

    use_sitemap = st.checkbox("Also seed URLs from `/sitemap.xml` when available", value=True)

    if st.button("Audit Entire Website", type="primary"):
        clean_url = start_url.strip()
        if not clean_url:
            st.warning("Please enter a website URL first.")
        else:
            if not clean_url.startswith(("http://", "https://")):
                clean_url = f"https://{clean_url}"

            progress_bar = st.progress(0)
            status_text = st.empty()

            def update_progress(current_idx: int, total_cap: int, current_page: str) -> None:
                pct = min(int((current_idx / max(total_cap, 1)) * 100), 100)
                progress_bar.progress(pct)
                status_text.caption(f"Auditing page {current_idx}/{total_cap}: `{current_page}`")

            with st.spinner("Crawling website and checking schema..."):
                result = crawl_website(
                    start_url=clean_url,
                    max_pages=int(max_pages),
                    delay_seconds=float(delay_seconds),
                    use_sitemap=use_sitemap,
                    progress_callback=update_progress,
                )
            progress_bar.progress(100)
            status_text.caption(f"Completed crawl of {result['pages_audited']} page(s).")
            st.session_state.site_report = result

elif mode == "Single Page URL":
    single_url = st.text_input("Enter Page URL", placeholder="https://example.com/blog/post")
    if st.button("Audit Page", type="primary"):
        clean_url = single_url.strip()
        if not clean_url:
            st.warning("Please enter a URL first.")
        else:
            if not clean_url.startswith(("http://", "https://")):
                clean_url = f"https://{clean_url}"
            with st.spinner("Fetching page and analyzing schema..."):
                try:
                    html_content, final_url, _ = fetch_html(clean_url)
                    page_rep = audit_html(html_content, base_url=final_url)
                    st.session_state.site_report = {
                        "start_url": final_url,
                        "pages_audited": 1,
                        "pages": [page_rep],
                        "issues": page_rep["issues"],
                        "site_type_counts": page_rep["type_counts"],
                    }
                except Exception as exc:
                    st.error(f"Could not fetch URL: {exc}")

else:
    ctx_url = st.text_input("Optional Page URL", placeholder="https://example.com")
    raw_html = st.text_area("Paste Raw HTML", height=220)
    if st.button("Audit HTML", type="primary"):
        if not raw_html.strip():
            st.warning("Please paste HTML first.")
        else:
            page_rep = audit_html(raw_html, base_url=ctx_url.strip() or "pasted-html")
            st.session_state.site_report = {
                "start_url": page_rep["url"],
                "pages_audited": 1,
                "pages": [page_rep],
                "issues": page_rep["issues"],
                "site_type_counts": page_rep["type_counts"],
            }

report = st.session_state.site_report

if report:
    st.divider()
    errors = [i for i in report["issues"] if i["severity"] == "Error"]
    warnings = [i for i in report["issues"] if i["severity"] == "Warning"]
    infos = [i for i in report["issues"] if i["severity"] == "Info"]

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Pages Audited", report["pages_audited"])
    m2.metric("Errors", len(errors))
    m3.metric("Warnings", len(warnings))
    m4.metric("Notes", len(infos))

    st.subheader("Site-Wide Detected Schema Types")
    if report["site_type_counts"]:
        st.json(report["site_type_counts"])
    else:
        st.info("No JSON-LD `@type` entities detected across audited pages.")

    st.subheader("Site-Wide Audit Findings")
    if report["issues"]:
        sev_filter = st.multiselect(
            "Filter by Severity",
            ["Error", "Warning", "Info"],
            default=["Error", "Warning", "Info"],
        )
        url_search = st.text_input("Filter findings by URL or issue text", placeholder="/product or Missing Property")

        filtered_issues = [
            i
            for i in report["issues"]
            if i["severity"] in sev_filter
            and (
                not url_search.strip()
                or url_search.strip().lower() in i.get("url", "").lower()
                or url_search.strip().lower() in i.get("type", "").lower()
                or url_search.strip().lower() in i.get("message", "").lower()
            )
        ]

        if filtered_issues:
            df_issues = pd.DataFrame(filtered_issues)
            st.dataframe(df_issues, use_container_width=True, hide_index=True)

            csv_bytes = df_issues.to_csv(index=False).encode("utf-8")
            st.download_button(
                label="Download Audit Report (CSV)",
                data=csv_bytes,
                file_name="schema_site_audit.csv",
                mime="text/csv",
            )
        else:
            st.info("No findings match your current filters.")
    else:
        st.success("No schema issues found across audited pages!")

    with st.expander("Page-by-Page Breakdown"):
        page_rows = [
            {
                "URL": p["url"],
                "Title": p["page_title"],
                "JSON-LD Scripts": p["jsonld_script_count"],
                "Types": ", ".join(f"{k} ({v})" for k, v in p["type_counts"].items()),
                "Issues": len(p["issues"]),
            }
            for p in report["pages"]
        ]
        if page_rows:
            st.dataframe(pd.DataFrame(page_rows), use_container_width=True, hide_index=True)
