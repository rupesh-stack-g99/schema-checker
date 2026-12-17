import streamlit as st
import requests
import cloudscraper
from bs4 import BeautifulSoup
import extruct
import json
import re
import pandas as pd
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse, quote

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

UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) '
      'Chrome/120.0.0.0 Safari/537.36')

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
IGNORE_PRESETS = {
    "Default (current list)": list(IGNORE_KEYWORDS),
    "Ecommerce (keep /shop/ pages)": [k for k in IGNORE_KEYWORDS if k != "shop"],
    "Publisher (keep blog posts)": [k for k in IGNORE_KEYWORDS if k != "blog"],
    "Ecommerce + Publisher": [k for k in IGNORE_KEYWORDS if k not in ("shop", "blog")],
    "Services-heavy (keep our-services)": [k for k in IGNORE_KEYWORDS if k != "our-services"],
    "No ignore keywords": [],
}

# =====================================================================
# Validation rule tables & Google Rich Result Eligibility Mapping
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
    "VideoObject": dict(req=["name", "thumbnailUrl", "uploadDate"], rec=["description", "contentUrl", "duration"]),
    "Event": dict(req=["name", "startDate", "location"], rec=["description", "image", "offers", "performer"]),
    "Recipe": dict(req=["name", "image"], rec=["author", "datePublished", "description", "prepTime", "cookTime", "recipeIngredient", "recipeInstructions"]),
    "HowTo": dict(req=["name", "step"], rec=["description", "image", "totalTime"]),
}

# FAQPage / HowTo intentionally absent: Google no longer shows these as rich results.
RICH_RESULT_FEATURES = {
    "Product": "🛍️ Product snippets",
    "ProductGroup": "🛍️ Product snippets",
    "IndividualProduct": "🛍️ Product snippets",
    "ProductModel": "🛍️ Product snippets",
    "BreadcrumbList": "🧭 Breadcrumbs",
    "Article": "📰 Articles",
    "BlogPosting": "📰 Articles",
    "NewsArticle": "📰 Articles",
    "LocalBusiness": "📍 Local business",
    "Organization": "🏢 Organization / Logo",
    "WebSite": "🔍 Sitelinks search box",
    "Review": "⭐ Review snippets",
    "AggregateRating": "⭐ Review snippets",
    "VideoObject": "🎬 Videos",
    "Event": "📅 Events",
    "Recipe": "🍳 Recipes",
}
NO_RICH_RESULT = {
    "FAQPage": "FAQ rich results stopped appearing in Google Search on May 7, 2026. Markup is still valid schema.org, but earns no Google rich result.",
    "HowTo": "HowTo rich results were deprecated by Google in 2023. Markup is still valid schema.org, but earns no Google rich result.",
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
DATE_PROPS = ("datePublished", "dateModified", "priceValidUntil", "uploadDate", "validFrom", "startDate", "endDate")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?)?$")
DUP_EXEMPT = {"Review", "ListItem", "Question", "Answer", "ImageObject", "Offer", "Rating", "PostalAddress"}
SINGLETON = {"Organization", "LocalBusiness", "WebSite", "WebPage", "BreadcrumbList", "FAQPage", "Article"}

# Expected schema per page template (tune per client). Each tuple = acceptable alternatives.
EXPECTED_SCHEMA = {
    "Homepage": [("Organization",), ("WebSite",)],
    "Product":  [("Product",), ("BreadcrumbList",)],
    "Service":  [("Service",), ("BreadcrumbList",)],
    "Location": [("LocalBusiness",), ("BreadcrumbList",)],
    "Contact":  [("Organization",)],
    "Article":  [("Article",), ("BreadcrumbList",)],
    "About":    [("Organization",)],
}

EMPTY_RESULT = {
    "product": "—", "rating": "—", "dups": 0, "content_mismatches": 0, "errors": 0, "warnings": 0,
    "issues": [], "nodes": [], "rich_nodes": [], "children_map": {}, "rich_items": [],
    "raw_blocks": [], "content_checks": [], "id_map_rows": [],
    "page_type": "—", "coverage_gaps": 0, "missing_expected": [],
}

# --- Helper Functions ---
def normalize_url(url_input):
    url_str = url_input.strip()
    if not url_str: return ""
    if not url_str.startswith(('http://', 'https://')):
        url_str = 'https://' + url_str
    parsed = urlparse(url_str)
    base = f"{parsed.scheme}://{parsed.netloc}"
    return base.rstrip('/') + '/'

def collect_sitemap_urls(base_url, ignore_keywords, max_urls=5000):
    """robots.txt Sitemap: lines + default candidates, following nested sitemap indexes."""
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

def render_pages(urls, progress_cb=None, timeout_ms=20000):
    """Render URLs in one headless Chromium. Returns {url: html}, or None if Playwright is missing."""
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

