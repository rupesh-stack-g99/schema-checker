import streamlit as st
import requests
import cloudscraper
from bs4 import BeautifulSoup
import extruct
import json
import re
import pandas as pd
import time
from urllib.parse import urlparse

# --- Page Setup & Modern Styling ---
st.set_page_config(
    page_title="SchemaPulse | Deep Schema Extractor",
    page_icon="⚡",
    layout="wide",
    initial_sidebar_state="collapsed"
)

st.markdown("""
    <style>
        [data-testid="stMetricValue"] { font-size: 2.2rem !important; font-weight: 700 !important; }
        #MainMenu {visibility: hidden;}
        footer {visibility: hidden;}
        .centered-header { text-align: center; margin-bottom: 0px; }
        .centered-subheader { text-align: center; font-size: 1.1rem; color: #6c757d; margin-top: 0px; margin-bottom: 15px; }
    </style>
""", unsafe_allow_html=True)

st.markdown("<h1 class='centered-header'>⚡ SchemaPulse</h1>", unsafe_allow_html=True)
st.markdown("<p class='centered-subheader'>Anti-Bot Resilient Multi-Format Structured Data Auditor</p>", unsafe_allow_html=True)
st.markdown(
    "<h2 style='text-align: center; max-width: 900px; margin: 0 auto 30px auto; font-size: 1.25rem; font-weight: 400; line-height: 1.6; color: #b0b3b8;'>"
    "🔍 Audit your live website to verify that schema markup is correctly implemented across your homepage, service pages, and key landing pages."
    "</h2>",
    unsafe_allow_html=True
)

col1, col2, col3 = st.columns([1, 2, 1])
with col2:
    raw_website_input = st.text_input("Target Domain Path", placeholder="example.com", label_visibility="collapsed")
    run_button = st.button("🚀 Start Deep Scan", type="primary", use_container_width=True)

st.markdown("---")

# --- Ignore Rules ---
IGNORE_KEYWORDS = [
    "wp-content", "terms", "condition", "privacy", "policy", "policies",
    "shop", "specials", "payment-plans", "our-services", "/html-sitemap/",
    "awards", "before-after", "blog", "video", "thank-you"
]
IGNORE_EXTENSIONS = (
    ".svg", ".webp", ".pdf", ".jpg", ".jpeg", ".png",
    ".gif", ".ico", "locations.kml", ".kml"
)

# =====================================================================
# Validation rule tables
# req = required (Error) | rec = recommended (Warning) | one_of = at least one needed (Error)
# =====================================================================
RULES = {
    "Product": dict(req=["name"], rec=["image", "description", "sku", "brand", "offers"],
                    one_of=[["review", "aggregateRating", "offers"]]),
    "Offer": dict(req=["price", "priceCurrency"], rec=["availability", "url", "priceValidUntil"]),
    "AggregateOffer": dict(req=["lowPrice", "priceCurrency"], rec=["highPrice", "offerCount"]),
    "AggregateRating": dict(req=["ratingValue"], rec=["bestRating", "worstRating"],
                            one_of=[["ratingCount", "reviewCount"]]),
    "Review": dict(req=["author", "reviewRating"], rec=["datePublished", "reviewBody"]),
    "Rating": dict(req=["ratingValue"], rec=["bestRating"]),
    "Organization": dict(req=["name"], rec=["url", "logo", "sameAs"]),
    "LocalBusiness": dict(req=["name", "address"], rec=["telephone", "url", "image", "openingHoursSpecification", "geo", "priceRange"]),
    "WebSite": dict(req=["url"], rec=["name", "potentialAction"]),
    "WebPage": dict(req=[], rec=["name", "url"]),
    "BreadcrumbList": dict(req=["itemListElement"], rec=[]),
    "ListItem": dict(req=["position"], rec=["name", "item"]),
    "FAQPage": dict(req=["mainEntity"], rec=[]),
    "Question": dict(req=["name", "acceptedAnswer"], rec=[]),
    "Answer": dict(req=["text"], rec=[]),
    "Article": dict(req=["headline"], rec=["author", "datePublished", "image", "publisher"]),
    "Service": dict(req=["name"], rec=["provider", "areaServed", "description"]),
    "PostalAddress": dict(req=[], rec=["streetAddress", "addressLocality", "addressRegion", "postalCode", "addressCountry"]),
}
LOCAL_BUSINESS = {"LocalBusiness", "Dentist", "Physician", "MedicalBusiness", "MedicalClinic", "Restaurant", "Store",
                  "HealthAndBeautyBusiness", "BeautySalon", "HairSalon", "DaySpa", "HomeAndConstructionBusiness",
                  "Plumber", "Electrician", "RoofingContractor", "GeneralContractor", "LegalService", "Attorney",
                  "RealEstateAgent", "AutoRepair", "AutomotiveBusiness", "FinancialService", "ProfessionalService",
                  "Hotel", "Optician", "VeterinaryCare", "Gym", "SportsActivityLocation"}
