"""
ProdWatch — JIRA-ready issue builder.

Deterministically turns the scoring result (resource toxicity, page performance) plus the
site-quality findings into a worst-first list of JIRA-shaped issues. Each issue maps onto a
JIRA ticket: Summary (title), Issue Type (Bug/Improvement), Priority (P1/P2/P3), Severity,
Labels, Description, Suggested fix, and the affected resource + evidence.

This builds the *skeleton* (which issues exist + their classification + a templated
Summary/Description/Fix). The LLM (prescribe step) rewrites the prose per issue id; the
templates here are the fallback when the LLM is unavailable. Pure stdlib, unit-testable.
"""
from __future__ import annotations

from .scoring import fmt_bytes

_SEV_RANK = {"Critical": 0, "High": 1, "Medium": 2, "Low": 3}
_SEV_PRIORITY = {"Critical": "P1", "High": "P1", "Medium": "P2", "Low": "P3"}


def _short(url: str, n: int = 52) -> str:
    u = (url or "").split("?")[0]
    u = u.replace("https://", "").replace("http://", "")
    return u if len(u) <= n else u[: n - 1] + "…"


def _evidence(r: dict) -> str:
    parts = []
    if r.get("status"):
        parts.append(str(r["status"]))
    if r.get("ms"):
        parts.append(f"{r['ms']} ms")
    if r.get("bytes"):
        parts.append(fmt_bytes(r["bytes"]))
    return " · ".join(parts) or "n/a"


def _fix_for_reason(reason: str) -> str:
    r = (reason or "").lower()
    if "oversized" in r or "payload" in r:
        return ("Shrink the response: compress (gzip/brotli), resize/optimise assets, or "
                "paginate/filter the payload; add cache headers.")
    if "client error" in r:
        return "Fix the failing request (4xx) — check the URL, auth, and parameters."
    if "server error" in r:
        return ("Investigate the 5xx upstream: add health checks, a timeout, and a graceful "
                "fallback so users never see the raw failure.")
    if "slow" in r or "latency" in r:
        return ("Speed it up: async/defer or lazy-load, cache the response, and add a "
                "timeout + retry so one slow call can't block the page.")
    return "Optimise this resource's size and latency."


def _resource_issue(r: dict) -> dict:
    tox = r.get("toxicity")
    reason = r.get("reason", "")
    rtype = r.get("type", "resource")
    affected = {"resource": r.get("url"), "status": r.get("status"),
                "ms": int(r.get("ms") or 0), "bytes": int(r.get("bytes") or 0)}
    if tox == "Dead":
        sev, typ = "Critical", "Bug"
        labels = ["reliability", rtype]
        title = f"Dead {rtype}: {_short(r.get('url',''))}"
        desc = (f"{r.get('url')} failed ({reason or 'no response'}). Anyone hitting this path "
                f"sees an error or a broken page.")
    elif tox == "Toxic":
        sev, typ = "High", "Bug"
        labels = ["performance"]
        if "client error" in reason:
            labels = ["reliability"]
        elif "oversized" in reason:
            labels = ["performance", "payload"]
        elif "slow" in reason:
            labels = ["performance", "latency"]
        title = f"Toxic {rtype}: {_short(r.get('url',''))}"
        desc = (f"{r.get('url')} is Toxic ({reason}) — actively degrading the user experience.")
    else:  # Sluggish
        sev, typ = "Medium", "Improvement"
        labels = ["performance", "payload" if "payload" in reason else "latency"]
        title = f"Sluggish {rtype}: {_short(r.get('url',''))}"
        desc = f"{r.get('url')} is Sluggish ({reason})."
    return {
        "type": typ, "severity": sev, "priority": _SEV_PRIORITY[sev], "labels": labels,
        "affected": affected, "evidence": _evidence(r), "cause": f"resource_{tox.lower()}",
        "title": title, "description": desc, "suggested_fix": _fix_for_reason(reason),
    }


def _normalize(f: dict) -> dict:
    """Normalise a quality finding (from quality.py / LLM) into a full issue dict."""
    sev = f.get("severity", "Medium")
    return {
        "type": f.get("type", "Improvement"),
        "severity": sev,
        "priority": f.get("priority", _SEV_PRIORITY.get(sev, "P2")),
        "labels": f.get("labels", []),
        "affected": f.get("affected", {"resource": "page", "status": None, "ms": 0, "bytes": 0}),
        "evidence": f.get("evidence", ""),
        "cause": f.get("cause", "quality"),
        "title": f.get("title", "Quality issue"),
        "description": f.get("description", ""),
        "suggested_fix": f.get("suggested_fix", ""),
    }


def build_issues(scores: dict, quality_findings: list | None = None) -> list:
    """Worst-first JIRA-shaped issues from scoring + quality findings. Each carries a
    templated Summary/Description/Fix (LLM rewrites these later, by id)."""
    issues = []

    for r in scores.get("resources", []):
        if r.get("toxicity") in ("Dead", "Toxic", "Sluggish"):
            issues.append(_resource_issue(r))

    # Page-level performance, from forensics.
    f = scores.get("forensics", {})
    ps = f.get("performance_score", 100)
    if ps < 80:
        poor = ps < 50
        load_ms = int(f.get("load_ms") or 0)
        issues.append({
            "type": "Bug" if poor else "Improvement",
            "severity": "High" if poor else "Medium",
            "priority": "P1" if poor else "P2",
            "labels": ["performance"],
            "affected": {"resource": "page", "status": None, "ms": load_ms,
                         "bytes": int(f.get("total_bytes") or 0)},
            "evidence": f"load {load_ms} ms · {fmt_bytes(f.get('total_bytes', 0))}",
            "cause": "slow_page",
            "title": "Slow page load" if poor else "Page load could be faster",
            "description": (f"Page performance score is {ps}/100 "
                            f"({'Poor' if poor else 'Needs Work'}) — load {load_ms} ms, "
                            f"TTFB {int(f.get('ttfb_ms') or 0)} ms, "
                            f"weight {fmt_bytes(f.get('total_bytes', 0))}."),
            "suggested_fix": ("Reduce TTFB (server/cache/CDN), defer non-critical JS, and trim "
                              "page weight (compress, lazy-load, code-split)."),
        })

    for qf in (quality_findings or []):
        issues.append(_normalize(qf))

    issues.sort(key=lambda i: (_SEV_RANK.get(i["severity"], 9), i.get("priority", "P3")))
    for n, issue in enumerate(issues, 1):
        issue["id"] = f"PW-{n}"
    return issues


def merge_llm_prose(issues: list, llm_issues: list | None) -> list:
    """Overlay LLM-written title/description/suggested_fix onto issues, matched by id.
    Unknown/missing ids keep their deterministic template text."""
    by_id = {}
    for li in (llm_issues or []):
        if isinstance(li, dict) and li.get("id"):
            by_id[str(li["id"])] = li
    for issue in issues:
        li = by_id.get(issue["id"])
        if not li:
            continue
        for k in ("title", "description", "suggested_fix"):
            v = li.get(k)
            if isinstance(v, str) and v.strip():
                issue[k] = v.strip()
    return issues