# =====================================================================
# Parsing & @id Resolution Helpers
# =====================================================================
def clean_and_parse_json(raw):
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
    """Locale-safe: '19,99' -> 19.99, '1,299.00' -> 1299.0, '1.299,00' -> 1299.0."""
    v = scalar(v)
    if v is None: return None
    s = str(v).strip()
    if re.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d+)?", s):
        s = s.replace(",", "")
    elif re.fullmatch(r"-?\d{1,3}(\.\d{3})+,\d{1,2}", s):
        s = s.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"-?\d+,\d{1,2}", s):
        s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None

def canon(d):
    return json.dumps(d, sort_keys=True, default=str)

def identity(n):
    d = n["data"]
    return str(scalar(d.get("@id")) or scalar(d.get("url")) or scalar(d.get("name")) or canon(d))

def normalize_id_ref(ref_str, page_url):
    s = ref_str.strip()
    if s.startswith("#"):
        return page_url.split("#")[0].rstrip("/") + s
    return s.rstrip("/")

def is_id_reference_stub(obj):
    if not isinstance(obj, dict):
        return False
    keys = set(obj.keys())
    return "@id" in keys and "@type" not in keys and "type" not in keys and len(keys) <= 2

def format_prop_preview(v, id_index=None, page_url=""):
    if isinstance(v, dict):
        if is_id_reference_stub(v):
            raw_id = str(v["@id"])
            norm_id = normalize_id_ref(raw_id, page_url)
            target = (id_index or {}).get(norm_id) or (id_index or {}).get(raw_id)
            if target:
                t_str = ", ".join(target["types"])
                label = scalar(target["data"].get("name") or target["data"].get("headline") or target["data"].get("url"))
                return f"🔗 Resolved @id → [{t_str}] {label or raw_id}"
            return f"⚠️ Unresolved @id → {raw_id}"

        t = v.get("@type") or v.get("type")
        label = scalar(v.get("name") or v.get("headline") or v.get("text") or v.get("@id") or v.get("url"))
        if t:
            t_str = ", ".join(short(x) for x in as_list(t))
            return f"[{t_str}] {label}" if label else f"[{t_str}] (Nested Object)"
        return json.dumps(v, ensure_ascii=False)[:140]
    if isinstance(v, list):
        if not v:
            return "[]"
        if all(not isinstance(i, (dict, list)) for i in v):
            return ", ".join(str(i) for i in v)[:160]
        previews = [format_prop_preview(i, id_index, page_url) for i in v[:2]]
        suffix = f" (+{len(v) - 2} more)" if len(v) > 2 else ""
        return f"{len(v)} items: " + " | ".join(previews) + suffix
    return str(v)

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

def collect_nodes(data, source, out, parent=None, top=True, via_prop=None, block_idx=1):
    if isinstance(data, list):
        for i in data:
            collect_nodes(i, source, out, parent, top, via_prop, block_idx)
    elif isinstance(data, dict):
        if "@graph" in data:
            collect_nodes(data["@graph"], source, out, None, True, None, block_idx)
        types = [short(t) for t in as_list(data.get("@type") or data.get("type")) if isinstance(t, str)]
        idx = parent
        if types:
            out.append({
                "idx": len(out),
                "types": types,
                "data": data,
                "parent": parent,
                "via_prop": via_prop,
                "top": top,
                "source": source,
                "block_idx": block_idx
            })
            idx = len(out) - 1
        for k, v in data.items():
            if k in ("@graph", "@context"): continue
            if isinstance(v, (dict, list)):
                collect_nodes(v, source, out, idx, False, k, block_idx)

def rule_key(types):
    for t in types:
        if t in RULES: return t
        if t in LOCAL_BUSINESS: return "LocalBusiness"
        if t in ARTICLE_TYPES: return "Article"
        if t in ORG_TYPES: return "Organization"
    return None

def rich_result_category(types):
    for t in types:
        if t in RICH_RESULT_FEATURES:
            return RICH_RESULT_FEATURES[t]
        if t in LOCAL_BUSINESS:
            return "📍 Local business"
    return None

def issue(sev, typ, prop, msg, node_idx=None):
    return {"Severity": sev, "Schema Type": typ, "Property": prop, "Message": msg, "node_idx": node_idx}

# --- Page template classification (for expected-schema coverage) ---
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

# =====================================================================
# Visible Page Text Extraction & Content Consistency Auditor
# =====================================================================
def extract_visible_page_context(soup):
    clean_soup = BeautifulSoup(str(soup), 'html.parser')
    for tag in clean_soup(["script", "style", "noscript", "template", "svg"]):
        tag.decompose()

    title_txt = clean_soup.title.get_text(" ", strip=True) if clean_soup.title else ""
    h1_texts = [h.get_text(" ", strip=True) for h in clean_soup.find_all("h1") if h.get_text(strip=True)]
    raw_visible = clean_soup.get_text(separator=" ", strip=True)
    normalized_visible = re.sub(r"\s+", " ", raw_visible).strip()
    digits_only_visible = re.sub(r"[^\d.]", " ", normalized_visible)

    return {
        "title": title_txt,
        "h1": " | ".join(h1_texts),
        "text": normalized_visible,
        "text_lower": normalized_visible.lower(),
        "digits_text": digits_only_visible,
    }