ARTICLE_TYPES = {"Article", "BlogPosting", "NewsArticle"}
ORG_TYPES = {"Organization", "Corporation", "NGO"}
PRODUCT_TYPES = {"Product", "ProductGroup", "IndividualProduct", "ProductModel"}
AVAILABILITY = {"InStock", "OutOfStock", "PreOrder", "BackOrder", "Discontinued", "InStoreOnly",
                "LimitedAvailability", "OnlineOnly", "PreSale", "SoldOut", "MadeToOrder"}
DATE_PROPS = ("datePublished", "dateModified", "priceValidUntil", "uploadDate", "validFrom")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?)?$")
# Types that legitimately appear many times at top level
DUP_EXEMPT = {"Review", "ListItem", "Question", "Answer", "ImageObject", "Offer", "Rating", "PostalAddress"}
# Types that should normally appear once per page
SINGLETON = {"Organization", "LocalBusiness", "WebSite", "WebPage", "BreadcrumbList", "FAQPage", "Article"}

# --- Helper Functions ---
def normalize_url(url_input):
    url_str = url_input.strip()
    if not url_str: return ""
    if not url_str.startswith(('http://', 'https://')):
        url_str = 'https://' + url_str
    parsed = urlparse(url_str)
    base = f"{parsed.scheme}://{parsed.netloc}"
    return base.rstrip('/') + '/'

def discover_sitemaps(base_url):
    clean_base = base_url.rstrip('/') + '/'
    index_files = ["sitemap.xml", "sitemap_index.xml", "post-sitemap.xml"]
    discovered_sitemaps = []
    scraper = cloudscraper.create_scraper()
    for index_file in index_files:
        index_url = f"{clean_base}{index_file}"
        try:
            response = scraper.get(index_url, timeout=10)
            if response.status_code == 200:
                if index_file == "post-sitemap.xml":
                    discovered_sitemaps.append(index_url)
                    continue
                soup = BeautifulSoup(response.content, 'xml')
                for tag in soup.find_all('loc'):
                    sitemap_loc = tag.text.strip().lower()
                    if "page" in sitemap_loc or "sitemap" in sitemap_loc or "post" in sitemap_loc:
                        discovered_sitemaps.append(tag.text.strip())
        except Exception:
            continue
    if not discovered_sitemaps:
        discovered_sitemaps = [f"{clean_base}page-sitemap.xml", f"{clean_base}post-sitemap.xml", f"{clean_base}sitemap.xml"]
    return list(set(discovered_sitemaps))

def extract_urls_from_sitemaps(base_url, discovered_sitemaps):
    urls = []
    scraper = cloudscraper.create_scraper()
    clean_base = base_url.rstrip('/') + '/'
    urls.append(clean_base)
    for sitemap_url in discovered_sitemaps:
        try:
            response = scraper.get(sitemap_url, timeout=10)
            if response.status_code == 200:
                soup = BeautifulSoup(response.content, 'xml')
                for tag in soup.find_all('loc'):
                    if tag.text:
                        url = tag.text.strip()
                        url_lower = url.lower()
                        if url_lower.endswith(IGNORE_EXTENSIONS) or any(k in url_lower for k in IGNORE_KEYWORDS):
                            if url.rstrip('/') != clean_base.rstrip('/'):
                                continue
                        urls.append(url)
        except Exception:
            pass
    return sorted(list(set(urls)))

# =====================================================================
# Parsing helpers
# =====================================================================
def clean_and_parse_json(raw):
    """Try raw JSON first, then strip full-line // comments and trailing commas."""
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
    cleaned = re.sub(r'^\s*//.*$', '', raw, flags=re.MULTILINE)
    cleaned = re.sub(r',\s*([\]}])', r'\1', cleaned)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        return None

