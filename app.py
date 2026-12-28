
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse

import pandas as pd
import requests
import streamlit as st
from bs4 import BeautifulSoup

# --------------------------------------------------
# PAGE CONFIGURATION
# --------------------------------------------------

st.set_page_config(
    page_title="Schema Finder",
    page_icon="🔎",
    layout="wide"
)

WORKERS = 6
TIMEOUT = 15
MAX_SITEMAPS = 100

SKIP_EXT = (
    ".svg", ".webp", ".pdf", ".jpg", ".jpeg",
    ".png", ".gif", ".ico", ".kml", ".zip"
)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)

_tls = threading.local()

# --------------------------------------------------
# SESSION MANAGEMENT
# --------------------------------------------------

def get_session():
    if not hasattr(_tls, "session"):
        session = requests.Session()
        session.headers.update({"User-Agent": USER_AGENT})
        _tls.session = session
    return _tls.session


def fetch(url, timeout=TIMEOUT):
    return get_session().get(
        url,
        timeout=timeout,
        allow_redirects=True
    )


# --------------------------------------------------
# URL NORMALIZATION
# --------------------------------------------------

def normalize(domain):
    domain = domain.strip()

    if not domain.startswith(("http://", "https://")):
        domain = "https://" + domain

    parsed = urlparse(domain)

    if not parsed.netloc:
        raise ValueError("Please enter a valid website URL.")

    return f"{parsed.scheme}://{parsed.netloc}/"


# --------------------------------------------------
# SITEMAP DISCOVERY
# --------------------------------------------------

def sitemap_urls(base, max_urls):

    queue = []
    seen_sitemaps = set()
    page_urls = {base}

    # Read robots.txt
    try:
        response = fetch(base + "robots.txt")

        if response.status_code == 200:
            for line in response.text.splitlines():
                if line.lower().startswith("sitemap:"):
                    sitemap = line.split(":", 1)[1].strip()
                    if sitemap:
                        queue.append(sitemap)

    except Exception:
        pass

    # Common sitemap locations
    common_sitemaps = [
        "sitemap.xml",
        "sitemap_index.xml",
        "wp-sitemap.xml",
        "page-sitemap.xml",
        "post-sitemap.xml",
        "product-sitemap.xml",
        "category-sitemap.xml"
    ]

    queue.extend(base + name for name in common_sitemaps)

    # Process sitemap files
    while queue and len(seen_sitemaps) < MAX_SITEMAPS:
        sitemap = queue.pop(0)

        if sitemap in seen_sitemaps:
            continue

        seen_sitemaps.add(sitemap)

        try:
            response = fetch(sitemap)

            if response.status_code != 200:
                continue

            soup = BeautifulSoup(response.content, "xml")

            locations = [
                loc.get_text(strip=True)
                for loc in soup.find_all("loc")
                if loc.get_text(strip=True)
            ]

            # Nested sitemap index
            if soup.find("sitemapindex"):
                queue.extend(
                    loc for loc in locations
                    if loc not in seen_sitemaps
                )

            # Normal URL sitemap
            else:
                for url in locations:

                    if url.lower().split("?")[0].endswith(SKIP_EXT):
                        continue

                    page_urls.add(url)

                    if len(page_urls) >= max_urls:
                        break

        except Exception:
            continue

        if len(page_urls) >= max_urls:
            break

    return sorted(page_urls)[:max_urls]


# --------------------------------------------------
# SCHEMA DETECTION
# --------------------------------------------------

def find_types(data, output):

    if isinstance(data, list):

        for item in data:
            find_types(item, output)

    elif isinstance(data, dict):

        schema_type = data.get("@type")

        if isinstance(schema_type, str):
            output.add(schema_type.split("/")[-1])

        elif isinstance(schema_type, list):
            output.update(
                str(item).split("/")[-1]
                for item in schema_type
            )

        for value in data.values():

            if isinstance(value, (dict, list)):
                find_types(value, output)


def detect_schema(html):

    soup = BeautifulSoup(html, "html.parser")

    types = set()
    invalid_json = 0

    # JSON-LD detection
    for script in soup.find_all(
        "script",
        type="application/ld+json"
    ):

        raw = (
            script.string or script.get_text() or ""
        ).strip()

        if not raw:
            continue

        try:
            data = json.loads(raw)

        except json.JSONDecodeError:

            try:
                cleaned = re.sub(
                    r",\s*([\]}])",
                    r"\1",
                    raw
                )

                data = json.loads(cleaned)

            except json.JSONDecodeError:
                invalid_json += 1
                continue

        find_types(data, types)

    # Microdata detection
    for tag in soup.find_all(attrs={"itemtype": True}):

        itemtype = str(tag.get("itemtype", ""))

        for value in itemtype.split():

            types.add(value.rstrip("/").split("/")[-1])

    return types, invalid_json


# --------------------------------------------------
# PAGE CHECKER
# --------------------------------------------------