def check_visible_content_alignment(nodes, page_ctx, page_url):
    checks = []
    content_issues = []
    vis_lower = page_ctx["text_lower"]
    vis_raw = page_ctx["text"]
    seen = set()

    for n in nodes:
        T = n["types"][0]
        d = n["data"]
        n_idx = n["idx"]

        if rule_key(n["types"]) in ("Product", "Article", "LocalBusiness", "Organization", "Service", "Event", "Recipe", "HowTo", "VideoObject"):
            name_val = scalar(d.get("headline") if T in ARTICLE_TYPES else d.get("name"))
            if isinstance(name_val, str) and len(name_val.strip()) >= 3:
                clean_name = re.sub(r"\s+", " ", name_val).strip()
                sig = (T, "name/headline", clean_name.lower())
                if sig not in seen:
                    seen.add(sig)
                    matched = clean_name.lower() in vis_lower
                    if not matched:
                        words = [w for w in re.findall(r"\w+", clean_name.lower()) if len(w) > 2]
                        if words and sum(1 for w in words if w in vis_lower) / len(words) >= 0.85:
                            matched = True

                    checks.append({
                        "Entity": T,
                        "Field": "headline" if T in ARTICLE_TYPES else "name",
                        "Schema Value": clean_name[:90],
                        "Page Match": "✅ Visible on page" if matched else "⚠️ Not found in visible text",
                        "Context": f"H1: {page_ctx['h1'][:60]}" if page_ctx["h1"] else f"Title: {page_ctx['title'][:60]}"
                    })
                    if not matched:
                        content_issues.append(issue(
                            "Warning", T, "name",
                            f"Schema name '{clean_name[:50]}' does not appear in visible page text (Google guidelines require visible parity)",
                            n_idx
                        ))

        if rule_key(n["types"]) in ("Offer", "AggregateOffer"):
            for p_field in ("price", "lowPrice", "highPrice"):
                raw_p = scalar(d.get(p_field))
                p_num = to_float(raw_p)
                if p_num is not None:
                    sig = ("Offer", p_field, p_num)
                    if sig in seen:
                        continue
                    seen.add(sig)

                    candidates = {
                        str(raw_p).strip(),
                        f"{p_num:g}",
                        f"{p_num:.2f}",
                        f"{int(p_num):,}" if p_num == int(p_num) else f"{p_num:,.2f}",
                    }
                    matched = any(re.search(rf"(?<!\d){re.escape(c)}(?!\d)", vis_raw) for c in candidates if c)
                    cur = scalar(d.get("priceCurrency")) or ""

                    checks.append({
                        "Entity": T,
                        "Field": p_field,
                        "Schema Value": f"{cur} {raw_p}".strip(),
                        "Page Match": "✅ Price visible on page" if matched else "⚠️ Price not found on page",
                        "Context": "Checked formatted & unformatted price values"
                    })
                    if not matched:
                        content_issues.append(issue(
                            "Warning", T, p_field,
                            f"Marked-up price '{cur} {raw_p}' was not found in visible page text",
                            n_idx
                        ))

        if "AggregateRating" in n["types"]:
            rv = to_float(d.get("ratingValue"))
            if rv is not None:
                sig = ("AggregateRating", "ratingValue", rv)
                if sig not in seen:
                    seen.add(sig)
                    rv_candidates = {str(scalar(d.get("ratingValue"))).strip(), f"{rv:g}", f"{rv:.1f}"}
                    matched_rv = any(re.search(rf"(?<!\d){re.escape(c)}(?!\d)", vis_raw) for c in rv_candidates if c)
                    checks.append({
                        "Entity": "AggregateRating",
                        "Field": "ratingValue",
                        "Schema Value": str(scalar(d.get("ratingValue"))),
                        "Page Match": "✅ Rating score visible" if matched_rv else "⚠️ Rating score hidden/missing",
                        "Context": "Google requires rating scores to be visibly displayed to users"
                    })
                    if not matched_rv:
                        content_issues.append(issue(
                            "Warning", "AggregateRating", "ratingValue",
                            f"ratingValue '{scalar(d.get('ratingValue'))}' is not visibly displayed in page text",
                            n_idx
                        ))

            for cnt_field in ("ratingCount", "reviewCount"):
                cnt_val = to_float(d.get(cnt_field))
                if cnt_val is not None:
                    sig = ("AggregateRating", cnt_field, int(cnt_val))
                    if sig in seen:
                        continue
                    seen.add(sig)
                    cnt_candidates = {str(int(cnt_val)), f"{int(cnt_val):,}"}
                    matched_cnt = any(re.search(rf"(?<!\d){re.escape(c)}(?!\d)", vis_raw) for c in cnt_candidates)
                    checks.append({
                        "Entity": "AggregateRating",
                        "Field": cnt_field,
                        "Schema Value": str(int(cnt_val)),
                        "Page Match": "✅ Review count visible" if matched_cnt else "⚠️ Review count not found",
                        "Context": "Checked exact and comma-formatted counts"
                    })
                    if not matched_cnt:
                        content_issues.append(issue(
                            "Warning", "AggregateRating", cnt_field,
                            f"{cnt_field} '{int(cnt_val)}' does not appear in visible page text",
                            n_idx
                        ))

    return checks, content_issues