def as_list(v):
    return v if isinstance(v, list) else ([] if v is None else [v])

def short(t):
    return str(t).split('/')[-1].split('#')[-1]

def has_value(v):
    if v is None: return False
    if isinstance(v, str): return v.strip() != ""
    if isinstance(v, (list, dict)): return len(v) > 0
    return True

def scalar(v):
    if isinstance(v, list) and v: v = v[0]
    if isinstance(v, dict): v = v.get("@value", v.get("name"))
    return v

def to_float(v):
    v = scalar(v)
    if v is None: return None
    try:
        return float(str(v).strip())
    except ValueError:
        return None

def canon(d):
    return json.dumps(d, sort_keys=True, default=str)

def identity(n):
    d = n["data"]
    return str(scalar(d.get("@id")) or scalar(d.get("url")) or scalar(d.get("name")) or canon(d))

def normalize_microdata(item):
    if isinstance(item, dict):
        if "type" in item and "properties" in item:
            out = {"@type": [short(t) for t in as_list(item["type"])]}
            for k, v in item["properties"].items():
                out[k] = normalize_microdata(v)
            return out
        return {k: normalize_microdata(v) for k, v in item.items()}
    if isinstance(item, list):
        return [normalize_microdata(i) for i in item]
    return item

def collect_nodes(data, source, out, parent=None, top=True):
    """Flatten every typed entity (any depth) into `out`, remembering parent + whether it is top-level."""
    if isinstance(data, list):
        for i in data:
            collect_nodes(i, source, out, parent, top)
    elif isinstance(data, dict):
        if "@graph" in data:
            collect_nodes(data["@graph"], source, out, None, True)
        types = [short(t) for t in as_list(data.get("@type") or data.get("type")) if isinstance(t, str)]
        idx = parent
        if types:
            out.append({"idx": len(out), "types": types, "data": data, "parent": parent, "top": top, "source": source})
            idx = len(out) - 1
        for k, v in data.items():
            if k in ("@graph", "@context"): continue
            if isinstance(v, (dict, list)):
                collect_nodes(v, source, out, idx, False)

def rule_key(types):
    for t in types:
        if t in RULES: return t
        if t in LOCAL_BUSINESS: return "LocalBusiness"
        if t in ARTICLE_TYPES: return "Article"
        if t in ORG_TYPES: return "Organization"
    return None

def issue(sev, typ, prop, msg):
    return {"Severity": sev, "Schema Type": typ, "Property": prop, "Message": msg}

