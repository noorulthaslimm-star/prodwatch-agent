"""
ProdWatch — HTML report renderer.

Reuses Templates/report.html (token placeholders) and builds the deterministic
report body (forensics cards, toxicity table, blast section) from a scores dict.
Mirrors the fragments the original collector.js produced, so the template styles
apply unchanged. The AI narrative fragment is injected separately.
"""
from __future__ import annotations

import html
import os
from urllib.parse import urlparse

from .scoring import fmt_bytes, fmt_ms

VERSION = "agent-1.0.0"
_TEMPLATE_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "Templates", "report.html")


def _esc(s) -> str:
    return html.escape("" if s is None else str(s), quote=True)


def _short_url(u: str) -> str:
    try:
        p = urlparse(u)
        path = p.path or "/"
        if len(path) > 48:
            path = path[:45] + "..."
        return (p.netloc or "") + path + ("?…" if p.query else "")
    except Exception:
        return str(u)[:60]


def _verdict_class(blast_score: int) -> str:
    return "good" if blast_score >= 70 else ("warn" if blast_score >= 50 else "bad")


def _metric_card(label, value_str, sub100):
    rate = "good" if sub100 >= 80 else ("warn" if sub100 >= 50 else "bad")
    return (f'<div class="metric"><div class="metric-val {rate}">{_esc(value_str)}</div>'
            f'<div class="metric-label">{_esc(label)}</div></div>')


def build_deterministic_html(scores: dict) -> str:
    f = scores.get("forensics", {})
    summary = scores.get("summary", {})
    blast = scores.get("blast", {})
    sub = f.get("sub_scores", {})
    vclass = _verdict_class(blast.get("score", 0))

    # ① Forensics cards
    cards = "".join([
        _metric_card("Load Time", fmt_ms(f.get("load_ms", 0)), sub.get("load", 0)),
        _metric_card("TTFB", fmt_ms(f.get("ttfb_ms", 0)), sub.get("ttfb", 0)),
        _metric_card("Page Weight", fmt_bytes(f.get("total_bytes", 0)), sub.get("weight", 0)),
        _metric_card("JS Bytes", fmt_bytes(f.get("js_bytes", 0)), 100 if f.get("js_bytes", 0) < 512000 else 40),
        _metric_card("Requests", str(f.get("request_count", 0)), 100 if f.get("request_count", 0) < 80 else 40),
    ])
    forensics_html = (
        f'<p class="score-line">Performance Score: '
        f'<b class="{vclass}">{f.get("performance_score", 0)}/100</b> — {_esc(f.get("performance_rating", ""))} '
        f'<span class="muted small">(HTTP probe — no browser render metrics)</span></p>'
        f'<div class="cards">{cards}</div>'
    )

    # ② Toxicity table
    rows = []
    resources = scores.get("resources", [])
    if not resources:
        rows.append('<tr><td colspan="5" class="muted">No resources captured.</td></tr>')
    else:
        for r in resources[:40]:
            status = '<span class="muted">n/a</span>' if not r.get("status") else _esc(r["status"])
            size = fmt_bytes(r["bytes"]) if r.get("bytes") else '<span class="muted">n/a</span>'
            rows.append(
                f'<tr><td><span class="badge badge-{r["toxicity"].lower()}">{_esc(r["toxicity"])}</span></td>'
                f'<td class="url" title="{_esc(r["url"])}">{_esc(_short_url(r["url"]))}</td>'
                f'<td>{status}</td><td>{_esc(fmt_ms(r["ms"]))}</td><td>{size}</td></tr>'
            )
    tox_html = (
        f'<div class="api-summary">'
        f'<span class="badge badge-healthy">Healthy {summary.get("healthy",0)}</span>'
        f'<span class="badge badge-sluggish">Sluggish {summary.get("sluggish",0)}</span>'
        f'<span class="badge badge-toxic">Toxic {summary.get("toxic",0)}</span>'
        f'<span class="badge badge-dead">Dead {summary.get("dead",0)}</span>'
        f'<span class="api-health">Resource Health Score: <b>{summary.get("health_score",0)}/100</b></span></div>'
        f'<table class="api-table"><thead><tr><th>Class</th><th>Resource</th><th>Status</th><th>Time</th><th>Size</th>'
        f'</tr></thead><tbody>{"".join(rows)}</tbody></table>'
    )

    # ③ Blast
    if blast.get("has_baseline"):
        d = blast.get("deltas", {})
        def _bar(label, pct):
            pct = pct or 0
            worse = pct > 0
            w = max(0, min(100, abs(pct)))
            return (f'<div class="bar-row"><span class="bar-label">{_esc(label)}</span>'
                    f'<span class="bar-track"><span class="bar-fill {"bad" if worse else "good"}" '
                    f'style="width:{w:.0f}%"></span></span>'
                    f'<span class="bar-val">{"+" if worse else ""}{pct}%</span></div>')
        delta_html = ('<div class="timeline"><h4>Regression vs Baseline</h4>'
                      + _bar("Load time", d.get("load_pct")) + _bar("Page weight", d.get("payload_pct"))
                      + _bar("Resource failure rate (pts)", d.get("api_fail_pts")) + '</div>')
    else:
        delta_html = ('<p class="muted">No historical baseline yet — this run establishes it; '
                      'the score above is an absolute estimate and the next run will compare against it.</p>')
    blast_html = (
        f'<div class="blast"><div class="blast-score {vclass}">{blast.get("score",0)}'
        f'<span class="blast-out">/100</span></div>'
        f'<div class="blast-verdict {vclass}">{_esc(blast.get("verdict",""))}</div></div>{delta_html}'
    )

    return (
        f'<section><h2>① Live Experience Forensics</h2>{forensics_html}</section>'
        f'<section><h2>② API / Resource Toxicity Analysis</h2>{tox_html}</section>'
        f'<section><h2>③ Deployment Blast Score</h2>{blast_html}</section>'
    )


def render_report(scores: dict, ai_html: str, url: str, generated_at: str, template_path: str | None = None) -> str:
    path = template_path or _TEMPLATE_PATH
    with open(path, "r", encoding="utf-8") as fh:
        tpl = fh.read()
    blast = scores.get("blast", {})
    vclass = _verdict_class(blast.get("score", 0))
    return (tpl
            .replace("{{URL}}", _esc(url))
            .replace("{{GENERATED_AT}}", _esc(generated_at))
            .replace("{{BLAST_SCORE}}", str(blast.get("score", 0)))
            .replace("{{VERDICT}}", _esc(blast.get("verdict", "")))
            .replace("{{VERDICT_CLASS}}", vclass)
            .replace("{{DETERMINISTIC}}", build_deterministic_html(scores))
            .replace("{{AI}}", ai_html or "")
            .replace("{{COLLECTOR_VERSION}}", VERSION))