def check(url):

    error = "Unable to fetch page"

    for attempt in range(2):

        try:

            response = fetch(url)

            if response.status_code != 200:

                return (
                    url,
                    "⚠️ Error",
                    f"HTTP {response.status_code}"
                )

            types, invalid = detect_schema(response.text)

            if types:

                info = ", ".join(sorted(types))

                if invalid:
                    info += f" (+{invalid} invalid JSON-LD block(s))"

                return url, "✅ Found", info

            if invalid:

                return (
                    url,
                    "❌ Missing",
                    f"No valid schema. {invalid} invalid JSON-LD block(s)"
                )

            return url, "❌ Missing", "No schema found"

        except Exception as e:

            error = str(e)[:120]

            if hasattr(_tls, "session"):
                _tls.session.close()
                del _tls.session

            if attempt == 0:
                time.sleep(1)

    return url, "⚠️ Error", error


# --------------------------------------------------
# MAIN APPLICATION
# --------------------------------------------------

st.title("🔎 Schema Finder")

st.caption(
    "Scan website sitemap URLs and identify pages "
    "with missing or existing structured data."
)

st.divider()

col1, col2 = st.columns([3, 1])

with col1:
    domain = st.text_input(
        "Website URL",
        placeholder="example.com"
    )

with col2:
    max_pages = st.number_input(
        "Maximum Pages",
        min_value=10,
        max_value=5000,
        value=500,
        step=50
    )

start = st.button(
    "🚀 Find Schema",
    type="primary",
    use_container_width=True
)

# --------------------------------------------------
# SCAN EXECUTION
# --------------------------------------------------

if start:

    if not domain.strip():

        st.error("Please enter a website URL.")

    else:

        try:

            base = normalize(domain)

            with st.spinner("Discovering website sitemaps..."):

                urls = sitemap_urls(base, int(max_pages))

            if not urls:
                st.error("No URLs could be discovered.")
                st.stop()

            if len(urls) == 1:

                st.warning(
                    "No readable sitemap was found. "
                    "Only the homepage will be scanned."
                )

            st.info(f"Found {len(urls)} URLs to scan.")

            progress = st.progress(0)
            status_text = st.empty()

            results = {}

            with ThreadPoolExecutor(
                max_workers=WORKERS
            ) as executor:

                futures = {
                    executor.submit(check, url): url
                    for url in urls
                }

                for i, future in enumerate(
                    as_completed(futures), 1
                ):

                    try:
                        url, status, info = future.result()

                    except Exception as e:

                        url = futures[future]
                        status = "⚠️ Error"
                        info = str(e)[:120]

                    results[url] = {
                        "URL": url,
                        "Status": status,
                        "Schema Types": info
                    }

                    status_text.markdown(
                        f"**Checked {i}/{len(urls)}:** `{url}`"
                    )

                    progress.progress(i / len(urls))

            progress.empty()
            status_text.empty()

            df = pd.DataFrame(
                [results[url] for url in urls]
            )

            st.session_state["finder"] = df

            st.success("Schema scanning completed!")

        except Exception as e:

            st.error(f"Scanning failed: {str(e)}")


# --------------------------------------------------
# RESULTS DASHBOARD
# --------------------------------------------------

df = st.session_state.get("finder")

if df is not None and not df.empty:

    st.divider()

    found = int(
        (df["Status"] == "✅ Found").sum()
    )

    missing = int(
        (df["Status"] == "❌ Missing").sum()
    )

    errors = int(
        (df["Status"] == "⚠️ Error").sum()
    )

    total = len(df)

    m1, m2, m3, m4 = st.columns(4)

    m1.metric("Pages Checked", total)
    m2.metric("Schema Found", found)
    m3.metric("Schema Missing", missing)
    m4.metric("Errors / Blocked", errors)

    st.divider()

    # Filters
    show = st.radio(
        "Filter Results",
        [
            "All",
            "✅ Found",
            "❌ Missing",
            "⚠️ Error"
        ],
        horizontal=True
    )

    if show == "All":
        view = df

    else:
        view = df[df["Status"] == show]

    st.dataframe(
        view,
        hide_index=True,
        use_container_width=True,
        column_config={
            "URL": st.column_config.LinkColumn(
                "Page URL"
            ),
            "Status": st.column_config.TextColumn(
                "Status"
            ),
            "Schema Types": st.column_config.TextColumn(
                "Detected Schema Types",
                width="large"
            )
        }
    )

    # CSV Download
    csv = df.to_csv(index=False).encode("utf-8-sig")

    filename = (
        urlparse(normalize(domain)).netloc
        .replace(":", "_")
        + "_schema_results.csv"
    )

    st.download_button(
        "📥 Download Schema Report (CSV)",
        data=csv,
        file_name=filename,
        mime="text/csv",
        use_container_width=True
    )

    st.caption(
        "Note: This tool detects JSON-LD and Microdata. "
        "It does not validate schema against Google's "
        "Rich Results requirements."
    )
