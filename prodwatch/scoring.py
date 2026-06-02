"""
ProdWatch — deterministic scoring engine.

Ported from the validated collector.js. Pure stdlib, no framework imports, so it
is independently unit-testable. Turns a raw measurement (see measure.py) plus an
optional historical baseline into:

  - Live Experience Forensics (timing/weight + a 0-100 performance score)
  - API/Resource Toxicity Analysis (Healthy / Sluggish / Toxic / Dead)
  - Deployment Blast Score (0-100, vs baseline) + GO/NO-GO verdict
  - a `critical` flag that drives the agent's re-check decision

Thresholds mirror docs/SCORING.md — keep the two in sync.
"""
from __future__ import annotations

# ---- Tunable thresholds (mirror docs/SCORING.md) -------------------------
DUR_TOXIC_MS = 1500
DUR_SLUGGISH_MS = 500
SIZE_TOXIC_BYTES = 1_048_576       # 1 MB
SIZE_SLUGGISH_BYTES = 256_000      # 250 KB

# Performance sub-score bands [good -> 100, poor -> 0]
BAND_TTFB = (800, 1800)
BAND_LOAD = (3000, 6000)
BAND_WEIGHT = (1_572_864, 5_242_880)  # 1.5 MB .. 5 MB
WEIGHTS = {"load": 0.45, "ttfb": 0.25, "weight": 0.30}

SAFE_THRESHOLD = 70
CAUTION_THRESHOLD = 50
MAX_LOAD_PENALTY = 40
MAX_PAYLOAD_PENALTY = 25
MAX_APIFAIL_PENALTY = 35

# Site-quality (hygiene + LLM auditor) blended into the deployment blast.
QUALITY_BLEND_WEIGHT = 0.45     # how much site-quality pulls the headline number
QUALITY_POOR_THRESHOLD = 50     # quality below this caps the verdict out of "Safe to deploy"

_RANK = {"Dead": 0, "Toxic": 1, "Sluggish": 2, "Healthy": 3}


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _score_metric(value, band):
    good, poor = band
    if value <= good:
        return 100
    if value >= poor:
        return 0
    return round(100 * (poor - value) / (poor - good))


def classify(duration_ms, size_bytes, status):
    """Classify one resource/API call. status may be 0/None when unknown."""
    has_status = isinstance(status, int) and status > 0
    reasons = []
    if has_status and status >= 500:
        return "Dead", f"server error {status}"
    if (has_status and 400 <= status < 500) or duration_ms > DUR_TOXIC_MS or size_bytes > SIZE_TOXIC_BYTES:
        cls = "Toxic"
        if has_status and 400 <= status < 500:
            reasons.append(f"client error {status}")
        if duration_ms > DUR_TOXIC_MS:
            reasons.append(f"slow {round(duration_ms)}ms")
        if size_bytes > SIZE_TOXIC_BYTES:
            reasons.append(f"oversized {fmt_bytes(size_bytes)}")
        return cls, ", ".join(reasons)
    if duration_ms >= DUR_SLUGGISH_MS or size_bytes >= SIZE_SLUGGISH_BYTES:
        if duration_ms >= DUR_SLUGGISH_MS:
            reasons.append(f"elevated latency {round(duration_ms)}ms")
        if size_bytes >= SIZE_SLUGGISH_BYTES:
            reasons.append(f"heavy payload {fmt_bytes(size_bytes)}")
        return "Sluggish", ", ".join(reasons)
    return "Healthy", "within limits"


def fmt_bytes(b):
    b = b or 0
    if b >= 1_048_576:
        return f"{b / 1_048_576:.2f} MB"
    if b >= 1024:
        return f"{b / 1024:.1f} KB"
    return f"{b} B"


def fmt_ms(v):
    return f"{round(v):,} ms"