# =====================================================================
# Validation: properties + values for a single node
# =====================================================================
def validate_node(n, nodes):
    d, T = n["data"], n["types"][0]
    key = rule_key(n["types"])
    rule = RULES.get(key, {})
    I, missing_req, missing_rec = [], [], []

    for p in rule.get("req", []):
        if not has_value(d.get(p)):
            if key == "Offer" and p == "price" and has_value(d.get("priceSpecification")):
                continue
            missing_req.append(p)
            I.append(issue("Error", T, p, f"Required property '{p}' is missing or empty"))
    for group in rule.get("one_of", []):
        if not any(has_value(d.get(p)) for p in group):
            missing_req.append(" | ".join(group))
            I.append(issue("Error", T, " / ".join(group), f"At least one of [{', '.join(group)}] is required"))
    for p in rule.get("rec", []):
        if not has_value(d.get(p)):
            missing_rec.append(p)
            I.append(issue("Warning", T, p, f"Recommended property '{p}' is missing"))

    # URL-like values
    for p in ("url", "logo", "sameAs", "image"):
        for v in as_list(d.get(p)):
            if isinstance(v, str) and v.strip() and not v.strip().lower().startswith(("http://", "https://")):
                I.append(issue("Warning", T, p, f"'{p}' should be an absolute URL (found '{v[:60]}')"))
    # Dates
    for p in DATE_PROPS:
        v = scalar(d.get(p))
        if isinstance(v, str) and v.strip() and not DATE_RE.match(v.strip()):
            I.append(issue("Warning", T, p, f"'{p}' is not valid ISO 8601 (found '{v[:40]}')"))

    # Offer / price validation
    if key in ("Offer", "AggregateOffer"):
        for p in ("price", "lowPrice", "highPrice"):
            if has_value(d.get(p)):
                if to_float(d.get(p)) is None:
                    I.append(issue("Error", T, p, f"'{p}' must be numeric (found '{str(scalar(d.get(p)))[:30]}')"))
                elif "," in str(scalar(d.get(p))):
                    I.append(issue("Warning", T, p, f"'{p}' should not contain thousands separators"))
        cur = scalar(d.get("priceCurrency"))
        if cur and not re.fullmatch(r"[A-Z]{3}", str(cur).strip()):
            I.append(issue("Error", T, "priceCurrency", f"'{cur}' is not a 3-letter ISO 4217 code (e.g. USD)"))
        av = scalar(d.get("availability"))
        if av and short(av) not in AVAILABILITY:
            I.append(issue("Warning", T, "availability", f"'{short(av)}' is not a recognised schema.org ItemAvailability value"))

    # Rating / AggregateRating validation
    if key in ("AggregateRating", "Rating"):
        best, worst = to_float(d.get("bestRating")), to_float(d.get("worstRating"))
        best = 5 if best is None else best
        worst = 1 if worst is None else worst
        if has_value(d.get("ratingValue")):
            rv = to_float(d.get("ratingValue"))
            if rv is None:
                I.append(issue("Error", T, "ratingValue", "ratingValue must be numeric"))
            elif not (worst <= rv <= best):
                I.append(issue("Error", T, "ratingValue", f"ratingValue {rv:g} is outside the range {worst:g}–{best:g}"))
        if key == "AggregateRating":
            for p in ("ratingCount", "reviewCount"):
                if has_value(d.get(p)):
                    c = to_float(d.get(p))
                    if c is None or c <= 0 or c != int(c):
                        I.append(issue("Error", T, p, f"'{p}' must be a positive whole number"))
            parent = nodes[n["parent"]] if n["parent"] is not None else None
            if parent and rule_key(parent["types"]) in ("LocalBusiness", "Organization"):
                I.append(issue("Warning", T, "aggregateRating",
                               f"Attached to {parent['types'][0]}: self-serving reviews are not eligible for Google star snippets"))
            if parent is None and not has_value(d.get("itemReviewed")):
                I.append(issue("Warning", T, "itemReviewed", "Top-level AggregateRating without itemReviewed (orphaned rating)"))
    return I, missing_req, missing_rec

# =====================================================================
# Duplicate schema detection
# =====================================================================
def find_duplicates(nodes):
    I = []
    groups = {}
    for n in nodes:
        if n["top"] and n["types"][0] not in DUP_EXEMPT:
            groups.setdefault((n["types"][0], identity(n)), []).append(n)

    for (t, ident), g in groups.items():
        if len(g) > 1:
            same = len({canon(x["data"]) for x in g}) == 1
            srcs = ", ".join(sorted({x["source"] for x in g}))
            I.append(issue("Error" if same else "Warning", t, "(duplicate)",
                           f"{len(g)}× {t} share identity '{ident[:50]}' – {'identical' if same else 'different'} content; sources: {srcs}"))
    for t in SINGLETON:
        gs = [g for (tt, _), g in groups.items() if tt == t]
        if len(gs) > 1:
            I.append(issue("Warning", t, "(multiple)", f"{len(gs)} different {t} entities on one page (usually plugin/theme conflict)"))

    ar_by_parent = {}
    for n in nodes:
        if "AggregateRating" in n["types"] and n["parent"] is not None:
            ar_by_parent.setdefault(n["parent"], []).append(n)
    for pidx, g in ar_by_parent.items():
        if len(g) > 1:
            I.append(issue("Error", "AggregateRating", "(duplicate)",
                           f"{len(g)} AggregateRating nodes on the same {nodes[pidx]['types'][0]}"))
    return I

