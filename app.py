# =====================================================================
# SCHEMAPULSE UPGRADE BLOCK
# HOW TO APPLY (2 edits to your current file):
#   1. DELETE everything from the line "# --- Main App Execution ---"
#      down to (and including) the line  render_results(st.session_state["scan"])
#      Keep the bottom "View Active URL Exclusion Rules" expander.
#   2. PASTE this whole block in its place (above that expander).
# Optional: pip install playwright && playwright install chromium   (JS rendering)
# Optional: in render_results' Validation tab, change the Severity multiselect
#           options to ["Error", "Warning", "Info"] to show deprecation notes.
# =====================================================================
from concurrent.futures import ThreadPoolExecutor, as_completed
from collections import Counter

UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) '
      'Chrome/120.0.0.0 Safari/537.36')

# ---------------------------------------------------------------------
# FIX 1: FAQPage / HowTo no longer produce Google rich results
# ---------------------------------------------------------------------
RICH_RESULT_FEATURES.pop("FAQPage", None)
RICH_RESULT_FEATURES.pop("HowTo", None)
NO_RICH_RESULT = {
    "FAQPage": "FAQ rich results stopped appearing in Google Search on May 7, 2026. Markup is still valid schema.org, but earns no Google rich result.",
    "HowTo": "HowTo rich results were deprecated by Google in 2023. Markup is still valid schema.org, but earns no Google rich result.",
}

# ---------------------------------------------------------------------
# FIX 2: Ignore-rule presets (default list blocks /shop/, /blog/, /our-services/)
# ---------------------------------------------------------------------
_base_kw = list(IGNORE_KEYWORDS)
IGNORE_PRESETS = {
    "Default (current list)": _base_kw,
    "Ecommerce (keep /shop/ pages)": [k for k in _base_kw if k != "shop"],
    "Publisher (keep blog posts)": [k for k in _base_kw if k != "blog"],
    "Ecommerce + Publisher": [k for k in _base_kw if k not in ("shop", "blog")],
    "Services-heavy (keep our-services)": [k for k in _base_kw if k != "our-services"],
    "No ignore keywords": [],
}

# ---------------------------------------------------------------------
# FIX 3: locale-safe price parsing ("19,99" is 19.99, not 1999)
# ---------------------------------------------------------------------
def to_float(v):
    v = scalar(v)
    if v is None: return None
    s = str(v).strip()
    if re.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d+)?", s):          # 1,299.00
        s = s.replace(",", "")
    elif re.fullmatch(r"-?\d{1,3}(\.\d{3})+,\d{1,2}", s):        # 1.299,00
        s = s.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"-?\d+,\d{1,2}", s):                      # 19,99
        s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None

# ---------------------------------------------------------------------
# FIX 4: sitemap discovery via robots.txt + nested sitemap indexes
# ---------------------------------------------------------------------
def collect_sitemap_urls(base_url, ignore_keywords, max_urls=5000):
    scraper = cloudscraper.create_scraper()
    clean_base = base_url.rstrip('/') + '/'
    queue = []
    try:
        rb = scraper.get(clean_base + "robots.txt", timeout=10)
        if rb.status_code == 200:
            queue += [l.split(":", 1)[1].strip() for l in rb.text.splitlines() if l.lower().startswith("sitemap:")]
    except Exception:
        pass
    queue += [clean_base + f for f in ("sitemap.xml", "sitemap_index.xml", "page-sitemap.xml",
                                        "post-sitemap.xml", "product-sitemap.xml")]
    seen, urls = set(), {clean_base}
    while queue and len(seen) < 60 and len(urls) < max_urls:
        sm = queue.pop(0)
        if sm in seen: continue
        seen.add(sm)
        try:
            resp = scraper.get(sm, timeout=10)
        except Exception:
            continue
        if resp.status_code != 200: continue
        soup = BeautifulSoup(resp.content, "xml")
        locs = [t.text.strip() for t in soup.find_all("loc") if t.text and t.text.strip()]
        if soup.find("sitemapindex"):
            queue += [l for l in locs if l not in seen]
            continue
        for u in locs:
            lu = u.lower()
            if lu.endswith(IGNORE_EXTENSIONS) or any(k in lu for k in ignore_keywords):
                if u.rstrip('/') != clean_base.rstrip('/'):
                    continue
            urls.add(u)
    return sorted(urls)

