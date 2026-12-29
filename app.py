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

st.set_page_config(page_title="Schema Finder", page_icon="🔎", layout="wide")

WORKERS = 6
TIMEOUT = 15
MAX_SITEMAPS = 100
SKIP_EXT = (".svg", ".webp", ".pdf", ".jpg", ".jpeg",
            ".png", ".gif", ".ico", ".kml", ".zip")
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)
_tls = threading.local()


def get_session():
    if not hasattr(_tls, "session"):
        session = requests.Session()
        session.headers.update({"User-Agent": USER_AGENT})
        _tls.session = session
    return _tls.session


def fetch(url, timeout=TIMEOUT):
    return get_session().get(url, timeout=timeout, allow_redirects=True)


def normalize(domain):
    domain = domain.strip()
    if not domain.startswith(("http://", "https://")):
        domain = "https://" + domain
    parsed = urlparse(domain)
    if not parsed.netloc:
        raise ValueError("Please enter a valid website URL.")
    return f"{parsed.scheme}://{parsed.netloc}/"


def sitemap_urls(base, max_urls):
    queue, seen, pages = [], set(), {base}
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

    queue.extend(base + name for name in [
        "sitemap.xml", "sitemap_index.xml", "wp-sitemap.xml",
        "page-sitemap.xml", "post-sitemap.xml",
        "product-sitemap.xml", "category-sitemap.xml"])

    while queue and len(seen) < MAX_SITEMAPS and len(pages) < max_urls:
        sitemap = queue.pop(0)
        if sitemap in seen:
            continue
        seen.add(sitemap)
        try:
            response = fetch(sitemap)
            if response.status_code != 200:
                continue
            soup = BeautifulSoup(response.content, "xml")
            locations = [loc.get_text(strip=True) for loc in soup.find_all("loc")
                         if loc.get_text(strip=True)]
            if soup.find("sitemapindex"):
                queue.extend(x for x in locations if x not in seen)
            else:
                for url in locations:
                    if url.lower().split("?")[0].endswith(SKIP_EXT):
                        continue
                    pages.add(url)
                    if len(pages) >= max_urls:
                        break
        except Exception:
            continue
    return sorted(pages)[:max_urls]


# ---------------- SCHEMA DETECTION AND VALIDATION ----------------

# type: (required, recommended). "a|b" means at least one of them.
RULES = {
    "Product": (["name", "offers|review|aggregateRating"], ["image", "description"]),
    "Offer": (["price|priceSpecification"], ["priceCurrency", "availability"]),
    "AggregateOffer": (["lowPrice", "priceCurrency"], ["highPrice", "offerCount"]),
    "AggregateRating": (["ratingValue", "ratingCount|reviewCount"], []),
    "Review": (["author", "reviewRating"], ["datePublished"]),
    "Article": ([], ["headline", "image", "author", "datePublished", "dateModified"]),
    "LocalBusiness": (["name", "address"],
                      ["telephone", "url", "openingHoursSpecification", "geo"]),
    "Organization": ([], ["name", "url", "logo"]),
    "BreadcrumbList": (["itemListElement"], []),
    "Event": (["name", "startDate", "location"], ["endDate", "image", "offers"]),
    "Recipe": (["name", "image"], ["recipeIngredient", "recipeInstructions"]),
    "VideoObject": (["name", "thumbnailUrl", "uploadDate"], ["description"]),
    "JobPosting": (["title", "description", "datePosted", "hiringOrganization",
                    "jobLocation|jobLocationType"], ["baseSalary", "validThrough"]),
}
ALIASES = {
    "NewsArticle": "Article", "BlogPosting": "Article",
    "Restaurant": "LocalBusiness", "Store": "LocalBusiness",
    "Dentist": "LocalBusiness", "MedicalClinic": "LocalBusiness",
}
EMPTY = (None, "", [], {})


def walk(data):
    if isinstance(data, list):
        for item in data:
            yield from walk(item)
    elif isinstance(data, dict):
        yield data
        for value in data.values():
            yield from walk(value)


def validate(html):
    """Return (errors, warnings) as sorted lists of text."""
    errors, warnings, nodes = set(), set(), []
    soup = BeautifulSoup(html, "html.parser")

    for n, tag in enumerate(soup.find_all("script", type="application/ld+json"), 1):
        raw = (tag.string or tag.get_text() or "").strip()
        if not raw:
            continue
        try:
            nodes.extend(walk(json.loads(raw)))
        except json.JSONDecodeError as e:
            errors.add(f"JSON-LD block {n}: {e.msg} (line {e.lineno}, col {e.colno})")

    # Merge nodes sharing an @id, so references (common in Yoast) resolve.
    by_id = {}
    for node in nodes:
        if isinstance(node.get("@id"), str):
            by_id.setdefault(node["@id"], {}).update(node)

    for node in nodes:
        if isinstance(node.get("@id"), str):
            node = by_id[node["@id"]]
        types = node.get("@type", [])
        types = types if isinstance(types, list) else [types]
        for t in {str(x).split("/")[-1] for x in types}:
            rule = ALIASES.get(t, t)
            if rule not in RULES:
                continue
            required, recommended = RULES[rule]
            for group, bucket in ((required, errors), (recommended, warnings)):
                for field in group:
                    if all(node.get(k) in EMPTY for k in field.split("|")):
                        bucket.add(f"{t}: missing {field.replace('|', ' or ')}")

            if rule == "BreadcrumbList":
                items = node.get("itemListElement") or []
                items = items if isinstance(items, list) else [items]
                for i, item in enumerate(items, 1):
                    if not isinstance(item, dict):
                        continue
                    target = item.get("item")
                    if isinstance(target, dict):
                        target_name = target.get("name") or by_id.get(target.get("@id"), {}).get("name")
                    else:
                        target_name = None
                    if item.get("position") in EMPTY:
                        errors.add(f"Breadcrumb {i}: missing position")
                    if not (item.get("name") or target_name):
                        errors.add(f"Breadcrumb {i}: missing name")
                    if not target and i < len(items):
                        errors.add(f"Breadcrumb {i}: missing item URL")

    return sorted(errors), sorted(warnings)