# --- Main Schema Inspection Engine ---
def analyze_schema(html, url):
    soup = BeautifulSoup(html, 'html.parser')
    nodes, issues, raw_blocks = [], [], []

    for i, script in enumerate(soup.find_all('script', type='application/ld+json'), 1):
        raw = (script.string or script.get_text() or "").strip()
        if not raw:
            issues.append(issue("Error", "JSON-LD", f"block #{i}", "Empty JSON-LD script block"))
            continue
        parsed = clean_and_parse_json(raw)
        if parsed is None:
            issues.append(issue("Error", "JSON-LD", f"block #{i}", "Invalid JSON – block cannot be parsed"))
            continue
        raw_blocks.append({"source": f"JSON-LD #{i}", "payload": parsed})
        collect_nodes(parsed, "JSON-LD", nodes)

    try:
        md = extruct.extract(html, base_url=url, syntaxes=['microdata'])
        for idx, item in enumerate(md.get('microdata', []), 1):
            norm = normalize_microdata(item)
            raw_blocks.append({"source": f"Microdata #{idx}", "payload": norm})
            collect_nodes(norm, "Microdata", nodes)
    except Exception:
        pass

    node_rows = []
    for n in nodes:
        node_issues, mreq, mrec = validate_node(n, nodes)
        issues.extend(node_issues)
        node_rows.append({
            "Schema Type": ", ".join(n["types"]),
            "Source": n["source"],
            "Level": "Top-level" if n["top"] else f"Nested in {nodes[n['parent']]['types'][0]}" if n["parent"] is not None else "Nested",
            "Properties Found": ", ".join(k for k, v in n["data"].items() if not k.startswith("@") and has_value(v)),
            "Missing Required": ", ".join(mreq),
            "Missing Recommended": ", ".join(mrec),
        })

    dup_issues = find_duplicates(nodes)
    issues.extend(dup_issues)

    # Product & AggregateRating detection
    products = [n for n in nodes if PRODUCT_TYPES & set(n["types"])]
    ratings = [n for n in nodes if "AggregateRating" in n["types"]]
    if products and not ratings:
        issues.append(issue("Warning", "Product", "aggregateRating", "Product schema found but no AggregateRating anywhere on the page"))

    rating_txt = "—"
    if ratings:
        d = ratings[0]["data"]
        cnt = scalar(d.get("ratingCount")) or scalar(d.get("reviewCount")) or "?"
        rating_txt = f"✅ {scalar(d.get('ratingValue'))}/{scalar(d.get('bestRating')) or 5} ({cnt})"
        if len(ratings) > 1: rating_txt += f" +{len(ratings) - 1} more"

    types = sorted({t for n in nodes for t in n["types"]})
    return {
        "types": types,
        "product": f"✅ Yes ({len(products)})" if products else "—",
        "rating": rating_txt,
        "dups": len(dup_issues),
        "errors": sum(1 for i in issues if i["Severity"] == "Error"),
        "warnings": sum(1 for i in issues if i["Severity"] == "Warning"),
        "issues": issues,
        "nodes": node_rows,
        "raw_blocks": raw_blocks,
    }

def check_schema_robustly(url):
    scraper = cloudscraper.create_scraper()
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
        'Accept-Language': 'en-US,en;q=0.5'
    }
    base = {
        "product": "—", "rating": "—", "dups": 0,
        "errors": 0, "warnings": 0, "issues": [],
        "nodes": [], "raw_blocks": []
    }
    try:
        response = scraper.get(url, headers=headers, timeout=15)
        html_lower = response.text.lower()
        if "captcha-delivery" in html_lower or ("cloudflare" in html_lower and "enable javascript" in html_lower):
            return {**base, "status": "⚠️ Protected", "info": "Blocked by Anti-Bot Screen (Cloudflare/Sucuri)"}
        if response.status_code != 200:
            return {**base, "status": "⚠️ Error", "info": f"Status Error ({response.status_code})"}

        result = analyze_schema(response.text, url)
        if result["types"]:
            return {**result, "status": "✅ Valid Schema", "info": ", ".join(result["types"])}
        # Nothing parsed – still report broken JSON-LD blocks if any
        return {**result, "status": "❌ Missing", "info": "No Schema Found (Checked JSON-LD & Microdata)"}

    except requests.exceptions.Timeout:
        return {**base, "status": "⚠️ Error", "info": "Connection Timeout"}
    except Exception as e:
        return {**base, "status": "⚠️ Error", "info": f"Failed to Fetch ({str(e)})"}