# ---------------------------------------------------------------------
# FIX 5: optional JS rendering for pages with no schema in raw HTML
# ---------------------------------------------------------------------
def render_pages(urls, progress_cb=None, timeout_ms=20000):
    """Render URLs with one shared headless Chromium. Returns {url: html}. Empty dict if Playwright is missing."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return None
    out = {}
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(user_agent=UA)
            for i, u in enumerate(urls, 1):
                try:
                    page.goto(u, wait_until="networkidle", timeout=timeout_ms)
                    out[u] = page.content()
                except Exception:
                    pass
                if progress_cb: progress_cb(i, len(urls), u)
            browser.close()
    except Exception:
        pass
    return out

# ---------------------------------------------------------------------
# FEATURE 1: page-type classification + expected-schema coverage
# ---------------------------------------------------------------------
EXPECTED_SCHEMA = {
    "Homepage": [("Organization",), ("WebSite",)],
    "Product":  [("Product",), ("BreadcrumbList",)],
    "Service":  [("Service",), ("BreadcrumbList",)],
    "Location": [("LocalBusiness",), ("BreadcrumbList",)],
    "Contact":  [("Organization",)],
    "Article":  [("Article",), ("BreadcrumbList",)],
    "About":    [("Organization",)],
}

def expanded_types(types):
    s = set(types)
    if s & LOCAL_BUSINESS: s |= {"LocalBusiness", "Organization"}
    if s & ARTICLE_TYPES: s.add("Article")
    if s & ORG_TYPES: s.add("Organization")
    if s & PRODUCT_TYPES: s.add("Product")
    return s

def classify_page(url, nodes):
    path = urlparse(url).path.lower().rstrip("/")
    types = {t for n in nodes for t in n["types"]}
    if path == "": return "Homepage"
    if types & PRODUCT_TYPES or re.search(r"/(product|products|p)/", path + "/"): return "Product"
    if types & ARTICLE_TYPES: return "Article"
    for kw, label in (("contact", "Contact"), ("location", "Location"), ("service", "Service"), ("about", "About")):
        if kw in path: return label
    return "Other"

_analyze_schema_core = analyze_schema   # your existing function, wrapped below

def analyze_schema(html, url):
    r = _analyze_schema_core(html, url)
    nodes = r["rich_nodes"]
    found = expanded_types({t for n in nodes for t in n["types"]})
    ptype = classify_page(url, nodes)
    missing = [" / ".join(alts) for alts in EXPECTED_SCHEMA.get(ptype, []) if not found & set(alts)]
    extra = [{"Severity": "Warning", "Schema Type": "(coverage)", "Property": m,
              "Message": f"Expected {m} schema on a {ptype} page but none was found"} for m in missing]
    for t in sorted({t for n in nodes for t in n["types"]} & set(NO_RICH_RESULT)):
        extra.append({"Severity": "Info", "Schema Type": t, "Property": "(rich result)", "Message": NO_RICH_RESULT[t]})
    r["issues"] = r["issues"] + extra
    r["errors"] = sum(1 for i in r["issues"] if i["Severity"] == "Error")
    r["warnings"] = sum(1 for i in r["issues"] if i["Severity"] == "Warning")
    r.update(page_type=ptype, coverage_gaps=len(missing), missing_expected=missing)
    return r

EMPTY_RESULT = {
    "product": "—", "rating": "—", "dups": 0, "content_mismatches": 0, "errors": 0, "warnings": 0,
    "issues": [], "nodes": [], "rich_nodes": [], "children_map": {}, "rich_items": [],
    "raw_blocks": [], "content_checks": [], "id_map_rows": [],
    "page_type": "—", "coverage_gaps": 0, "missing_expected": [],
}

# ---------------------------------------------------------------------
# FEATURE 7: fetch with retries (used inside the thread pool)
# ---------------------------------------------------------------------
def check_schema_robustly(url, retries=2):
    headers = {'User-Agent': UA,
               'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
               'Accept-Language': 'en-US,en;q=0.5'}
    last = "Failed to Fetch"
    for attempt in range(retries + 1):
        try:
            scraper = cloudscraper.create_scraper()
            response = scraper.get(url, headers=headers, timeout=15)
            if response.status_code >= 500 and attempt < retries:
                time.sleep(1.5 * (attempt + 1)); continue
            hl = response.text.lower()
            if "captcha-delivery" in hl or ("cloudflare" in hl and "enable javascript" in hl):
                return {**EMPTY_RESULT, "status": "⚠️ Protected", "info": "Blocked by Anti-Bot Screen (Cloudflare/Sucuri)"}
            if response.status_code != 200:
                return {**EMPTY_RESULT, "status": "⚠️ Error", "info": f"Status Error ({response.status_code})"}
            result = analyze_schema(response.text, url)
            if result["types"]:
                return {**result, "status": "✅ Valid Schema", "info": ", ".join(result["types"])}
            return {**result, "status": "❌ Missing", "info": "No Schema Found (Checked JSON-LD & Microdata)"}
        except requests.exceptions.Timeout:
            last = "Connection Timeout"
        except Exception as e:
            last = f"Failed to Fetch ({e})"
        time.sleep(1.0 * (attempt + 1))
    return {**EMPTY_RESULT, "status": "⚠️ Error", "info": last}

# ---------------------------------------------------------------------
# FEATURE 2: health score + prioritized fix list + coverage matrix
# ---------------------------------------------------------------------
def health_score(r):
    if r["status"].startswith("⚠️"): return None
    if r["status"] == "❌ Missing": return 0
    return max(0, 100 - 15 * r["errors"] - 3 * r["warnings"])

def build_fix_priorities(issues_df):
    iss = issues_df[issues_df["Severity"].isin(["Error", "Warning"])].copy()
    if iss.empty: return pd.DataFrame()
    iss["Issue Pattern"] = (iss["Message"].str.replace(r"'[^']*'", "'…'", regex=True)
                                          .str.replace(r"\d+", "N", regex=True))
    g = (iss.groupby(["Severity", "Schema Type", "Property", "Issue Pattern"])
            .agg(Pages=("URL", "nunique"), Occurrences=("URL", "size"), Example=("URL", "first"))
            .reset_index())
    g["Priority"] = g["Severity"].map({"Error": 10, "Warning": 3}) * g["Pages"]
    return g.sort_values(["Priority", "Occurrences"], ascending=False).reset_index(drop=True)

def build_coverage_matrix(details):
    pages, missing = Counter(), {}
    for r in details.values():
        pt = r.get("page_type")
        if not pt or pt == "—": continue
        pages[pt] += 1
        for m in r.get("missing_expected", []):
            missing.setdefault(pt, Counter())[m] += 1
    rows = []
    for pt, n in pages.items():
        exp = [" / ".join(a) for a in EXPECTED_SCHEMA.get(pt, [])]
        if not exp:
            rows.append({"Page Type": pt, "Pages": n, "Expected Schema": "(no template rule)", "Pages Missing It": 0, "Coverage %": None})
        for label in exp:
            miss = missing.get(pt, Counter()).get(label, 0)
            rows.append({"Page Type": pt, "Pages": n, "Expected Schema": label,
                         "Pages Missing It": miss, "Coverage %": round(100 * (n - miss) / n)})
    return pd.DataFrame(rows).sort_values(["Page Type", "Coverage %"]) if rows else pd.DataFrame()

def render_action_center(scan):
    df, issues_df, details = scan["df"], scan["issues"], scan["details"]
    st.markdown("---")
    st.markdown("### 🎯 SEO Action Center")
    scored = df["Health Score"].dropna()
    c1, c2, c3 = st.columns(3)
    c1.metric("Site Health Score", f"{scored.mean():.0f}/100" if len(scored) else "n/a")
    c2.metric("Pages Scored", len(scored))
    c3.metric("Pages with Coverage Gaps", int((df["Coverage Gaps"] > 0).sum()))
    st.caption("Score per page = 100 − 15 per error − 3 per warning (0 if no schema). Protected/errored pages are excluded.")

    t1, t2 = st.tabs(["🔧 Fix Priorities", "🧭 Template Coverage"])
    with t1:
        fixes = build_fix_priorities(issues_df)
        if fixes.empty:
            st.success("No errors or warnings to prioritize.")
        else:
            st.caption("Issues grouped across pages; priority = severity weight × pages affected. Start at the top.")
            st.dataframe(fixes.head(30), use_container_width=True, hide_index=True,
                         column_config={"Example": st.column_config.LinkColumn("Example URL")})
            st.download_button("📥 Fix list (.csv)", fixes.to_csv(index=False).encode("utf-8"),
                               "schemapulse_fix_priorities.csv", "text/csv")
    with t2:
        cov = build_coverage_matrix(details)
        if cov.empty:
            st.info("No pages could be classified.")
        else:
            st.caption("Pages are classified by schema + URL pattern; coverage = share of pages in that template that include the expected schema.")
            st.dataframe(cov, use_container_width=True, hide_index=True,
                         column_config={"Coverage %": st.column_config.ProgressColumn("Coverage %", min_value=0, max_value=100, format="%d%%")})

# =====================================================================
# MAIN APP EXECUTION (replaces the old one)
# =====================================================================
with st.expander("⚙️ Scan Settings", expanded=False):
    s1, s2, s3 = st.columns(3)
    preset = s1.selectbox("Ignore-rule preset", list(IGNORE_PRESETS))
    extra_ignore = s1.text_input("Extra ignore keywords", placeholder="comma,separated")
    workers = s2.slider("Parallel workers", 1, 12, 6, help="Higher is faster but more likely to trigger rate limits / bot walls.")
    max_pages = s2.number_input("Max pages to scan", 10, 5000, 500, step=50)
    render_js = s3.checkbox("Render JS for pages with no schema", help="Needs Playwright. Catches JSON-LD injected by GTM / SPAs.")

if run_button:
    if not raw_website_input:
        st.error("❗ Please provide a target domain extension before executing.")
    else:
        target_website = normalize_url(raw_website_input)
        ignore_kw = IGNORE_PRESETS[preset] + [k.strip().lower() for k in extra_ignore.split(",") if k.strip()]

        with st.status("🛠️ Mapping sitemap routes (robots.txt + nested indexes)...", expanded=True) as status_box:
            urls_to_check = collect_sitemap_urls(target_website, ignore_kw)[: int(max_pages)]
            st.write(f"📥 {len(urls_to_check)} URLs queued after ignore rules.")
            status_box.update(label="Scanning Target Pipeline Configured!", state="complete", expanded=False)

        if not urls_to_check:
            st.error("❌ Process Halting: No URLs found.")
        else:
            progress_bar = st.progress(0)
            ticker = st.empty()
            results = {}
            with ThreadPoolExecutor(max_workers=int(workers)) as ex:
                futs = {ex.submit(check_schema_robustly, u): u for u in urls_to_check}
                for i, fut in enumerate(as_completed(futs), 1):
                    u = futs[fut]
                    try:
                        results[u] = fut.result()
                    except Exception as e:
                        results[u] = {**EMPTY_RESULT, "status": "⚠️ Error", "info": f"Failed ({e})"}
                    ticker.markdown(f"**Scanned ({i}/{len(urls_to_check)}):** `{u}`")
                    progress_bar.progress(i / len(urls_to_check))

            if render_js:
                missing_urls = [u for u, r in results.items() if r["status"] == "❌ Missing"]
                if missing_urls:
                    def _cb(i, n, u):
                        ticker.markdown(f"**JS-rendering ({i}/{n}):** `{u}`")
                    rendered = render_pages(missing_urls, _cb)
                    if rendered is None:
                        st.warning("Playwright is not installed – skipped JS rendering. Run: pip install playwright && playwright install chromium")
                    else:
                        for u, html in rendered.items():
                            r2 = analyze_schema(html, u)
                            if r2["types"]:
                                results[u] = {**r2, "status": "✅ Valid Schema",
                                              "info": ", ".join(r2["types"]) + " (JS-injected)"}
            ticker.empty()
            progress_bar.empty()

            rows, issue_rows, node_rows = [], [], []
            for url in urls_to_check:                       # keep sitemap order
                r = results[url]
                rows.append({
                    "Target URL Endpoint": url,
                    "Verification Status": r["status"],
                    "Detected Types / Metadata": r["info"],
                    "Page Type": r["page_type"],
                    "Health Score": health_score(r),
                    "Product Schema": r["product"],
                    "AggregateRating": r["rating"],
                    "Duplicate Schema": r["dups"],
                    "Content Mismatches": r["content_mismatches"],
                    "Coverage Gaps": r["coverage_gaps"],
                    "Errors": r["errors"],
                    "Warnings": r["warnings"],
                })
                issue_rows += [{"URL": url, **i} for i in r["issues"]]
                node_rows += [{"URL": url, **n} for n in r["nodes"]]

            st.session_state["scan"] = {
                "df": pd.DataFrame(rows),
                "issues": pd.DataFrame(issue_rows, columns=["URL", "Severity", "Schema Type", "Property", "Message"]),
                "nodes": pd.DataFrame(node_rows, columns=["URL", "Schema Type", "Source", "Level",
                                                          "Properties Found", "Missing Required", "Missing Recommended"]),
                "details": results,
            }

if "scan" in st.session_state:
    render_action_center(st.session_state["scan"])
    render_results(st.session_state["scan"])
