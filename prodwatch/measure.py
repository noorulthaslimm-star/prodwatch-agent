"""
ProdWatch — self-contained page measurement tool.

No browser, no external API, no API key. Uses HTTP only, so it runs anywhere
(including a UiPath cloud robot). It fetches the target URL, measures TTFB / load
time / size / status, extracts the resources the page references (scripts, styles,
images, and any API-looking endpoints), and probes them for status / time / size.

This is the agent's measurement "tool". It is intentionally minimal-but-working;
the deterministic scoring lives in scoring.py and the AI reasoning in main.py.
"""
from __future__ import annotations

import concurrent.futures
import re
import time
from urllib.parse import urljoin

import requests

_UA = "Mozilla/5.0 (compatible; ProdWatchAgent/1.0; +https://github.com/noorulthaslimm-star/prodwatch-agent)"
# Real loaded resources only — <script src>, <img/iframe/source src>, and resource <link> tags.
# Deliberately NOT <a href> (those are navigation links, not loaded assets).
_SRCTAG_RE = re.compile(r"<(?:script|img|iframe|source)\b[^>]*>", re.I)
_LINKTAG_RE = re.compile(r"<link\b[^>]*>", re.I)
_SRC_ATTR_RE = re.compile(r"""\bsrc\s*=\s*["']([^"']+)["']""", re.I)
_HREF_ATTR_RE = re.compile(r"""\bhref\s*=\s*["']([^"']+)["']""", re.I)
_API_HINT_RE = re.compile(r"""["'](https?://[^"'\s]+?/(?:api|v\d+|graphql|rest|gql)[^"'\s]*)["']""", re.I)
_IMG_EXT = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".avif")
# Headers that feed the deterministic quality/security hygiene checks (see quality.py).
_KEEP_HEADERS = (
    "content-security-policy", "strict-transport-security", "x-frame-options",
    "x-content-type-options", "referrer-policy", "content-encoding", "cache-control",
)
_HTML_EXCERPT_LIMIT = 16000  # enough for <head> + page structure; bounds LLM payload


def _extract_resource_urls(doc: str) -> list[str]:
    out = []
    for tag in _SRCTAG_RE.findall(doc):
        m = _SRC_ATTR_RE.search(tag)
        if m:
            out.append(m.group(1))
    for tag in _LINKTAG_RE.findall(doc):
        low = tag.lower()
        if "stylesheet" in low or "preload" in low or "icon" in low:
            m = _HREF_ATTR_RE.search(tag)
            if m:
                out.append(m.group(1))
    out += _API_HINT_RE.findall(doc)
    return out


def _classify_type(url: str) -> str:
    u = url.lower().split("?")[0]
    if u.endswith(".js"):
        return "script"
    if u.endswith(".css"):
        return "style"
    if u.endswith(_IMG_EXT):
        return "image"
    if any(k in u for k in ("/api/", "/v1/", "/v2/", "/v3/", "graphql", "/rest/", "/gql")):
        return "xhr"
    return "other"


def _probe(session: requests.Session, url: str, timeout: float) -> dict:
    t = time.time()
    try:
        r = session.get(url, timeout=timeout, allow_redirects=True)
        ms = round((time.time() - t) * 1000)
        size = len(r.content) if r.content is not None else int(r.headers.get("Content-Length") or 0)
        return {"url": url, "status": r.status_code, "ms": ms, "bytes": size}
    except Exception as e:  # network error, timeout, DNS, etc. -> treat as Dead-ish
        ms = round((time.time() - t) * 1000)
        return {"url": url, "status": 0, "ms": ms, "bytes": 0, "error": str(e)[:120]}


def measure_page(url: str, max_resources: int = 15, timeout: float = 12.0) -> dict:
    """Measure a page and the resources it references. Returns a metrics dict."""
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url

    session = requests.Session()
    session.headers["User-Agent"] = _UA

    t0 = time.time()
    try:
        r = session.get(url, timeout=timeout, allow_redirects=True)
        doc = r.text or ""
        doc_bytes = len(r.content or b"")
        ttfb_ms = round(r.elapsed.total_seconds() * 1000)
        doc_load_ms = round((time.time() - t0) * 1000)
        final_url = r.url
        status = r.status_code
        headers = {k.lower(): v for k, v in r.headers.items() if k.lower() in _KEEP_HEADERS}
    except Exception as e:
        return {"url": url, "ok": False, "error": str(e)[:200],
                "resources": [], "request_count": 0, "total_bytes": 0, "js_bytes": 0,
                "ttfb_ms": 0, "doc_load_ms": round((time.time() - t0) * 1000), "doc_bytes": 0,
                "headers": {}, "html_excerpt": ""}

    # Extract candidate resource URLs from the HTML.
    found = _extract_resource_urls(doc)
    seen, candidates = set(), []
    for href in found:
        if href.startswith(("data:", "#", "javascript:", "mailto:", "tel:")):
            continue
        absu = urljoin(final_url, href)
        if not absu.lower().startswith("http") or absu in seen:
            continue
        seen.add(absu)
        candidates.append(absu)

    # Prioritise scripts + API-looking endpoints, then cap.
    candidates.sort(key=lambda u: 0 if _classify_type(u) in ("script", "xhr") else 1)
    candidates = candidates[:max_resources]

    probed = []
    if candidates:
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
            for p in ex.map(lambda u: _probe(session, u, timeout), candidates):
                p["type"] = _classify_type(p["url"])
                probed.append(p)

    total_bytes = doc_bytes + sum(p["bytes"] for p in probed)
    js_bytes = sum(p["bytes"] for p in probed if p["type"] == "script")

    return {
        "url": url,
        "final_url": final_url,
        "ok": True,
        "error": None,
        "status": status,
        "ttfb_ms": ttfb_ms,
        "doc_load_ms": doc_load_ms,
        "doc_bytes": doc_bytes,
        "resources": probed,
        "total_bytes": total_bytes,
        "js_bytes": js_bytes,
        "request_count": 1 + len(probed),
        "headers": headers,
        "html_excerpt": doc[:_HTML_EXCERPT_LIMIT],
    }
