import json
import re
import time
from collections import deque
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from urllib.parse import urljoin, urlparse, urldefrag
import xml.etree.ElementTree as ET
from bs4 import BeautifulSoup
import extruct
import requests

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; SchemaAuditorBot/1.1; +https://example.com/bot)"
    )
}

REQUIRED_FIELDS: Dict[str, List[str]] = {
    "Article": ["headline", "author", "datePublished"],
    "NewsArticle": ["headline", "author", "datePublished"],
    "BlogPosting": ["headline", "author", "datePublished"],
    "Product": ["name", "offers"],
    "BreadcrumbList": ["itemListElement"],
    "Event": ["name", "startDate", "location"],
    "LocalBusiness": ["name", "address"],
    "Organization": ["name", "url"],
}

DEPRECATED_RICH_RESULT_TYPES = {"FAQPage", "HowTo"}

_XML_DECL_RE = re.compile(r"^\s*<\?xml[^>]*\?>\s*", re.IGNORECASE)
_JSONLD_SCRIPT_RE = re.compile(r"application/ld\+json", re.IGNORECASE)
_SKIP_EXTENSIONS = (
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
    ".svg",
    ".ico",
    ".pdf",
    ".zip",
    ".rar",
    ".css",
    ".js",
    ".json",
    ".xml",
    ".mp4",
    ".mp3",
    ".woff",
    ".woff2",
)


def _clean_html_for_lxml(html: str) -> str:
    """Sanitize HTML strings before passing to lxml/extruct."""
    cleaned = html.replace("\x00", "")
    return _XML_DECL_RE.sub("", cleaned, count=1)


def fetch_html(url: str, timeout: int = 12) -> Tuple[str, str, str]:
    resp = requests.get(url, headers=HEADERS, timeout=timeout)
    resp.raise_for_status()
    content_type = resp.headers.get("Content-Type", "").lower()
    return resp.text, resp.url, content_type