def score(metrics: dict, baseline: dict | None = None) -> dict:
    """Compute the full ProdWatch result from a measurement + optional baseline."""
    if not metrics or not metrics.get("ok"):
        return {
            "ok": False,
            "error": (metrics or {}).get("error", "no metrics"),
            "blast": {"score": 0, "verdict": "Do not release", "has_baseline": False},
            "critical": True,
            "forensics": {}, "resources": [], "summary": {},
        }

    ttfb = float(metrics.get("ttfb_ms") or 0)
    load = float(metrics.get("doc_load_ms") or 0)
    weight = float(metrics.get("total_bytes") or 0)
    js_bytes = float(metrics.get("js_bytes") or 0)
    req_count = int(metrics.get("request_count") or 0)

    # ---- Classify each probed resource (these are our "API/resource" calls) ----
    resources = []
    for r in metrics.get("resources", []):
        cls, reason = classify(float(r.get("ms") or 0), int(r.get("bytes") or 0), int(r.get("status") or 0))
        resources.append({
            "url": r.get("url"),
            "type": r.get("type", "other"),
            "status": r.get("status") if r.get("status") else None,
            "ms": int(r.get("ms") or 0),
            "bytes": int(r.get("bytes") or 0),
            "toxicity": cls,
            "reason": reason,
        })
    resources.sort(key=lambda x: (_RANK[x["toxicity"]], -x["ms"]))

    summary = {"total": len(resources), "healthy": 0, "sluggish": 0, "toxic": 0, "dead": 0}
    for r in resources:
        summary[r["toxicity"].lower()] += 1
    fail_count = summary["toxic"] + summary["dead"]
    summary["fail_rate"] = (fail_count / summary["total"]) if summary["total"] else 0.0
    summary["health_score"] = _clamp(
        100 - summary["dead"] * 20 - summary["toxic"] * 12 - summary["sluggish"] * 4, 0, 100)

    # ---- Performance score (no FCP/LCP without a browser; use TTFB/load/weight) ----
    sub = {
        "ttfb": _score_metric(ttfb, BAND_TTFB),
        "load": _score_metric(load, BAND_LOAD),
        "weight": _score_metric(weight, BAND_WEIGHT),
    }
    perf_score = round(sub["load"] * WEIGHTS["load"] + sub["ttfb"] * WEIGHTS["ttfb"] + sub["weight"] * WEIGHTS["weight"])
    perf_rating = "Good" if perf_score >= 80 else ("Needs Work" if perf_score >= 50 else "Poor")

    # ---- Deployment Blast Score ----
    blast = {"score": 0, "verdict": "", "has_baseline": bool(baseline),
             "deltas": {"load_pct": None, "payload_pct": None, "api_fail_pts": None},
             "threshold": SAFE_THRESHOLD}
    if baseline and float(baseline.get("load_ms") or 0) > 0:
        base_load = float(baseline["load_ms"])
        base_weight = float(baseline.get("total_bytes") or 1) or 1
        load_pct = (load - base_load) / base_load
        payload_pct = (weight - base_weight) / base_weight
        api_fail_pts = summary["fail_rate"] - float(baseline.get("fail_rate") or 0)
        p_load = _clamp(load_pct * 100, 0, MAX_LOAD_PENALTY)
        p_pay = _clamp(payload_pct * 100 * 0.5, 0, MAX_PAYLOAD_PENALTY)
        p_api = _clamp(api_fail_pts * 100, 0, MAX_APIFAIL_PENALTY)
        blast["score"] = int(_clamp(round(100 - p_load - p_pay - p_api), 0, 100))
        blast["deltas"] = {
            "load_pct": round(load_pct * 100, 1),
            "payload_pct": round(payload_pct * 100, 1),
            "api_fail_pts": round(api_fail_pts * 100, 1),
        }
    else:
        blast["score"] = int(_clamp(round(0.6 * perf_score + 0.4 * summary["health_score"]), 0, 100))

    # Strict gating: a Toxic or Dead resource is, by definition, actively degrading the
    # experience, so it must pull the release out of the "Safe to deploy" band regardless
    # of how good the raw timing/weight numbers look. A fast, lightweight page with a
    # poisoned API is NOT safe to ship. Dead caps the score into "Do not release";
    # Toxic caps it into "Caution". This keeps the headline number honest with `critical`.
    blast["raw_score"] = blast["score"]
    if summary["dead"] > 0:
        blast["score"] = min(blast["score"], CAUTION_THRESHOLD - 1)
        blast["gated_by"] = "dead"
    elif summary["toxic"] > 0:
        blast["score"] = min(blast["score"], SAFE_THRESHOLD - 1)
        blast["gated_by"] = "toxic"
    else:
        blast["gated_by"] = None

    blast["verdict"] = ("Safe to deploy" if blast["score"] >= SAFE_THRESHOLD
                        else ("Caution" if blast["score"] >= CAUTION_THRESHOLD else "Do not release"))
    critical = blast["score"] < SAFE_THRESHOLD or summary["dead"] > 0 or summary["toxic"] > 0

    new_baseline = {
        "url": metrics.get("url"),
        "load_ms": round(load),
        "ttfb_ms": round(ttfb),
        "total_bytes": round(weight),
        "js_bytes": round(js_bytes),
        "fail_rate": summary["fail_rate"],
        "request_count": req_count,
        "performance_score": perf_score,
    }

    return {
        "ok": True,
        "url": metrics.get("url"),
        "forensics": {
            "ttfb_ms": round(ttfb), "load_ms": round(load), "total_bytes": round(weight),
            "js_bytes": round(js_bytes), "request_count": req_count,
            "performance_score": perf_score, "performance_rating": perf_rating, "sub_scores": sub,
        },
        "resources": resources,
        "summary": summary,
        "blast": blast,
        "critical": critical,
        "new_baseline": new_baseline,
    }