# =====================================================================
# Results rendering (reads from session_state so filters don't reset the scan)
# =====================================================================
def render_results(scan):
    df, issues_df, nodes_df = scan["df"], scan["issues"], scan["nodes"]
    details_map = scan.get("details", {})

    total_count = len(df)
    valid_count = len(df[df["Verification Status"] == "✅ Valid Schema"])
    missing_count = len(df[df["Verification Status"] == "❌ Missing"])
    error_count = total_count - (valid_count + missing_count)

    st.markdown("### 📈 Verification Performance")
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Total Pages Checked", total_count)
    m2.metric("Schema Found Pages", valid_count)
    m3.metric("Missing Schema Pages", missing_count, delta=f"-{missing_count}" if missing_count > 0 else None, delta_color="inverse")
    m4.metric("Error/Protected Pages", error_count, delta=f"{error_count} flagged" if error_count > 0 else None, delta_color="off")

    n1, n2, n3, n4 = st.columns(4)
    n1.metric("Pages with Product", int(df["Product Schema"].str.startswith("✅").sum()))
    n2.metric("Pages with AggregateRating", int(df["AggregateRating"].str.startswith("✅").sum()))
    n3.metric("Pages with Duplicates", int((df["Duplicate Schema"] > 0).sum()))
    n4.metric("Pages with Schema Errors", int((df["Errors"] > 0).sum()))

    st.markdown("<br>", unsafe_allow_html=True)
    tab1, tab2, tab3, tab4 = st.tabs(["📋 Inspection Data Stream", "🧪 Validation Issues", "🧩 Schema Properties", "📦 Data Export Panel"])

    with tab1:
        st.subheader("Data Overview Table")
        st.dataframe(
            df, use_container_width=True, hide_index=True,
            column_config={
                "Target URL Endpoint": st.column_config.LinkColumn("Target URL Endpoint", width="large"),
                "Verification Status": st.column_config.TextColumn("Verification Status", width="medium"),
                "Detected Types / Metadata": st.column_config.TextColumn("Detected Types / Metadata", width="large"),
            }
        )

        st.markdown("---")
        st.subheader("🔎 Detailed Breakdown by URL")

        filter_col1, filter_col2 = st.columns([2, 1])
        url_search = filter_col1.text_input("Filter URLs", placeholder="Search path or slug (e.g., /services/ or /contact/)...")
        status_filter = filter_col2.selectbox("Filter by Status", ["All Pages", "✅ Valid Schema", "❌ Missing", "⚠️ Protected / Error"])

        matched_pages = 0
        for _, row in df.iterrows():
            page_url = row["Target URL Endpoint"]
            page_status = row["Verification Status"]

            if url_search and url_search.lower() not in page_url.lower():
                continue
            if status_filter != "All Pages":
                if status_filter == "⚠️ Protected / Error" and not page_status.startswith("⚠️"):
                    continue
                elif status_filter != "⚠️ Protected / Error" and page_status != status_filter:
                    continue

            matched_pages += 1
            page_data = details_map.get(page_url, {})
            err_cnt = row["Errors"]
            warn_cnt = row["Warnings"]
            badge_summary = f"{page_status}  |  Types: {row['Detected Types / Metadata']}  |  Errors: {err_cnt}, Warnings: {warn_cnt}"

            with st.expander(f"**{page_url}** — {badge_summary}", expanded=False):
                st.markdown(f"**Live Endpoint:** [{page_url}]({page_url})")

                c1, c2, c3, c4 = st.columns(4)
                c1.metric("Product Schema", row["Product Schema"])
                c2.metric("AggregateRating", row["AggregateRating"])
                c3.metric("Errors", err_cnt)
                c4.metric("Warnings", warn_cnt)

                page_issues = page_data.get("issues", [])
                if page_issues:
                    st.markdown("##### 🧪 Validation Issues")
                    st.dataframe(pd.DataFrame(page_issues), use_container_width=True, hide_index=True)
                elif page_status == "✅ Valid Schema":
                    st.success("All detected schema nodes passed validation without errors or warnings.")
                else:
                    st.warning(f"Status: {row['Detected Types / Metadata']}")

                page_nodes = page_data.get("nodes", [])
                if page_nodes:
                    st.markdown("##### 🧩 Extracted Entities & Properties")
                    st.dataframe(pd.DataFrame(page_nodes), use_container_width=True, hide_index=True)

                raw_blocks = page_data.get("raw_blocks", [])
                if raw_blocks:
                    st.markdown("##### 📄 Raw Structured Data Payload")
                    for block in raw_blocks:
                        st.caption(f"Source: {block['source']}")
                        st.json(block["payload"], expanded=False)

        if matched_pages == 0:
            st.info("No URLs match the active filter criteria.")

    with tab2:
        st.subheader("Validation Issues")
        if issues_df.empty:
            st.success("No validation issues detected.")
        else:
            f1, f2 = st.columns(2)
            sev = f1.multiselect("Severity", ["Error", "Warning"], default=["Error", "Warning"])
            typ = f2.multiselect("Schema Type", sorted(issues_df["Schema Type"].unique()))
            view = issues_df[issues_df["Severity"].isin(sev)]
            if typ:
                view = view[view["Schema Type"].isin(typ)]
            st.dataframe(view, use_container_width=True, hide_index=True,
                         column_config={"URL": st.column_config.LinkColumn("URL")})

    with tab3:
        st.subheader("Schema Nodes & Properties")
        if nodes_df.empty:
            st.info("No schema nodes found.")
        else:
            st.dataframe(nodes_df, use_container_width=True, hide_index=True,
                         column_config={"URL": st.column_config.LinkColumn("URL")})

    with tab4:
        st.subheader("Download Artifacts")
        c1, c2, c3 = st.columns(3)
        c1.download_button("📥 Summary (.csv)", df.to_csv(index=False).encode('utf-8'),
                           "schemapulse_scan_results.csv", "text/csv")
        c2.download_button("📥 Validation Issues (.csv)", issues_df.to_csv(index=False).encode('utf-8'),
                           "schemapulse_validation_issues.csv", "text/csv")
        c3.download_button("📥 Schema Properties (.csv)", nodes_df.to_csv(index=False).encode('utf-8'),
                           "schemapulse_schema_properties.csv", "text/csv")

