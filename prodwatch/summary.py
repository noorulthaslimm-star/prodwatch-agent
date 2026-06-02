"""
ProdWatch — deterministic Execution Summary block builder.

Builds the section ④ Executive Summary as a markdown-lite string purely from the
measured/scored data, so a full multi-section briefing renders even when the LLM is
unavailable. The LLM prescribe step emits the SAME shape and replaces this when its
output is substantial. Pure stdlib, no framework imports, unit-testable.

Format contract (consumed by report._render_summary_body):
  - first non-marker line       -> headline
  - lines starting with '## '   -> section header
  - lines starting with '- '    -> bullet under the current section
"""
from __future__ import annotations

from .scoring import (
    BAND_LOAD, BAND_TTFB, BAND_WEIGHT, SAFE_THRESHOLD,
    fmt_bytes, fmt_ms,
)

_JS_BUDGET = 512_000        # keep in sync with the JS card threshold in report.py (build_deterministic_html)
_REQ_BUDGET = 80            # keep in sync with the request card threshold in report.py (build_deterministic_html)
# rule-of-thumb baseline, NOT a measured threshold: load at/below this is treated as "no added load time"
_CONV_BASELINE_MS = 1000


def word_count(text: str) -> int:
    return len((text or "").split())


def _budget_flag(value, band) -> str:
    """'within budget' / 'approaching budget' / 'over budget' vs a (good, poor) band."""
    good, poor = band
    if value <= good:
        return "within budget"
    if value >= poor:
        return "over budget"
    return "approaching budget"


def _section(lines: list, heading: str, bullets: list) -> None:
    """Append a '## heading' + '- bullet' block, skipping empty bullets / empty sections."""
    bullets = [str(b).strip() for b in bullets if b and str(b).strip()]
    if not bullets:
        return
    lines.append("")
    lines.append("## " + heading)
    for b in bullets:
        lines.append("- " + b)


def build_summary_blocks(scores: dict, quality: dict | None = None,
                         issues: list | None = None) -> str:
    quality = quality or {}
    issues = issues or []
    f = scores.get("forensics", {}) or {}
    blast = scores.get("blast", {}) or {}
    summ = scores.get("summary", {}) or {}

    blast_score = blast.get("score", 0)
    verdict = blast.get("verdict", "")
    nogo = blast_score < SAFE_THRESHOLD
    go_label = "NO-GO" if nogo else "GO"  # two-word headline badge (not the LLM release_recommendation)

    lines: list = [f"{verdict} — Blast {blast_score}/100 · {go_label}"]

    # ── Overview ─────────────────────────────────────────────
    ov = [f"Deployment Blast Score {blast_score}/100 — verdict: {verdict}."]
    perf = f.get("performance_score")
    if perf is not None:
        ov.append(f"Performance {perf}/100 ({f.get('performance_rating', '')}); "
                  f"site quality {quality.get('score', '—')}/100 ({quality.get('rating', '')}).")
    gated = blast.get("gated_by")
    if gated:
        ov.append(f"Headline score is capped by a {gated} finding — it cannot reach "
                  f"'Safe to deploy' until that is resolved.")
    if issues:
        ov.append(f"{len(issues)} issue(s) filed for triage; worst severity: "
                  f"{issues[0].get('severity', '')}.")
    else:
        ov.append("No Bugs or Improvements detected.")
    ov.append("A historical baseline exists — the score reflects regression vs the last run."
              if blast.get("has_baseline")
              else "First run for this host — this establishes the baseline; the score is an "
                   "absolute estimate, not a regression delta.")
    _section(lines, "Overview", ov)

    # ── Performance ──────────────────────────────────────────
    load = int(f.get("load_ms") or 0)
    ttfb = int(f.get("ttfb_ms") or 0)
    weight = int(f.get("total_bytes") or 0)
    js = int(f.get("js_bytes") or 0)
    reqs = int(f.get("request_count") or 0)
    perf_b = [
        f"Load time {fmt_ms(load)} — {_budget_flag(load, BAND_LOAD)}.",
        f"TTFB {fmt_ms(ttfb)} — {_budget_flag(ttfb, BAND_TTFB)}.",
        f"Page weight {fmt_bytes(weight)} — {_budget_flag(weight, BAND_WEIGHT)}.",
        f"JavaScript {fmt_bytes(js)} across {reqs} request(s) — "
        f"{'within budget' if js < _JS_BUDGET and reqs < _REQ_BUDGET else 'heavy'}.",
    ]
    _section(lines, "Performance", perf_b)

    # ── Quality ──────────────────────────────────────────────
    q_b = []
    if quality.get("score") is not None:
        llm_s = quality.get("llm_score")
        q_b.append(f"Site quality {quality.get('score')}/100 ({quality.get('rating', '')}); "
                   f"hygiene {quality.get('hygiene_score', '—')}, "
                   f"audit {llm_s if llm_s is not None else '—'}.")
    if quality.get("llm_summary"):
        q_b.append(str(quality["llm_summary"]))
    for x in [x for x in (quality.get("findings") or []) if x.get("title")][:4]:
        q_b.append(f"{x.get('severity', '')}: {x.get('title')}.")
    _section(lines, "Quality", q_b)

    # ── Resource Health ──────────────────────────────────────
    rh = [f"Resources — Healthy {summ.get('healthy', 0)}, Sluggish {summ.get('sluggish', 0)}, "
          f"Toxic {summ.get('toxic', 0)}, Dead {summ.get('dead', 0)} "
          f"(health score {summ.get('health_score', 0)}/100)."]
    for r in [r for r in scores.get("resources", []) if r.get("toxicity") in ("Dead", "Toxic")][:4]:
        rh.append(f"{r.get('toxicity')}: {r.get('url', '')} ({r.get('reason', '')}).")
    _section(lines, "Resource Health", rh)

    # ── Key Issues ───────────────────────────────────────────
    if issues:
        ki = []
        for it in issues[:5]:
            aff = (it.get("affected") or {}).get("resource") or "page"
            ev = it.get("evidence") or ""
            ev_s = f" — {ev}" if ev and ev != "n/a" else ""
            ki.append(f"{it.get('priority', '')} · {it.get('title', '')} [{aff}]{ev_s}.")
        _section(lines, "Key Issues", ki)

    # ── Business Impact ──────────────────────────────────────
    if load > _CONV_BASELINE_MS:
        added = load - _CONV_BASELINE_MS
        est = round(added / 100)  # ~1% conversion loss per 100 ms of added load
        _section(lines, "Business Impact", [
            f"Load time is ~{fmt_ms(added)} above a ~{_CONV_BASELINE_MS} ms target; by the "
            f"rule of thumb of ~1% conversion loss per 100 ms of added load, that is roughly "
            f"~{est}% potential conversion impact (an approximation, not a measurement)."])

    # ── Bottom Line ──────────────────────────────────────────
    if nogo:
        bl = [f"NO-GO — {verdict}. Resolve the items above (prioritise any Dead/Toxic "
              f"resources and quality gates) before releasing."]
    else:
        bl = [f"GO — {verdict}. No release-blocking issues; handle remaining improvements "
              f"as normal backlog."]
    _section(lines, "Bottom Line", bl)

    return "\n".join(lines)
