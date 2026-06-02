"""
ProdWatch — deterministic site-quality hygiene.

HTTP timing tells you if a page is *fast*; it cannot tell you if a page is *good*.
A page can be tiny and quick yet ship no viewport, no security headers, no SEO basics,
and deprecated markup — exactly the "fast but bad" sites that were sailing through with
"Safe to deploy".

This module inspects the fetched HTML excerpt + response headers (captured in measure.py)
and produces a 0-100 **hygiene score** plus a list of concrete findings. It is pure stdlib
and fully deterministic, so it is unit-testable and reproducible. The LLM quality auditor
(see prompts.py / main.py) layers qualitative judgement on top of this floor.
"""
from __future__ import annotations

import re

# Each rule: key -> (penalty, issue-type, severity, priority, labels, title, description, fix)
# Findings are emitted in worst-first order by penalty. `affected.resource` is "page".


def extract_signals(metrics: dict) -> dict:
    """Pull boolean/structural hygiene signals from the HTML excerpt + headers."""
    html = (metrics.get("html_excerpt") or "")
    low = html.lower()
    headers = {k.lower(): (v or "") for k, v in (metrics.get("headers") or {}).items()}
    final_url = (metrics.get("final_url") or metrics.get("url") or "")

    html_tag = re.search(r"<html\b[^>]*>", low)
    enc = headers.get("content-encoding", "").lower()
    return {
        "https": final_url.lower().startswith("https://"),
        "has_doctype": "<!doctype html" in low,
        "has_title": bool(re.search(r"<title\b[^>]*>\s*\S", low)),
        "has_viewport": 'name="viewport"' in low or "name='viewport'" in low,
        "has_meta_description": 'name="description"' in low or "name='description'" in low,
        "has_lang": bool(html_tag and "lang=" in html_tag.group(0)),
        "has_h1": "<h1" in low,
        "has_charset": "charset" in low,
        "sec_hsts": "strict-transport-security" in headers,
        "sec_csp": "content-security-policy" in headers,
        "sec_xcto": "x-content-type-options" in headers,
        "sec_xfo": ("x-frame-options" in headers
                    or "frame-ancestors" in headers.get("content-security-policy", "").lower()),
        "compressed": enc in ("gzip", "br", "deflate", "zstd"),
        "cache_control": "cache-control" in headers,
        "deprecated_tags": len(re.findall(r"<(?:center|font|marquee|blink)\b", low)),
        "inline_handlers": len(re.findall(r"\son(?:click|error|load|mouseover)\s*=", low)),
    }


# (signal_key_is_bad_when_falsey, penalty, type, severity, priority, labels, title, description, fix)
_RULES = [
    ("https", 25, "Bug", "High", "P1", ["security"],
     "Page not served over HTTPS",
     "The page is served over plain HTTP, exposing users to interception and tampering.",
     "Serve the site over HTTPS and redirect HTTP→HTTPS; add an HSTS header."),
    ("has_viewport", 15, "Improvement", "Medium", "P2", ["mobile", "ux"],
     "No responsive viewport meta tag",
     "The page has no <meta name=\"viewport\">, so it will not adapt to mobile screens.",
     'Add <meta name="viewport" content="width=device-width, initial-scale=1"> to <head>.'),
    ("compressed", 10, "Improvement", "Medium", "P2", ["performance", "payload"],
     "Response not compressed",
     "The HTML response is served without gzip/brotli compression, inflating transfer size.",
     "Enable gzip or brotli compression at the server/CDN for text responses."),
    ("sec_csp", 8, "Improvement", "Medium", "P2", ["security"],
     "No Content-Security-Policy header",
     "Missing CSP leaves the page more exposed to XSS and injection.",
     "Add a Content-Security-Policy header scoped to the origins the page actually uses."),
    ("has_title", 8, "Improvement", "Medium", "P2", ["seo"],
     "Missing or empty <title>",
     "The page has no usable <title>, hurting SEO, tabs, and accessibility.",
     "Add a concise, descriptive <title> element to <head>."),
    ("sec_hsts", 6, "Improvement", "Low", "P3", ["security"],
     "No Strict-Transport-Security header",
     "Without HSTS, browsers can be downgraded to HTTP on first contact.",
     "Add: Strict-Transport-Security: max-age=31536000; includeSubDomains."),
    ("has_meta_description", 6, "Improvement", "Low", "P3", ["seo"],
     "No meta description",
     "Missing meta description weakens search-result snippets.",
     'Add <meta name="description" content="..."> summarising the page.'),
    ("sec_xfo", 4, "Improvement", "Low", "P3", ["security"],
     "No clickjacking protection",
     "No X-Frame-Options / frame-ancestors, so the page can be framed for clickjacking.",
     "Add X-Frame-Options: SAMEORIGIN (or a CSP frame-ancestors directive)."),
    ("cache_control", 4, "Improvement", "Low", "P3", ["performance"],
     "No Cache-Control header",
     "Missing Cache-Control prevents effective browser/CDN caching.",
     "Add an explicit Cache-Control policy appropriate to the resource."),
    ("has_lang", 3, "Improvement", "Low", "P3", ["accessibility"],
     "No lang attribute on <html>",
     "Missing lang hurts screen readers and translation.",
     'Set the document language, e.g. <html lang="en">.'),
    ("sec_xcto", 3, "Improvement", "Low", "P3", ["security"],
     "No X-Content-Type-Options header",
     "Without nosniff, browsers may MIME-sniff responses.",
     "Add: X-Content-Type-Options: nosniff."),
    ("has_h1", 3, "Improvement", "Low", "P3", ["seo", "accessibility"],
     "No <h1> heading",
     "No top-level heading weakens document structure for SEO and a11y.",
     "Add a single descriptive <h1> to the page."),
]


def hygiene(signals: dict) -> dict:
    """Deterministic 0-100 hygiene score + findings list (worst-first)."""
    score = 100
    findings = []
    for key, penalty, typ, sev, pri, labels, title, desc, fix in _RULES:
        if not signals.get(key):
            score -= penalty
            findings.append({
                "cause": "hygiene_" + key, "type": typ, "severity": sev, "priority": pri,
                "labels": labels, "title": title, "description": desc, "suggested_fix": fix,
                "affected": {"resource": "page", "status": None, "ms": 0, "bytes": 0},
                "evidence": "site hygiene check",
            })
    # Smells: deprecated markup / inline event handlers
    if signals.get("deprecated_tags"):
        score -= 6
        findings.append({
            "cause": "deprecated_markup", "type": "Improvement", "severity": "Low", "priority": "P3",
            "labels": ["best-practices"], "title": "Deprecated HTML tags in use",
            "description": f"{signals['deprecated_tags']} deprecated tag(s) (font/center/marquee/blink) found.",
            "suggested_fix": "Replace deprecated tags with semantic HTML + CSS.",
            "affected": {"resource": "page", "status": None, "ms": 0, "bytes": 0},
            "evidence": f"{signals['deprecated_tags']} deprecated tag(s)",
        })
    score = max(0, min(100, score))
    rating = "Good" if score >= 80 else ("Needs Work" if score >= 50 else "Poor")
    return {"score": score, "rating": rating, "findings": findings, "signals": signals}


def assess(metrics: dict) -> dict:
    """Convenience: signals -> hygiene result for a measurement."""
    return hygiene(extract_signals(metrics))