# =====================================================================
# Validation: properties + values + @id reference integrity
# =====================================================================
def validate_node(n, nodes, id_index, page_url):
    d, T = n["data"], n["types"][0]
    n_idx = n["idx"]
    key = rule_key(n["types"])
    rule = RULES.get(key, {})
    I, missing_req, missing_rec = [], [], []

    for p in rule.get("req", []):
        if not has_value(d.get(p)):
            if key == "Offer" and p == "price" and has_value(d.get("priceSpecification")):
                continue
            missing_req.append(p)
            I.append(issue("Error", T, p, f"Missing field '{p}' (Required)", n_idx))
    for group in rule.get("one_of", []):
        if not any(has_value(d.get(p)) for p in group):
            missing_req.append(" | ".join(group))
            I.append(issue("Error", T, " / ".join(group), f"Either {', '.join(group)} should be specified", n_idx))
    for p in rule.get("rec", []):
        if not has_value(d.get(p)):
            missing_rec.append(p)
            I.append(issue("Warning", T, p, f"Missing field '{p}' (Recommended)", n_idx))

    for k, v in d.items():
        if k.startswith("@"):
            continue
        for item in as_list(v):
            if is_id_reference_stub(item):
                raw_id = str(item["@id"])
                norm_id = normalize_id_ref(raw_id, page_url)
                if norm_id not in id_index and raw_id not in id_index:
                    I.append(issue("Warning", T, k, f"Unresolved @id reference '{raw_id}' in '{k}' (target entity not found on page)", n_idx))

    for p in ("url", "logo", "sameAs", "image"):
        for v in as_list(d.get(p)):
            if isinstance(v, str) and v.strip() and not v.strip().lower().startswith(("http://", "https://")):
                I.append(issue("Warning", T, p, f"'{p}' should be an absolute URL (found '{v[:60]}')", n_idx))
    for p in DATE_PROPS:
        v = scalar(d.get(p))
        if isinstance(v, str) and v.strip() and not DATE_RE.match(v.strip()):
            I.append(issue("Warning", T, p, f"Invalid datetime format in '{p}' (found '{v[:40]}')", n_idx))

    if key in ("Offer", "AggregateOffer"):
        for p in ("price", "lowPrice", "highPrice"):
            if has_value(d.get(p)):
                if to_float(d.get(p)) is None:
                    I.append(issue("Error", T, p, f"Invalid floating point number in '{p}' (found '{str(scalar(d.get(p)))[:30]}')", n_idx))
                elif "," in str(scalar(d.get(p))):
                    I.append(issue("Warning", T, p, f"'{p}' should not contain thousands separators or decimal commas", n_idx))
        cur = scalar(d.get("priceCurrency"))
        if cur and not re.fullmatch(r"[A-Z]{3}", str(cur).strip()):
            I.append(issue("Error", T, "priceCurrency", f"Invalid currency code '{cur}' (expected ISO 4217 e.g. USD)", n_idx))
        av = scalar(d.get("availability"))
        if av and short(av) not in AVAILABILITY:
            I.append(issue("Warning", T, "availability", f"Invalid enumeration value '{short(av)}' for 'availability'", n_idx))

    if key in ("AggregateRating", "Rating"):
        best, worst = to_float(d.get("bestRating")), to_float(d.get("worstRating"))
        best = 5 if best is None else best
        worst = 1 if worst is None else worst
        if has_value(d.get("ratingValue")):
            rv = to_float(d.get("ratingValue"))
            if rv is None:
                I.append(issue("Error", T, "ratingValue", "ratingValue must be numeric", n_idx))
            elif not (worst <= rv <= best):
                I.append(issue("Error", T, "ratingValue", f"ratingValue {rv:g} is out of range ({worst:g}–{best:g})", n_idx))
        if key == "AggregateRating":
            for p in ("ratingCount", "reviewCount"):
                if has_value(d.get(p)):
                    c = to_float(d.get(p))
                    if c is None or c <= 0 or c != int(c):
                        I.append(issue("Error", T, p, f"'{p}' must be a positive integer", n_idx))
            parent = nodes[n["parent"]] if n["parent"] is not None else None
            if parent and rule_key(parent["types"]) in ("LocalBusiness", "Organization"):
                I.append(issue("Warning", T, "aggregateRating",
                               f"Attached to {parent['types'][0]}: self-serving reviews are ineligible for Google review snippets", n_idx))
            if parent is None and not has_value(d.get("itemReviewed")):
                I.append(issue("Warning", T, "itemReviewed", "Missing field 'itemReviewed' on top-level AggregateRating", n_idx))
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
                           f"{len(g)}× {t} share identity '{ident[:50]}' – {'identical' if same else 'different'} content; sources: {srcs}",
                           g[0]["idx"]))
    for t in SINGLETON:
        gs = [g for (tt, _), g in groups.items() if tt == t]
        if len(gs) > 1:
            I.append(issue("Warning", t, "(multiple)", f"{len(gs)} separate {t} entities detected on page (possible plugin conflict)", gs[0][0]["idx"]))

    ar_by_parent = {}
    for n in nodes:
        if "AggregateRating" in n["types"] and n["parent"] is not None:
            ar_by_parent.setdefault(n["parent"], []).append(n)
    for pidx, g in ar_by_parent.items():
        if len(g) > 1:
            I.append(issue("Error", "AggregateRating", "(duplicate)",
                           f"{len(g)} AggregateRating nodes nested inside {nodes[pidx]['types'][0]}", pidx))
    return I