# --- Main App Execution ---
if run_button:
    if not raw_website_input:
        st.error("❗ Please provide a target domain extension before executing.")
    else:
        target_website = normalize_url(raw_website_input)

        with st.status("🛠️ Mapping Sitemap Routes & Bypassing Anti-Bot Walls...", expanded=True) as status_box:
            st.write("🕵️ Discovering active sitemaps...")
            sitemaps_to_run = discover_sitemaps(target_website)
            st.write("📥 Loading pages and ignoring system noise...")
            urls_to_check = extract_urls_from_sitemaps(target_website, sitemaps_to_run)
            status_box.update(label="Scanning Target Pipeline Configured!", state="complete", expanded=False)

        if not urls_to_check:
            st.error("❌ Process Halting: No URLs found.")
        else:
            progress_bar = st.progress(0)
            status_ticker = st.empty()
            rows, issue_rows, node_rows = [], [], []
            url_details = {}

            for index, url in enumerate(urls_to_check):
                status_ticker.markdown(f"**Inspecting Node ({index + 1}/{len(urls_to_check)}):** `{url}`")
                r = check_schema_robustly(url)
                url_details[url] = r

                rows.append({
                    "Target URL Endpoint": url,
                    "Verification Status": r["status"],
                    "Detected Types / Metadata": r["info"],
                    "Product Schema": r["product"],
                    "AggregateRating": r["rating"],
                    "Duplicate Schema": r["dups"],
                    "Errors": r["errors"],
                    "Warnings": r["warnings"],
                })
                issue_rows += [{"URL": url, **i} for i in r["issues"]]
                node_rows += [{"URL": url, **n} for n in r["nodes"]]
                progress_bar.progress((index + 1) / len(urls_to_check))
                time.sleep(0.1)

            status_ticker.empty()
            progress_bar.empty()

            st.session_state["scan"] = {
                "df": pd.DataFrame(rows),
                "issues": pd.DataFrame(issue_rows, columns=["URL", "Severity", "Schema Type", "Property", "Message"]),
                "nodes": pd.DataFrame(node_rows, columns=["URL", "Schema Type", "Source", "Level",
                                                          "Properties Found", "Missing Required", "Missing Recommended"]),
                "details": url_details,
            }

if "scan" in st.session_state:
    render_results(st.session_state["scan"])

# --- Bottom Collapsible Exclusions View (Closed by Default) ---
st.markdown("<br><br>", unsafe_allow_html=True)
with st.expander("⚙️ View Active URL Exclusion Rules (Closed by Default)"):
    st.markdown("To speed up auditing, the crawler automatically ignores non-contextual pages or complex non-HTML document objects.")
    col_ex1, col_ex2 = st.columns(2)
    with col_ex1:
        st.write("**Ignored Keywords:**")
        st.code(", ".join(IGNORE_KEYWORDS))
    with col_ex2:
        st.write("**Ignored Extensions & Document Assets:**")
        st.code(", ".join(IGNORE_EXTENSIONS))
