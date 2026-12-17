import json
import re
from typing import Any, Dict, List, Tuple
from bs4 import BeautifulSoup
import extruct
import requests

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; SchemaAuditorBot/1.0; +https://example.com/bot)"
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


def fetch_html(url: str, timeout: int = 15) -> Tuple[str, str]:
    resp = requests.get(url, headers=HEADERS, timeout=timeout)
    resp.raise_for_status()
    return resp.text, resp.url


def _normalize_types(type_val: Any) -> List[str]:
    if isinstance(type_val, str):
        return [type_val]
    if isinstance(type_val, list):
        return [t for t in type_val if isinstance(t, str)]
    return []


def _extract_nodes(data: Any) -> List[Dict[str, Any]]:
    nodes: List[Dict[str, Any]] = []
    if isinstance(data, dict):
        if "@graph" in data and isinstance(data["@graph"], list):
            for item in data["@graph"]:
                nodes.extend(_extract_nodes(item))
        if "@type" in data:
            nodes.append(data)
        for v in data.values():
            if isinstance(v, (dict, list)):
                nodes.extend(_extract_nodes(v))
    elif isinstance(data, list):
        for item in data:
            nodes.extend(_extract_nodes(item))
    return nodes


def audit_html(html: str, base_url: str = "") -> Dict[str, Any]:
    soup = BeautifulSoup(html, "html.parser")
    page_title = soup.title.string.strip() if soup.title and soup.title.string else ""

    issues: List[Dict[str, str]] = []
    raw_scripts = soup.find_all("script", attrs={"type": re.compile(r"application/ld\+json", re.I)})

    parsed_blocks: List[Any] = []
    for idx, tag in enumerate(raw_scripts, start=1):
        raw_text = (tag.string or tag.get_text() or "").strip()
        if not raw_text:
            issues.append({
                "severity": "Warning",
                "type": "Empty JSON-LD Block",
                "message": f"JSON-LD script #{idx} is empty.",
            })
            continue
        try:
            parsed_blocks.append(json.loads(raw_text))
        except json.JSONDecodeError as exc:
            issues.append({
                "severity": "Error",
                "type": "Invalid JSON Syntax",
                "message": f"JSON-LD script #{idx} failed to parse: {exc}",
            })

    extracted = extruct.extract(
        html,
        base_url=base_url,
        syntaxes=["json-ld", "microdata"],
        uniform=True,
    )

    all_nodes: List[Dict[str, Any]] = []
    for block in parsed_blocks:
        all_nodes.extend(_extract_nodes(block))

    if not all_nodes and not extracted.get("microdata"):
        issues.append({
            "severity": "Warning",
            "type": "No Schema Found",
            "message": "No JSON-LD or Microdata blocks were detected on this page.",
        })

    type_counts: Dict[str, int] = {}
    for node in all_nodes:
        for t in _normalize_types(node.get("@type")):
            type_counts[t] = type_counts.get(t, 0) + 1

            # Check @context on top-level/entity nodes when present
            if "@context" in node and "schema.org" not in str(node["@context"]).lower():
                issues.append({
                    "severity": "Warning",
                    "type": "Non-Standard @context",
                    "message": f"{t} uses an unusual @context: {node['@context']}",
                })

            # Check deprecated rich result types
            if t in DEPRECATED_RICH_RESULT_TYPES:
                issues.append({
                    "severity": "Info",
                    "type": "Retired Rich Result Type",
                    "message": (
                        f"'{t}' is no longer eligible for standard Google rich results "
                        "(e.g., FAQ rich results were retired in May 2026)."
                    ),
                })

            # Check required SEO properties
            for req_field in REQUIRED_FIELDS.get(t, []):
                val = node.get(req_field)
                if val is None or (isinstance(val, str) and not val.strip()):
                    issues.append({
                        "severity": "Error",
                        "type": "Missing Property",
                        "message": f"{t} is missing recommended/required property '{req_field}'.",
                    })

            # Headline vs Page <title> sanity check
            if t in {"Article", "NewsArticle", "BlogPosting"} and page_title:
                headline = str(node.get("headline", "")).strip()
                if headline and headline.lower() not in page_title.lower() and page_title.lower() not in headline.lower():
                    issues.append({
                        "severity": "Info",
                        "type": "Headline Mismatch",
                        "message": f"Article headline ('{headline}') differs noticeably from <title> ('{page_title}').",
                    })

    # Flag duplicate high-level types
    for schema_type, count in type_counts.items():
        if count > 1 and schema_type in {"Organization", "WebSite", "Product", "LocalBusiness"}:
            issues.append({
                "severity": "Warning",
                "type": "Duplicate Schema Type",
                "message": f"Found {count} '{schema_type}' blocks on one page; verify they don't conflict.",
            })

    return {
        "url": base_url,
        "page_title": page_title,
        "jsonld_script_count": len(raw_scripts),
        "microdata_count": len(extracted.get("microdata", [])),
        "type_counts": type_counts,
        "issues": issues,
        "parsed_jsonld": parsed_blocks,
    }