# --- Main Schema Inspection Engine ---
def analyze_schema(html, url):
    soup = BeautifulSoup(html, 'html.parser')
    page_ctx = extract_visible_page_context(soup)
    nodes, issues, raw_blocks = [], [], []

    for i, script in enumerate(soup.find_all('script', type='application/ld+json'), 1):
        raw = (script.string or script.get_text() or "").strip()
        if not raw:
            issues.append(issue("Error", "JSON-LD", f"block #{i}", "Empty JSON-LD script block"))
            continue
        parsed = clean_and_parse_json(raw)
        if parsed is None:
            issues.append(issue("Error", "JSON-LD", f"block #{i}", "Syntax error: Invalid JSON – block cannot be parsed"))
            raw_blocks.append({"source": f"JSON-LD #{i} (Syntax Error)", "raw_text": raw, "payload": None})
            continue
        pretty_json = json.dumps(parsed, indent=2, ensure_ascii=False)
        raw_blocks.append({"source": f"JSON-LD #{i}", "raw_text": pretty_json, "payload": parsed})
        collect_nodes(parsed, f"JSON-LD #{i}", nodes, block_idx=i)

    try:
        md = extruct.extract(html, base_url=url, syntaxes=['microdata'])
        for idx, item in enumerate(md.get('microdata', []), 1):
            norm = normalize_microdata(item)
            pretty_md = json.dumps(norm, indent=2, ensure_ascii=False)
            raw_blocks.append({"source": f"Microdata #{idx}", "raw_text": pretty_md, "payload": norm})
            collect_nodes(norm, f"Microdata #{idx}", nodes, block_idx=idx)
    except Exception:
        pass

    id_index = {}
    id_map_rows = []
    for n in nodes:
        raw_id = scalar(n["data"].get("@id"))
        if isinstance(raw_id, str) and raw_id.strip():
            norm_id = normalize_id_ref(raw_id, url)
            id_index[norm_id] = n
            id_index[raw_id.strip()] = n
            id_map_rows.append({
                "@id": raw_id.strip(),
                "Entity Type": ", ".join(n["types"]),
                "Label / Name": str(scalar(n["data"].get("name") or n["data"].get("headline") or n["data"].get("url") or "—"))[:70],
                "Source": n["source"]
            })

    node_rows = []
    node_issues_map = {n["idx"]: [] for n in nodes}

    for n in nodes:
        node_issues, mreq, mrec = validate_node(n, nodes, id_index, url)
        issues.extend(node_issues)
        node_issues_map[n["idx"]].extend(node_issues)

        prop_details = []
        for k, v in n["data"].items():
            if has_value(v):
                formatted_val = format_prop_preview(v, id_index, url)
                status_tag = "⚠️ Unresolved @id" if formatted_val.startswith("⚠️ Unresolved @id") else (
                    "🔗 Linked (@id)" if formatted_val.startswith("🔗 Resolved @id") else "✅ Present"
                )
                prop_details.append({"Property": k, "Value": formatted_val, "Status": status_tag})
        for req_p in mreq:
            prop_details.append({"Property": req_p, "Value": "—", "Status": "❌ Missing (Required)"})
        for rec_p in mrec:
            prop_details.append({"Property": rec_p, "Value": "—", "Status": "⚠️ Missing (Recommended)"})

        n["prop_details"] = prop_details
        n["missing_req"] = mreq
        n["missing_rec"] = mrec

        node_rows.append({
            "Schema Type": ", ".join(n["types"]),
            "Source": n["source"],
            "Level": "Top-level" if n["top"] else f"Nested in {nodes[n['parent']]['types'][0]}" if n["parent"] is not None else "Nested",
            "Properties Found": ", ".join(k for k, v in n["data"].items() if not k.startswith("@") and has_value(v)),
            "Missing Required": ", ".join(mreq),
            "Missing Recommended": ", ".join(mrec),
        })

    content_checks, content_issues = check_visible_content_alignment(nodes, page_ctx, url)
    issues.extend(content_issues)
    for ci in content_issues:
        if ci.get("node_idx") is not None and ci["node_idx"] in node_issues_map:
            node_issues_map[ci["node_idx"]].append(ci)

    dup_issues = find_duplicates(nodes)
    issues.extend(dup_issues)
    for di in dup_issues:
        if di.get("node_idx") is not None and di["node_idx"] in node_issues_map:
            node_issues_map[di["node_idx"]].append(di)

    children_map = {n["idx"]: [] for n in nodes}
    for n in nodes:
        if n["parent"] is not None and n["parent"] in children_map:
            children_map[n["parent"]].append(n["idx"])

    def get_subtree_issues(idx):
        res = list(node_issues_map.get(idx, []))
        for c_idx in children_map.get(idx, []):
            res.extend(get_subtree_issues(c_idx))
        return res

    rich_items = []
    for n in nodes:
        sub_issues = get_subtree_issues(n["idx"])
        err_c = sum(1 for x in sub_issues if x["Severity"] == "Error")
        warn_c = sum(1 for x in sub_issues if x["Severity"] == "Warning")
        n["own_issues"] = node_issues_map[n["idx"]]
        n["subtree_errors"] = err_c
        n["subtree_warnings"] = warn_c

        rr_cat = rich_result_category(n["types"])
        if rr_cat:
            item_name = scalar(n["data"].get("name") or n["data"].get("headline") or n["data"].get("url")) or f"Unnamed {n['types'][0]}"
            status_label = "❌ Invalid" if err_c > 0 else ("⚠️ Valid with warnings" if warn_c > 0 else "✅ Valid")
            rich_items.append({
                "node_idx": n["idx"],
                "feature": rr_cat,
                "type": ", ".join(n["types"]),
                "name": str(item_name)[:80],
                "status": status_label,
                "errors": err_c,
                "warnings": warn_c,
                "source": n["source"],
            })

    clean_issues = [{k: v for k, v in i.items() if k != "node_idx"} for i in issues]

    products = [n for n in nodes if PRODUCT_TYPES & set(n["types"])]
    ratings = [n for n in nodes if "AggregateRating" in n["types"]]
    if products and not ratings:
        clean_issues.append({"Severity": "Warning", "Schema Type": "Product", "Property": "aggregateRating",
                             "Message": "Product schema found but no AggregateRating anywhere on the page"})

    # --- Expected-schema coverage + deprecated-feature notes ---
    all_types = {t for n in nodes for t in n["types"]}
    page_type = classify_page(url, nodes)
    found_expanded = expanded_types(all_types)
    missing_expected = [" / ".join(alts) for alts in EXPECTED_SCHEMA.get(page_type, []) if not found_expanded & set(alts)]
    for m in missing_expected:
        clean_issues.append({"Severity": "Warning", "Schema Type": "(coverage)", "Property": m,
                             "Message": f"Expected {m} schema on a {page_type} page but none was found"})
    for t in sorted(all_types & set(NO_RICH_RESULT)):
        clean_issues.append({"Severity": "Info", "Schema Type": t, "Property": "(rich result)", "Message": NO_RICH_RESULT[t]})

    rating_txt = "—"
    if ratings:
        d = ratings[0]["data"]
        cnt = scalar(d.get("ratingCount")) or scalar(d.get("reviewCount")) or "?"
        rating_txt = f"✅ {scalar(d.get('ratingValue'))}/{scalar(d.get('bestRating')) or 5} ({cnt})"
        if len(ratings) > 1: rating_txt += f" +{len(ratings) - 1} more"

    types = sorted(all_types)
    content_mismatches = sum(1 for c in content_checks if c["Page Match"].startswith("⚠️"))

    return {
        "types": types,
        "product": f"✅ Yes ({len(products)})" if products else "—",
        "rating": rating_txt,
        "dups": len(dup_issues),
        "content_mismatches": content_mismatches,
        "errors": sum(1 for i in clean_issues if i["Severity"] == "Error"),
        "warnings": sum(1 for i in clean_issues if i["Severity"] == "Warning"),
        "issues": clean_issues,
        "nodes": node_rows,
        "rich_nodes": nodes,
        "children_map": children_map,
        "rich_items": rich_items,
        "raw_blocks": raw_blocks,
        "content_checks": content_checks,
        "id_map_rows": id_map_rows,
        "page_type": page_type,
        "coverage_gaps": len(missing_expected),
        "missing_expected": missing_expected,
    }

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
                time.sleep(1.5 * (attempt + 1))
                continue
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