def detect_types(html):
    """All schema types on the page: JSON-LD and Microdata."""
    soup = BeautifulSoup(html, "html.parser")
    types = set()
    for script in soup.find_all("script", type="application/ld+json"):
        raw = (script.string or script.get_text() or "").strip()
        try:
            # Tolerate trailing commas here; validate() still reports them.
            data = json.loads(re.sub(r",\s*([\]}])", r"\1", raw))
        except json.JSONDecodeError:
            continue
        for node in walk(data):
            t = node.get("@type", [])
            types.update(str(x).split("/")[-1]
                         for x in (t if isinstance(t, list) else [t]))
    for tag in soup.find_all(attrs={"itemtype": True}):
        for value in str(tag.get("itemtype", "")).split():
            types.add(value.rstrip("/").split("/")[-1])
    return types


# ---------------- PAGE CHECKER ----------------

def row(url, status, types="", errors="", warnings=""):
    return {"URL": url, "Status": status, "Schema Types": types,
            "Errors": errors, "Warnings": warnings}


def check(url):
    error = "Unable to fetch page"
    for attempt in range(2):
        try:
            response = fetch(url)
            if response.status_code != 200:
                return row(url, "⚠️ Fetch Error", errors=f"HTTP {response.status_code}")
            types = detect_types(response.text)
            errs, warns = validate(response.text)
            if errs:
                status = "🛠️ Schema Errors"
            elif types:
                status = "✅ Found"
            else:
                status = "❌ Missing"
            return row(url, status, ", ".join(sorted(types)),
                       "; ".join(errs), "; ".join(warns))
        except Exception as e:
            error = str(e)[:120]
            if hasattr(_tls, "session"):
                _tls.session.close()
                del _tls.session
            if attempt == 0:
                time.sleep(1)
    return row(url, "⚠️ Fetch Error", errors=error)


# ---------------- MAIN APPLICATION ----------------

st.title("🔎 Schema Finder")
st.caption("Scan sitemap URLs for missing structured data and schema problems.")
st.divider()

col1, col2 = st.columns([3, 1])
with col1:
    domain = st.text_input("Website URL", placeholder="example.com")
with col2:
    max_pages = st.number_input("Maximum Pages", min_value=10,
                                max_value=5000, value=500, step=50)

if st.button("🚀 Find Schema", type="primary", use_container_width=True):
    if not domain.strip():
        st.error("Please enter a website URL.")
    else:
        try:
            base = normalize(domain)
            with st.spinner("Discovering website sitemaps..."):
                urls = sitemap_urls(base, int(max_pages))
            if len(urls) == 1:
                st.warning("No readable sitemap was found. "
                           "Only the homepage will be scanned.")
            st.info(f"Found {len(urls)} URLs to scan.")
            progress = st.progress(0)
            status_text = st.empty()
            results = {}
            with ThreadPoolExecutor(max_workers=WORKERS) as executor:
                futures = {executor.submit(check, url): url for url in urls}
                for i, future in enumerate(as_completed(futures), 1):
                    url = futures[future]
                    try:
                        results[url] = future.result()
                    except Exception as e:
                        results[url] = row(url, "⚠️ Fetch Error", errors=str(e)[:120])
                    status_text.markdown(f"**Checked {i}/{len(urls)}:** `{url}`")
                    progress.progress(i / len(urls))
            progress.empty()
            status_text.empty()
            st.session_state["finder"] = pd.DataFrame([results[u] for u in urls])
            st.session_state["site"] = urlparse(base).netloc.replace(":", "_")
            st.success("Schema scanning completed!")
        except Exception as e:
            st.error(f"Scanning failed: {e}")

df = st.session_state.get("finder")
if df is not None and not df.empty:
    st.divider()
    statuses = ["✅ Found", "🛠️ Schema Errors", "❌ Missing", "⚠️ Fetch Error"]
    cols = st.columns(5)
    cols[0].metric("Pages Checked", len(df))
    for col, s in zip(cols[1:], statuses):
        col.metric(s, int((df["Status"] == s).sum()))
    st.divider()

    show = st.radio("Filter Results", ["All"] + statuses, horizontal=True)
    view = df if show == "All" else df[df["Status"] == show]
    st.dataframe(view, hide_index=True, use_container_width=True, column_config={
        "URL": st.column_config.LinkColumn("Page URL"),
        "Schema Types": st.column_config.TextColumn("Detected Types", width="medium"),
        "Errors": st.column_config.TextColumn("Errors", width="large"),
        "Warnings": st.column_config.TextColumn("Warnings", width="large"),
    })
    st.download_button(
        "📥 Download Schema Report (CSV)",
        data=df.to_csv(index=False).encode("utf-8-sig"),
        file_name=st.session_state["site"] + "_schema_results.csv",
        mime="text/csv",
        use_container_width=True,
    )
    st.caption("Note: Errors and warnings come from built-in rules for common "
               "JSON-LD types. They are not Google's Rich Results Test. "
               "Microdata is detected but not validated.")