def _normalize_url(base_url: str, href: str) -> Optional[str]:
    if not href:
        return None
    href = href.strip()
    if href.startswith(("mailto:", "tel:", "javascript:", "#")):
        return None
    joined = urljoin(base_url, href)
    clean_url, _ = urldefrag(joined)
    parsed = urlparse(clean_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    if parsed.path.lower().endswith(_SKIP_EXTENSIONS):
        return None
    # Normalize trailing slash on root path
    path = parsed.path or "/"
    normalized = parsed._replace(path=path).geturl()
    return normalized


def _extract_internal_links(html: str, page_url: str, root_netloc: str) -> List[str]:
    soup = BeautifulSoup(html, "html.parser")
    links: List[str] = []
    for a_tag in soup.find_all("a", href=True):
        norm = _normalize_url(page_url, a_tag["href"])
        if norm and urlparse(norm).netloc.lower() == root_netloc.lower():
            links.append(norm)
    return links


def _fetch_sitemap_urls(sitemap_url: str, max_urls: int = 200) -> List[str]:
    urls: List[str] = []
    try:
        resp = requests.get(sitemap_url, headers=HEADERS, timeout=12)
        resp.raise_for_status()
        root = ET.fromstring(resp.content)
        for elem in root.iter():
            if elem.tag.endswith("loc") and elem.text:
                loc = elem.text.strip()
                if loc.startswith(("http://", "https://")) and not loc.lower().endswith(".xml"):
                    urls.append(loc)
                    if len(urls) >= max_urls:
                        break
    except Exception:
        pass
    return urls


def _normalize_types(type_val: Any) -> List[str]:
    if isinstance(type_val, str) and type_val.strip():
        return [type_val.strip()]
    if isinstance(type_val, list):
        return [t.strip() for t in type_val if isinstance(t, str) and t.strip()]
    return []


def _extract_nodes(data: Any) -> List[Dict[str, Any]]:
    nodes: List[Dict[str, Any]] = []
    if isinstance(data, dict):
        if "@graph" in data and isinstance(data["@graph"], list):
            for item in data["@graph"]:
                nodes.extend(_extract_nodes(item))
        if "@type" in data:
            nodes.append(data)
        for key, val in data.items():
            if key != "@graph" and isinstance(val, (dict, list)):
                nodes.extend(_extract_nodes(val))
    elif isinstance(data, list):
        for item in data:
            nodes.extend(_extract_nodes(item))
    return nodes


def audit_html(html: str, base_url: str = "") -> Dict[str, Any]:
    if not isinstance(html, str) or not html.strip():
        return {
            "url": base_url,
            "page_title": "",
            "jsonld_script_count": 0,
            "microdata_count": 0,
            "type_counts": {},
            "issues": [
                {
                    "url": base_url,
                    "severity": "Warning",
                    "type": "Empty HTML",
                    "message": "No HTML content was provided or fetched to audit.",
                }
            ],
            "parsed_jsonld": [],
        }

    safe_html = _clean_html_for_lxml(html)
    if not safe_html.strip():
        return {
            "url": base_url,
            "page_title": "",
            "jsonld_script_count": 0,
            "microdata_count": 0,
            "type_counts": {},
            "issues": [
                {
                    "url": base_url,
                    "severity": "Warning",
                    "type": "Empty HTML After Cleaning",
                    "message": "HTML became empty after removing XML declarations or control characters.",
                }
            ],
            "parsed_jsonld": [],
        }

    soup = BeautifulSoup(safe_html, "html.parser")
    page_title = soup.title.string.strip() if soup.title and soup.title.string else ""

    issues: List[Dict[str, str]] = []
    raw_scripts = soup.find_all("script", attrs={"type": _JSONLD_SCRIPT_RE})

    parsed_blocks: List[Any] = []
    for idx, tag in enumerate(raw_scripts, start=1):
        raw_text = (tag.string or tag.get_text() or "").strip()
        if not raw_text:
            issues.append(
                {
                    "url": base_url,
                    "severity": "Warning",
                    "type": "Empty JSON-LD Block",
                    "message": f"JSON-LD script #{idx} is empty.",
                }
            )
            continue
        try:
            parsed_blocks.append(json.loads(raw_text))
        except json.JSONDecodeError as exc:
            issues.append(
                {
                    "url": base_url,
                    "severity": "Error",
                    "type": "Invalid JSON Syntax",
                    "message": f"JSON-LD script #{idx} failed to parse: {exc}",
                }
            )

    extracted: Dict[str, Any] = {}
    try:
        extracted = extruct.extract(
            safe_html,
            base_url=base_url,
            syntaxes=["json-ld", "microdata"],
            uniform=True,
        )
    except Exception as exc:
        issues.append(
            {
                "url": base_url,
                "severity": "Warning",
                "type": "Parser Fallback",
                "message": (
                    f"extruct could not parse full HTML tree ({exc}); "
                    "continuing with BeautifulSoup JSON-LD checks."
                ),
            }
        )

    all_nodes: List[Dict[str, Any]] = []
    for block in parsed_blocks:
        all_nodes.extend(_extract_nodes(block))

    microdata_items = extracted.get("microdata", []) if isinstance(extracted, dict) else []

    if not all_nodes and not microdata_items:
        issues.append(
            {
                "url": base_url,
                "severity": "Warning",
                "type": "No Schema Found",
                "message": "No JSON-LD or Microdata blocks were detected on this page.",
            }
        )

    type_counts: Dict[str, int] = {}
    for node in all_nodes:
        for schema_type in _normalize_types(node.get("@type")):
            type_counts[schema_type] = type_counts.get(schema_type, 0) + 1

            if "@context" in node and "schema.org" not in str(node["@context"]).lower():
                issues.append(
                    {
                        "url": base_url,
                        "severity": "Warning",
                        "type": "Non-Standard @context",
                        "message": f"{schema_type} uses an unusual @context: {node['@context']}",
                    }
                )

            if schema_type in DEPRECATED_RICH_RESULT_TYPES:
                issues.append(
                    {
                        "url": base_url,
                        "severity": "Info",
                        "type": "Retired Rich Result Type",
                        "message": (
                            f"'{schema_type}' is no longer eligible for standard Google rich results "
                            "(e.g., FAQ rich results were retired in May 2026)."
                        ),
                    }
                )

            for req_field in REQUIRED_FIELDS.get(schema_type, []):
                val = node.get(req_field)
                if val is None or (isinstance(val, str) and not val.strip()):
                    issues.append(
                        {
                            "url": base_url,
                            "severity": "Error",
                            "type": "Missing Property",
                            "message": f"{schema_type} is missing property '{req_field}'.",
                        }
                    )

            if schema_type in {"Article", "NewsArticle", "BlogPosting"} and page_title:
                headline = str(node.get("headline", "")).strip()
                if (
                    headline
                    and headline.lower() not in page_title.lower()
                    and page_title.lower() not in headline.lower()
                ):
                    issues.append(
                        {
                            "url": base_url,
                            "severity": "Info",
                            "type": "Headline Mismatch",
                            "message": (
                                f"Article headline ('{headline}') differs noticeably from "
                                f"<title> ('{page_title}')."
                            ),
                        }
                    )

    for schema_type, count in type_counts.items():
        if count > 1 and schema_type in {
            "Organization",
            "WebSite",
            "Product",
            "LocalBusiness",
        }:
            issues.append(
                {
                    "url": base_url,
                    "severity": "Warning",
                    "type": "Duplicate Schema Type",
                    "message": (
                        f"Found {count} '{schema_type}' blocks on one page; "
                        "verify they don't conflict."
                    ),
                }
            )

    return {
        "url": base_url,
        "page_title": page_title,
        "jsonld_script_count": len(raw_scripts),
        "microdata_count": len(microdata_items),
        "type_counts": type_counts,
        "issues": issues,
        "parsed_jsonld": parsed_blocks,
    }


def crawl_website(
    start_url: str,
    max_pages: int = 25,
    delay_seconds: float = 0.2,
    use_sitemap: bool = True,
    progress_callback: Optional[Callable[[int, int, str], None]] = None,
) -> Dict[str, Any]:
    """Crawl internal pages starting from start_url and audit schema on each page."""
    normalized_start = _normalize_url(start_url, start_url) or start_url
    root_netloc = urlparse(normalized_start).netloc

    queue: deque[str] = deque([normalized_start])
    queued_or_seen: Set[str] = {normalized_start}
    visited_urls: Set[str] = set()

    if use_sitemap:
        sitemap_candidate = urljoin(f"https://{root_netloc}/", "sitemap.xml")
        for sm_url in _fetch_sitemap_urls(sitemap_candidate, max_urls=max_pages * 2):
            norm_sm = _normalize_url(normalized_start, sm_url)
            if (
                norm_sm
                and urlparse(norm_sm).netloc.lower() == root_netloc.lower()
                and norm_sm not in queued_or_seen
            ):
                queued_or_seen.add(norm_sm)
                queue.append(norm_sm)

    pages: List[Dict[str, Any]] = []
    all_issues: List[Dict[str, str]] = []
    site_type_counts: Dict[str, int] = {}

    while queue and len(pages) < max_pages:
        current_url = queue.popleft()
        if current_url in visited_urls:
            continue
        visited_urls.add(current_url)

        if progress_callback:
            progress_callback(len(pages) + 1, max_pages, current_url)

        try:
            html, final_url, content_type = fetch_html(current_url)
            norm_final = _normalize_url(final_url, final_url) or final_url

            if "text/html" not in content_type and "<html" not in html.lower():
                continue

            page_report = audit_html(html, base_url=norm_final)
            pages.append(page_report)
            all_issues.extend(page_report["issues"])

            for s_type, cnt in page_report["type_counts"].items():
                site_type_counts[s_type] = site_type_counts.get(s_type, 0) + cnt

            for next_link in _extract_internal_links(html, norm_final, root_netloc):
                if next_link not in queued_or_seen and len(queued_or_seen) < max_pages * 5:
                    queued_or_seen.add(next_link)
                    queue.append(next_link)

        except Exception as exc:
            all_issues.append(
                {
                    "url": current_url,
                    "severity": "Error",
                    "type": "Crawl Fetch Error",
                    "message": f"Failed to fetch page: {exc}",
                }
            )

        if delay_seconds > 0 and queue and len(pages) < max_pages:
            time.sleep(delay_seconds)

    return {
        "start_url": normalized_start,
        "pages_audited": len(pages),
        "pages": pages,
        "issues": all_issues,
        "site_type_counts": site_type_counts,
    }