# =====================================================================
# Health score, fix priorities, template coverage
# =====================================================================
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
    st.markdown("---")

# =====================================================================
# Recursive Entity Tree Renderer (Mirrors Google Rich Results Test)
# =====================================================================
def render_entity_tree(node_idx, all_nodes, children_map, depth=0):
    n = all_nodes[node_idx]
    t_label = ", ".join(n["types"])
    item_title = scalar(n["data"].get("name") or n["data"].get("headline") or n["data"].get("@id") or n["data"].get("url"))
    via = f"`{n['via_prop']}` → " if n.get("via_prop") else ""

    err_c = n.get("subtree_errors", 0)
    warn_c = n.get("subtree_warnings", 0)
    status_icon = "❌" if err_c > 0 else ("⚠️" if warn_c > 0 else "✅")
    count_tag = ""
    if err_c or warn_c:
        parts = []
        if err_c: parts.append(f"{err_c} error{'s' if err_c > 1 else ''}")
        if warn_c: parts.append(f"{warn_c} warning{'s' if warn_c > 1 else ''}")
        count_tag = f" ({', '.join(parts)})"

    header = f"{status_icon} {via}**{t_label}**"
    if item_title:
        header += f" — _{str(item_title)[:65]}_"
    header += f"  `[{n['source']}]`{count_tag}"

    with st.expander(header, expanded=(depth == 0)):
        for iss in n.get("own_issues", []):
            if iss["Severity"] == "Error":
                st.error(f"**Error (`{iss['Property']}`):** {iss['Message']}")
            else:
                st.warning(f"**Warning (`{iss['Property']}`):** {iss['Message']}")

        prop_df = pd.DataFrame(n.get("prop_details", []))
        if not prop_df.empty:
            st.dataframe(prop_df, use_container_width=True, hide_index=True)

        child_indices = children_map.get(node_idx, [])
        if child_indices:
            st.markdown("**Nested Entities:**")
            for c_idx in child_indices:
                render_entity_tree(c_idx, all_nodes, children_map, depth + 1)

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
    n3.metric("Pages with Content Mismatches", int((df["Content Mismatches"] > 0).sum()))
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
                "Health Score": st.column_config.ProgressColumn("Health Score", min_value=0, max_value=100, format="%d"),
            }
        )

        st.markdown("---")
        st.subheader("🔎 Rich Results & Structured Data Inspector (Per URL)")

        filter_col1, filter_col2 = st.columns([2, 1])
        url_search = filter_col1.text_input("Filter URLs", placeholder="Search path or slug (e.g., /services/ or /product/)...")
        status_filter = filter_col2.selectbox("Filter by Status", [
            "All Pages", "✅ Valid Schema", "❌ Missing", "⚠️ Content Mismatch", "⚠️ Protected / Error"
        ])

        matched_pages = 0
        for _, row in df.iterrows():
            page_url = row["Target URL Endpoint"]
            page_status = row["Verification Status"]

            if url_search and url_search.lower() not in page_url.lower():
                continue
            if status_filter != "All Pages":
                if status_filter == "⚠️ Protected / Error" and not page_status.startswith("⚠️"):
                    continue
                elif status_filter == "⚠️ Content Mismatch" and row["Content Mismatches"] == 0:
                    continue
                elif status_filter not in ("⚠️ Protected / Error", "⚠️ Content Mismatch") and page_status != status_filter:
                    continue

            matched_pages += 1
            page_data = details_map.get(page_url, {})
            err_cnt = row["Errors"]
            warn_cnt = row["Warnings"]
            mismatch_cnt = row["Content Mismatches"]
            rich_items = page_data.get("rich_items", [])
            valid_rr_count = sum(1 for item in rich_items if item["errors"] == 0)

            badge_summary = (
                f"{page_status}  |  {row['Page Type']}  |  Rich Items: {valid_rr_count}/{len(rich_items)} valid  |  "
                f"Errors: {err_cnt}, Warnings: {warn_cnt}, Content Mismatches: {mismatch_cnt}"
            )

            with st.expander(f"**{page_url}** — {badge_summary}", expanded=False):
                google_rrt_link = f"https://search.google.com/test/rich-results?url={quote(page_url, safe='')}"
                top_l, top_r = st.columns([3, 1])
                top_l.markdown(f"**Tested URL:** [{page_url}]({page_url})")
                top_r.markdown(f"[🔗 Open in Google Rich Results Test]({google_rrt_link})")

                if page_status == "❌ Missing":
                    st.error("No structured data items detected on this page.")
                elif page_status.startswith("⚠️"):
                    st.warning(f"Page could not be audited: {row['Detected Types / Metadata']}")
                else:
                    if err_cnt == 0 and warn_cnt == 0:
                        st.success(f"✅ All {len(page_data.get('rich_nodes', []))} detected structured data items are valid and match visible page content.")
                    elif err_cnt == 0:
                        st.warning(f"⚠️ Valid with {warn_cnt} warning(s) across {len(page_data.get('rich_nodes', []))} detected item(s).")
                    else:
                        st.error(f"❌ {err_cnt} critical error(s) and {warn_cnt} warning(s) detected — invalid items are not eligible for Google Rich Results.")

                if rich_items:
                    st.markdown("##### 🏆 Eligible Google Rich Result Features")
                    rr_df = pd.DataFrame(rich_items)[["feature", "type", "name", "status", "errors", "warnings", "source"]]
                    rr_df.columns = ["Rich Result Feature", "Schema Type", "Entity Name", "Eligibility Status", "Errors", "Warnings", "Source"]
                    st.dataframe(rr_df, use_container_width=True, hide_index=True)

                all_nodes = page_data.get("rich_nodes", [])
                children_map = page_data.get("children_map", {})
                raw_blocks = page_data.get("raw_blocks", [])
                page_issues = page_data.get("issues", [])
                content_checks = page_data.get("content_checks", [])
                id_map_rows = page_data.get("id_map_rows", [])

                if all_nodes or raw_blocks or page_issues:
                    sub_t1, sub_t2, sub_t3, sub_t4, sub_t5 = st.tabs([
                        f"🌳 Detected Items & Properties ({len(all_nodes)})",
                        f"👁️ Visible Content Parity ({len(content_checks)})",
                        f"🔗 @id Graph Nodes ({len(id_map_rows)})",
                        f"📄 Source Code ({len(raw_blocks)})",
                        f"🚨 All Page Issues ({len(page_issues)})"
                    ])

                    with sub_t1:
                        top_level_indices = [n["idx"] for n in all_nodes if n["top"]]
                        if not top_level_indices:
                            top_level_indices = [n["idx"] for n in all_nodes if n["parent"] is None]
                        for root_idx in top_level_indices:
                            render_entity_tree(root_idx, all_nodes, children_map, depth=0)

                    with sub_t2:
                        if content_checks:
                            st.caption("Cross-checks schema names, prices, and ratings against visible HTML body text (excluding script/style tags).")
                            st.dataframe(pd.DataFrame(content_checks), use_container_width=True, hide_index=True)
                        else:
                            st.info("No name, price, or rating fields present on this page to verify against visible text.")

                    with sub_t3:
                        if id_map_rows:
                            st.caption("All entities indexed by @id on this page and available for cross-block linking:")
                            st.dataframe(pd.DataFrame(id_map_rows), use_container_width=True, hide_index=True)
                        else:
                            st.info("No @id identifiers defined in this page's structured data.")

                    with sub_t4:
                        for block in raw_blocks:
                            st.markdown(f"**{block['source']}**")
                            st.code(block["raw_text"], language="json", line_numbers=True)

                    with sub_t5:
                        if page_issues:
                            st.dataframe(pd.DataFrame(page_issues), use_container_width=True, hide_index=True)
                        else:
                            st.success("Zero errors or warnings on this page.")

        if matched_pages == 0:
            st.info("No URLs match the active filter criteria.")

    with tab2:
        st.subheader("Validation Issues")
        if issues_df.empty:
            st.success("No validation issues detected.")
        else:
            f1, f2 = st.columns(2)
            sev = f1.multiselect("Severity", ["Error", "Warning", "Info"], default=["Error", "Warning"])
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

# =====================================================================
# MAIN APP EXECUTION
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
            for url in urls_to_check:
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

# --- Bottom Collapsible Exclusions View (Closed by Default) ---
st.markdown("<br><br>", unsafe_allow_html=True)
with st.expander("⚙️ View Active URL Exclusion Rules (Closed by Default)"):
    st.markdown("To speed up auditing, the crawler automatically ignores non-contextual pages or complex non-HTML document objects. Choose a preset or add keywords under **Scan Settings**.")
    col_ex1, col_ex2 = st.columns(2)
    with col_ex1:
        st.write("**Default Ignored Keywords:**")
        st.code(", ".join(IGNORE_KEYWORDS))
    with col_ex2:
        st.write("**Ignored Extensions & Document Assets:**")
        st.code(", ".join(IGNORE_EXTENSIONS))
