"""
ProdWatch — HTML report renderer.

Fills Templates/report.html (token placeholders) with:
  ① Live Experience Forensics, ② API/Resource Toxicity, ③ Deployment Blast Score
     (now showing the technical vs quality breakdown), ④ Executive Summary + Release
     Decision (LLM prose), and ⑤ JIRA-Ready Issues (a grid built from the scoring +
     quality findings, with LLM-written Summary/Description/Fix per issue).
The numbers stay deterministic; the LLM supplies prose only.
"""
from __future__ import annotations

import html
import os
import re
from urllib.parse import urlparse

from .scoring import fmt_bytes, fmt_ms

VERSION = "agent-1.1.0"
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


def build_deterministic_html(scores: dict, quality: dict | None = None) -> str:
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

    # ③ Blast — with technical vs quality breakdown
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

    breakdown = ""
    if blast.get("quality_score") is not None or blast.get("technical_score") is not None:
        gated = blast.get("gated_by")
        gate_note = (f' <span class="muted small">· capped by {_esc(gated)} finding</span>' if gated else "")
        qrate = quality.get("rating") if quality else ""
        breakdown = (
            '<div class="breakdown">'
            f'<span class="bk">Technical <b>{blast.get("technical_score", blast.get("score",0))}</b></span>'
            f'<span class="bk">Quality <b>{blast.get("quality_score", "—")}</b> '
            f'<span class="muted small">{_esc(qrate)}</span></span>'
            f'<span class="bk">Overall <b>{blast.get("score",0)}</b></span>'
            f'{gate_note}</div>'
        )

    blast_html = (
        f'<div class="blast"><div class="blast-score {vclass}">{blast.get("score",0)}'
        f'<span class="blast-out">/100</span></div>'
        f'<div class="blast-verdict {vclass}">{_esc(blast.get("verdict",""))}</div></div>'
        f'{breakdown}{delta_html}'
    )

    return (
        f'<section><h2><span class="num">①</span> Live Experience Forensics</h2>{forensics_html}</section>'
        f'<section><h2><span class="num">②</span> API / Resource Toxicity Analysis</h2>{tox_html}</section>'
        f'<section><h2><span class="num">③</span> Deployment Blast Score</h2>{blast_html}</section>'
    )


def _render_summary_body(summary: str) -> str:
    """Parse the markdown-lite Execution Summary (a headline line, '## Section' headers,
    and '- bullet' lines) into HTML. Lenient: unknown lines become paragraphs, so a
    malformed LLM response never breaks the report, and a plain string with no markers
    renders as a single headline paragraph."""
    if not summary:
        return ""
    out: list[str] = []
    bullets: list[str] = []
    headline_emitted = False  # the first free-form line is the headline; the rest are body

    def flush():
        if bullets:
            out.append('<ul class="exec-list">' + "".join(bullets) + "</ul>")
            bullets.clear()

    for raw in summary.split("\n"):
        line = raw.strip()
        if not line:
            continue
        h = re.match(r"^##\s+(.*)$", line)   # lenient: any whitespace after '##'
        if h:
            flush()
            out.append(f'<h4 class="exec-h">{_esc(h.group(1).strip())}</h4>')
            headline_emitted = True
            continue
        m = re.match(r"^[-*•]\s+(.*)$", line)
        if m:
            bullets.append(f"<li>{_esc(m.group(1).strip())}</li>")
            continue
        flush()
        cls = "exec-headline" if not headline_emitted else "exec"
        out.append(f'<p class="{cls}">{_esc(line)}</p>')
        headline_emitted = True
    flush()
    return "".join(out)


def build_prescription_html(summary: str, recommendation: str) -> str:
    summary = (summary or "").strip()
    recommendation = (recommendation or "").strip()
    body = _render_summary_body(summary)
    up = recommendation.upper()
    nogo = "NO-GO" in up or up.startswith("NO")
    go = up.startswith("GO") and not nogo
    cls = "good" if go else ("bad" if nogo else "warn")
    rec_html = (f'<div class="reco reco-{cls}"><span class="reco-tag">Release</span>'
                f'<span>{_esc(recommendation)}</span></div>') if recommendation else ""
    if not body and not rec_html:
        return '<p class="muted">No summary available.</p>'
    return body + rec_html


# Zero → Hero rating ladder, derived from the overall blast score.
_TIERS = [(0, "Zero", "🪦"), (30, "Weak", "🚧"), (50, "Fair", "⚖️"), (70, "Strong", "💪"), (85, "Hero", "🏆")]


def _rating_index(score: int) -> int:
    idx = 0
    for i, (mn, _name, _emoji) in enumerate(_TIERS):
        if score >= mn:
            idx = i
    return idx