def apply_quality(scores: dict, quality_score: int) -> dict:
    """Blend a 0-100 site-quality score (deterministic hygiene + LLM auditor) into the
    deployment blast and re-derive the verdict.

    The pre-quality technical blast stays visible as `blast.technical_score`. Strictness
    rules: a **Poor** quality score (< QUALITY_POOR_THRESHOLD), any **Toxic** resource, or
    any **Dead** resource all prevent a "Safe to deploy" verdict — a fast, lightweight page
    that is low-quality or serving a poisoned API is not safe to ship. Mutates and returns
    `scores`. Safe to call with a missing/failed quality score (pass the hygiene floor)."""
    if not scores.get("ok"):
        return scores
    blast = scores.get("blast", {})
    summary = scores.get("summary", {})
    technical = int(blast.get("raw_score", blast.get("score", 0)))
    q = int(_clamp(round(quality_score), 0, 100))
    overall = int(_clamp(round((1 - QUALITY_BLEND_WEIGHT) * technical + QUALITY_BLEND_WEIGHT * q), 0, 100))

    gated = None
    if q < QUALITY_POOR_THRESHOLD:
        overall = min(overall, SAFE_THRESHOLD - 1)
        gated = "quality"
    if summary.get("dead", 0) > 0:
        overall = min(overall, CAUTION_THRESHOLD - 1)
        gated = "dead"
    elif summary.get("toxic", 0) > 0:
        overall = min(overall, SAFE_THRESHOLD - 1)
        gated = gated or "toxic"

    blast["technical_score"] = technical
    blast["quality_score"] = q
    blast["score"] = overall
    blast["gated_by"] = gated
    blast["verdict"] = ("Safe to deploy" if overall >= SAFE_THRESHOLD
                        else ("Caution" if overall >= CAUTION_THRESHOLD else "Do not release"))
    scores["critical"] = (overall < SAFE_THRESHOLD or summary.get("dead", 0) > 0
                          or summary.get("toxic", 0) > 0)
    return scores
