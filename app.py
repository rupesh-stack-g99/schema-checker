import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse

import cloudscraper
import pandas as pd
import streamlit as st
from bs4 import BeautifulSoup

st.set_page_config(page_title="Schema Finder", page_icon="🔎", layout="wide")

_v = tuple(int(x) for x in st.__version__.split(".")[:2] if x.isdigit())
STRETCH = {"width": "stretch"} if _v >= (1, 50) else {"use_container_width": True}

try:
    import lxml  # noqa: F401
    PARSER = "lxml"
except ImportError:
    PARSER = "html.parser"

SKIP_EXT = (".svg", ".webp", ".pdf", ".jpg", ".jpeg", ".png", ".gif", ".ico", ".kml", ".xml", ".zip")
_tls = threading.local()


def scraper():
    if getattr(_tls, "s", None) is None:
        _tls.s = cloudscraper.create_scraper()
    return _tls.s


def normalize(domain):
    d = domain.strip()
    if not d.startswith(("http://", "https://")):
        d = "https://" + d
    p = urlparse(d)
    return f"{p.scheme}://{p.netloc}/"


def sitemap_urls(base, max_urls):
    """Collect page URLs from robots.txt sitemaps + common sitemap files, following nested indexes."""
    s = cloudscraper.create_scraper()
    queue = []
    try:
        r = s.get(base + "robots.txt", timeout=10)
        if r.status_code == 200:
            queue += [l.split(":", 1)[1].strip() for l in r.text.splitlines() if l.lower().startswith("sitemap:")]
    except Exception:
        pass
    queue += [base + f for f in ("sitemap.xml", "sitemap_index.xml", "page-sitemap.xml", "post-sitemap.xml", "product-sitemap.xml")]
    seen, urls = set(), {base}
    while queue and len(seen) < 60 and len(urls) < max_urls:
        sm = queue.pop(0)
        if sm in seen:
            continue
        seen.add(sm)
        try:
            r = s.get(sm, timeout=10)
        except Exception:
            continue
        if r.status_code != 200:
            continue
        soup = BeautifulSoup(r.content, "xml")
        locs = [t.text.strip() for t in soup.find_all("loc") if t.text.strip()]
        if soup.find("sitemapindex"):
            queue += [l for l in locs if l not in seen]
        else:
            urls.update(u for u in locs if not u.lower().endswith(SKIP_EXT))
    return sorted(urls)[:max_urls]


def find_types(data, out):
    if isinstance(data, list):
        for i in data:
            find_types(i, out)
    elif isinstance(data, dict):
        t = data.get("@type")
        if isinstance(t, str):
            out.add(t.split("/")[-1])
        elif isinstance(t, list):
            out.update(str(x).split("/")[-1] for x in t)
        for v in data.values():
            if isinstance(v, (dict, list)):
                find_types(v, out)


def detect_schema(html):
    """Return (set_of_types, bad_json_ld_blocks)."""
    soup = BeautifulSoup(html, PARSER)
    types, bad = set(), 0
    for sc in soup.find_all("script", type="application/ld+json"):
        raw = (sc.string or sc.get_text() or "").strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            try:
                data = json.loads(re.sub(r",\s*([\]}])", r"\1", raw))
            except json.JSONDecodeError:
                bad += 1
                continue
        find_types(data, types)
    for tag in soup.find_all(attrs={"itemtype": True}):
        types.update(x.split("/")[-1] for x in str(tag["itemtype"]).split())
    return types, bad


def check(url):
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}
    err = "Failed to fetch"
    for attempt in range(2):
        try:
            r = scraper().get(url, headers=headers, timeout=15)
            if r.status_code != 200:
                return url, "⚠️ Error", f"HTTP {r.status_code}"
            types, bad = detect_schema(r.text)
            if types:
                note = f" (+{bad} invalid JSON-LD block)" if bad else ""
                return url, "✅ Found", ", ".join(sorted(types)) + note
            return url, "❌ Missing", f"{bad} invalid JSON-LD block(s)" if bad else "No schema found"
        except Exception as e:
            _tls.s = None
            err = str(e)[:80]
            time.sleep(1)
    return url, "⚠️ Error", err


st.title("🔎 Schema Finder")
st.caption("Finds every page in the sitemap and tells you which pages have schema and which don't (JSON-LD + Microdata).")

c1, c2, c3 = st.columns([3, 1, 1])
domain = c1.text_input("Website", placeholder="example.com", label_visibility="collapsed")
workers = c2.slider("Workers", 1, 12, 6, help="Higher = faster, but more chance of getting blocked")
max_pages = c3.number_input("Max pages", 10, 5000, 500, step=50)

if st.button("🚀 Find Schema", type="primary", **STRETCH):
    if not domain.strip():
        st.error("Enter a website first.")
    else:
        base = normalize(domain)
        with st.spinner("Reading sitemap..."):
            urls = sitemap_urls(base, int(max_pages))
        if len(urls) <= 1:
            st.warning("Only the homepage was found: no readable sitemap. Scanning the homepage only.")
        bar, note = st.progress(0), st.empty()
        results = {}
        with ThreadPoolExecutor(max_workers=int(workers)) as ex:
            futs = [ex.submit(check, u) for u in urls]
            for i, f in enumerate(as_completed(futs), 1):
                u, status, info = f.result()
                results[u] = (status, info)
                note.markdown(f"Checked **{i}/{len(urls)}**: `{u}`")
                bar.progress(i / len(urls))
        bar.empty(); note.empty()
        st.session_state["finder"] = pd.DataFrame(
            [{"URL": u, "Status": results[u][0], "Schema Types": results[u][1]} for u in urls])

df = st.session_state.get("finder")
if df is not None:
    found = int((df["Status"] == "✅ Found").sum())
    missing = int((df["Status"] == "❌ Missing").sum())
    errors = int((df["Status"] == "⚠️ Error").sum())
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Pages Checked", len(df))
    m2.metric("Schema Found", found)
    m3.metric("Schema Missing", missing)
    m4.metric("Errors / Blocked", errors)

    show = st.radio("Show", ["All", "✅ Found", "❌ Missing", "⚠️ Error"], horizontal=True)
    view = df if show == "All" else df[df["Status"] == show]
    st.dataframe(view, hide_index=True, **STRETCH,
                 column_config={"URL": st.column_config.LinkColumn("URL")})
    st.download_button("📥 Download CSV", df.to_csv(index=False).encode("utf-8"), "schema_results.csv", "text/csv")
