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
    resp = requests.get(url, headers=HEADERS,
