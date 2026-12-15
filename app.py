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
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?)?\$")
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
    cleaned = re.sub(r'^\s*//.*\$', '', raw, flags=re.MULTILINE)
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
    return str(scalar