def build_rating_ladder(score: int) -> str:
    idx = _rating_index(score)
    rungs = []
    for i, (_mn, name, emoji) in enumerate(_TIERS):
        cls = "rung active" if i == idx else ("rung done" if i < idx else "rung")
        rungs.append(f'<div class="{cls}"><span class="rung-emoji">{emoji}</span>'
                     f'<span class="rung-name">{_esc(name)}</span></div>')
    return "".join(rungs)


def _issue_card(it: dict) -> str:
    pri = it.get("priority", "P3")
    pcls = {"P1": "p1", "P2": "p2", "P3": "p3"}.get(pri, "p3")
    typ = it.get("type", "Improvement")
    tcls = "bug" if typ == "Bug" else "imp"
    labels = "".join(f'<span class="chip">{_esc(l)}</span>' for l in (it.get("labels") or []))
    aff = it.get("affected") or {}
    res = aff.get("resource") or "page"
    res_disp = "whole page" if res == "page" else _short_url(res)
    ev = it.get("evidence") or ""
    ev_html = f' · <span class="ev">{_esc(ev)}</span>' if ev else ""
    fix = it.get("suggested_fix") or ""
    fix_html = f'<div class="fix"><b>Fix</b> {_esc(fix)}</div>' if fix else ""
    desc = it.get("description") or ""
    return (
        f'<div class="issue issue-{pcls}">'
        f'<div class="issue-head">'
        f'<span class="pri pri-{pcls}">{_esc(pri)}</span>'
        f'<span class="itype itype-{tcls}">{_esc(typ)}</span>'
        f'<span class="sev">{_esc(it.get("severity",""))}</span>'
        f'<span class="iid">{_esc(it.get("id",""))}</span>'
        f'</div>'
        f'<div class="issue-title">{_esc(it.get("title",""))}</div>'
        f'<div class="issue-meta"><span class="res" title="{_esc(res)}">{_esc(res_disp)}</span>{ev_html}</div>'
        f'<p class="issue-desc">{_esc(desc)}</p>'
        f'{fix_html}'
        f'<div class="labels">{labels}</div>'
        f'</div>'
    )


def build_issues_html(issues: list, issues_total: int = 0) -> str:
    issues = issues or []
    if not issues:
        return ('<div class="no-issues">✅ Nothing to file — no Bugs or Improvements detected. '
                'Safe to ship.</div>')
    cards = "".join(_issue_card(it) for it in issues)
    overflow = ""
    if issues_total and issues_total > len(issues):
        overflow = (f'<p class="muted small">Showing the {len(issues)} highest-priority of '
                    f'{issues_total} issues.</p>')
    intro = ('<p class="muted small">Each card is a ready-to-file ticket — Summary, Issue Type, '
             'Priority, Labels, Description and Fix.</p>')
    return f'{intro}<div class="issues-grid">{cards}</div>{overflow}'


def render_report(scores: dict, issues: list, summary: str, recommendation: str,
                  url: str, generated_at: str, quality: dict | None = None,
                  issues_total: int = 0, template_path: str | None = None) -> str:
    path = template_path or _TEMPLATE_PATH
    with open(path, "r", encoding="utf-8") as fh:
        tpl = fh.read()
    blast = scores.get("blast", {})
    f = scores.get("forensics", {})
    score_val = blast.get("score", 0)
    vclass = _verdict_class(score_val)
    ridx = _rating_index(score_val)
    q = quality or {}
    if q.get("llm_ok"):
        engine = f'quality audit by {_esc(q.get("engine", "LLM"))} · prose by UiPath GenAI'
    else:
        err = q.get("llm_error")
        engine = ('deterministic fallback — LLM unavailable'
                  + (f' ({_esc(err)})' if err else '') + '; scores still valid')
    return (tpl
            .replace("{{ENGINE}}", engine)
            .replace("{{RATING_EMOJI}}", _TIERS[ridx][2])
            .replace("{{RATING_NAME}}", _esc(_TIERS[ridx][1]))
            .replace("{{RATING_LADDER}}", build_rating_ladder(score_val))
            .replace("{{URL}}", _esc(url))
            .replace("{{GENERATED_AT}}", _esc(generated_at))
            .replace("{{BLAST_SCORE}}", str(blast.get("score", 0)))
            .replace("{{VERDICT}}", _esc(blast.get("verdict", "")))
            .replace("{{VERDICT_CLASS}}", vclass)
            .replace("{{PERF_SCORE}}", str(f.get("performance_score", 0)))
            .replace("{{QUALITY_SCORE}}", str(q.get("score", "—")))
            .replace("{{REQUESTS}}", str(f.get("request_count", 0)))
            .replace("{{DETERMINISTIC}}", build_deterministic_html(scores, quality))
            .replace("{{PRESCRIPTION}}", build_prescription_html(summary, recommendation))
            .replace("{{ISSUES}}", build_issues_html(issues, issues_total))
            .replace("{{COLLECTOR_VERSION}}", VERSION))
