# Execution Summary Expansion — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Expand the report's section ④ "Executive Summary" into a comprehensive, bulleted, multi-section briefing (≥500 words when data supports it) — on both the LLM path and the deterministic fallback.

**Architecture:** A new pure-stdlib `prodwatch/summary.py` builds the summary as a *markdown-lite string* (headline line, `## Section` headers, `- bullet` lines) from the already-scored data — the guaranteed floor. The `prescribe` LLM step is re-prompted to emit the SAME shape, and is used only when its output is substantial (≥150 words); otherwise the deterministic floor is used. The report renderer parses the markdown-lite string into a headline + grouped `<ul>` bullet sections. Numbers stay deterministic; only prose lengthens.

**Tech Stack:** Python 3 stdlib, LangGraph, UiPath LLM Gateway (`UiPathChat`). Tests are plain asserts in `tests/test_scoring.py` (no pytest, no network, no LLM).

**Spec:** `docs/superpowers/specs/2026-06-02-execution-summary-expansion-design.md`

---

## File Structure

- **Create `prodwatch/summary.py`** — `build_summary_blocks(scores, quality, issues) -> str` + `word_count()`. Pure stdlib, no framework imports. Single responsibility: assemble the markdown-lite Execution Summary from scored data.
- **Modify `prodwatch/prompts.py`** — rewrite `PRESCRIBE_SYSTEM`'s `executive_summary` field spec to the new markdown-lite, ≥500-word contract.
- **Modify `prodwatch/report.py`** — replace `build_prescription_html` body with a markdown-lite parser (`_render_summary_body`). Signature unchanged.
- **Modify `Templates/report.html`** — add CSS for `.exec-headline`, `.exec-h`, `.exec-list`.
- **Modify `main.py`** — `_get_llm` gains a `max_tokens` param; `prescribe_node` computes the deterministic floor, raises the `[:600]` cap to `[:6000]`, and selects LLM-vs-floor by word count.
- **Modify `tests/test_scoring.py`** — add tests for the builder, the bulleted render, and a prompt guard.

---

## Task 1: Deterministic summary builder (`prodwatch/summary.py`)

**Files:**
- Create: `prodwatch/summary.py`
- Test: `tests/test_scoring.py` (append a `[build_summary_blocks]` block)

- [ ] **Step 1: Write the failing test**

Append this block to `tests/test_scoring.py` immediately **before** the final two lines (`print("\n" + (...))` and `sys.exit(...)`):

```python
print("\n[build_summary_blocks]")
from prodwatch.summary import build_summary_blocks, word_count   # noqa: E402
_q = {"score": 40, "rating": "Poor", "hygiene_score": 55, "llm_score": 25,
      "llm_summary": "Markup is dated and missing modern basics.", "findings": []}
blocks = build_summary_blocks(st, _q, iss)   # st = score(TOXIC); iss = build_issues(st)
_lines = blocks.splitlines()
check(_lines[0].strip() != "" and not _lines[0].startswith(("##", "-")),
      "summary starts with a headline line")
check("## Overview" in blocks, "summary has Overview section")
check("## Performance" in blocks, "summary has Performance section")
check("## Resource Health" in blocks, "summary has Resource Health section")
check("## Key Issues" in blocks, "summary has Key Issues section")
check("## Bottom Line" in blocks, "summary has Bottom Line section")
check(any(l.startswith("- ") for l in _lines), "summary uses '- ' bullets")
check(word_count(blocks) >= 120, f"summary is a full briefing ({word_count(blocks)} words)")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 tests/test_scoring.py`
Expected: FAIL — `ModuleNotFoundError: No module named 'prodwatch.summary'`

- [ ] **Step 3: Create the module**

Create `prodwatch/summary.py` with exactly this content:

```python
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

_JS_BUDGET = 512_000        # mirrors the JS card threshold in report.py
_REQ_BUDGET = 80            # mirrors the request card threshold in report.py
_CONV_BASELINE_MS = 1000    # load at/below this is treated as "no added load time"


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

    score = blast.get("score", 0)
    verdict = blast.get("verdict", "")
    nogo = score < SAFE_THRESHOLD
    reco = "NO-GO" if nogo else "GO"

    lines: list = [f"{verdict} — Blast {score}/100 · {reco}"]

    # ── Overview ─────────────────────────────────────────────
    ov = [f"Deployment Blast Score {score}/100 — verdict: {verdict}."]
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
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python3 tests/test_scoring.py`
Expected: PASS — all `[build_summary_blocks]` checks pass; every other section still PASSES.

- [ ] **Step 5: Commit**

```bash
git add prodwatch/summary.py tests/test_scoring.py
git commit -m "feat: deterministic Execution Summary block builder

Pure-stdlib build_summary_blocks() assembles the section ④ summary as a
markdown-lite string (headline + ## sections + - bullets) from scored data.

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

## Task 2: Renderer parses markdown-lite into bullet groups (`report.py` + template CSS)

**Files:**
- Modify: `prodwatch/report.py:143-157` (`build_prescription_html`)
- Modify: `Templates/report.html:96` (insert CSS after the `.exec` rule)
- Test: `tests/test_scoring.py` (append a `[render_report with bulleted summary]` block)

- [ ] **Step 1: Write the failing test**

Append this block to `tests/test_scoring.py` immediately **before** the final `print("\n" + (...))` line (it reuses `blocks` from Task 1, so it must come after the `[build_summary_blocks]` block):

```python
print("\n[render_report with bulleted summary]")
html2 = render_report(st, iss, blocks, "NO-GO — Do not release.",
                      "https://y", "2026-06-02 10:00:00",
                      quality={"score": 40, "rating": "Poor"}, issues_total=len(iss))
check("exec-h" in html2, "section headers rendered (exec-h)")
check("exec-list" in html2 and "<li>" in html2, "bullets rendered as <li>")
check("exec-headline" in html2, "headline line rendered (exec-headline)")
check("{{" not in html2, "no leftover tokens with bulleted summary")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 tests/test_scoring.py`
Expected: FAIL — `exec-h` / `exec-list` not in output (the current renderer escapes `##` and `-` as plain `<p class="exec">` text).

- [ ] **Step 3: Rewrite the renderer**

In `prodwatch/report.py`, replace the entire `build_prescription_html` function (currently lines 143-157) with these two functions:

```python
def _render_summary_body(summary: str) -> str:
    """Parse the markdown-lite Execution Summary (a headline line, '## Section' headers,
    and '- bullet' lines) into HTML. Lenient: unknown lines become paragraphs, so a
    malformed LLM response never breaks the report, and a plain string with no markers
    renders as a single headline paragraph."""
    if not summary:
        return ""
    out: list[str] = []
    bullets: list[str] = []
    started = False  # have we emitted the headline / first block yet?

    def flush():
        if bullets:
            out.append('<ul class="exec-list">' + "".join(bullets) + "</ul>")
            bullets.clear()

    for raw in summary.split("\n"):
        line = raw.strip()
        if not line:
            continue
        if line.startswith("## "):
            flush()
            out.append(f'<h4 class="exec-h">{_esc(line[3:].strip())}</h4>')
            started = True
            continue
        m = re.match(r"^[-*•]\s+(.*)$", line)
        if m:
            bullets.append(f"<li>{_esc(m.group(1).strip())}</li>")
            continue
        flush()
        cls = "exec-headline" if not started else "exec"
        out.append(f'<p class="{cls}">{_esc(line)}</p>')
        started = True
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
```

(`re` is already imported at the top of `report.py`; no new import needed.)

- [ ] **Step 4: Add the CSS**

In `Templates/report.html`, find this line (line 96):

```css
  .exec{font-size:15.5px;line-height:1.7;margin:0 0 14px}
```

Insert these four rules immediately **after** it:

```css
  .exec-headline{font-size:17px;font-weight:700;line-height:1.5;margin:0 0 14px}
  .exec-h{font-size:12px;font-weight:700;text-transform:uppercase;letter-spacing:.08em;
    color:var(--accent);margin:18px 0 6px}
  .exec-list{margin:0 0 14px;padding-left:20px;list-style:disc}
  .exec-list li{font-size:14.5px;line-height:1.65;margin:0 0 5px;color:#cdd6e2}
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `python3 tests/test_scoring.py`
Expected: PASS — both the original `[render_report]` block (plain string "Sample executive summary.") and the new `[render_report with bulleted summary]` block pass; suite ends with `ALL TESTS PASSED`.

- [ ] **Step 6: Commit**

```bash
git add prodwatch/report.py Templates/report.html tests/test_scoring.py
git commit -m "feat: render Execution Summary as headline + bulleted sections

build_prescription_html now parses the markdown-lite summary into a headline,
## section headers, and <ul> bullet groups; plain strings stay backward-compatible.

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

## Task 3: Rewrite the LLM prescription prompt (`prompts.py`)

**Files:**
- Modify: `prodwatch/prompts.py:72-91` (the `executive_summary` field spec inside `PRESCRIBE_SYSTEM`)
- Test: `tests/test_scoring.py` (append a `[PRESCRIBE_SYSTEM]` guard block)

- [ ] **Step 1: Write the failing test**

Append this block to `tests/test_scoring.py` immediately **before** the final `print("\n" + (...))` line:

```python
print("\n[PRESCRIBE_SYSTEM prompt]")
from prodwatch.prompts import PRESCRIBE_SYSTEM   # noqa: E402
check("500" in PRESCRIBE_SYSTEM, "prompt asks for a 500-word summary")
check("## Overview" in PRESCRIBE_SYSTEM and "## Bottom Line" in PRESCRIBE_SYSTEM,
      "prompt names the markdown sections")
check("- " in PRESCRIBE_SYSTEM, "prompt requests bullet format")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 tests/test_scoring.py`
Expected: FAIL — the current prompt has no "500", no "## Overview", etc.

- [ ] **Step 3: Rewrite the field spec**

In `prodwatch/prompts.py`, replace the `executive_summary` entry (the block currently spanning lines 74-81, from `"executive_summary": "<A detailed` through `BOTH a developer and a non-technical stakeholder can follow it.>",`) with exactly this:

```python
  "executive_summary": "<A comprehensive briefing in MARKDOWN, readable by BOTH a developer
     and a non-technical stakeholder, AT LEAST 500 words WHEN the data supports it (do NOT
     pad when data is thin — write only what the payload supports). Format EXACTLY as a
     single headline line first (e.g. 'Caution — Blast 67/100 · NO-GO'), then these sections,
     each a '## ' header followed by concise '- ' bullets:
       ## Overview — overall health: quote the Deployment Blast Score, the verdict, the
          performance score AND the site quality score; note what gated the score and the
          number of issues filed.
       ## Performance — load time, TTFB, page weight, JS size and request count; say which
          are within or over budget.
       ## Quality — the quality rating and the most important quality/hygiene gaps.
       ## Resource Health — Healthy/Sluggish/Toxic/Dead counts; name the worst resources and
          why they hurt real users.
       ## Key Issues — the highest-priority issues by id with their user/business impact.
       ## Business Impact — if load time is elevated, estimate conversion impact using '~1%
          conversion loss per 100ms of added load time' (state it as an approximation).
       ## Bottom Line — the go/no-go rationale in one or two bullets.
     Separate every line with a real line break (\\n). Keep bullets crisp and non-repetitive.
     Never recompute or invent metrics — use only the numbers in the payload.>",
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python3 tests/test_scoring.py`
Expected: PASS — the `[PRESCRIBE_SYSTEM prompt]` checks pass; suite ends with `ALL TESTS PASSED`.

- [ ] **Step 5: Commit**

```bash
git add prodwatch/prompts.py tests/test_scoring.py
git commit -m "feat: prompt prescribe LLM for a 500-word bulleted Execution Summary

executive_summary field now specifies markdown sections (## Overview .. ## Bottom
Line) with - bullets, matching the deterministic builder's shape.

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

## Task 4: Wire the builder + raised cap into `prescribe_node` (`main.py`)

**Files:**
- Modify: `main.py:37` (imports), `main.py:82-88` (`_get_llm`), `main.py:278-311` (`prescribe_node`)

This path uses the LLM, so it is not exercised by the hermetic test suite. Verification is an import smoke-check plus the full suite (proving nothing it imports regressed).

- [ ] **Step 1: Add the import**

In `main.py`, find this line (line 35):

```python
from prodwatch.issues import build_issues, merge_llm_prose
```

Add immediately after it:

```python
from prodwatch.summary import build_summary_blocks, word_count
```

- [ ] **Step 2: Give `_get_llm` a `max_tokens` parameter**

In `main.py`, replace the `_get_llm` signature and its `return` (lines 82 and 88):

```python
def _get_llm(temperature: float = 0.2):
```

becomes

```python
def _get_llm(temperature: float = 0.2, max_tokens: int = 4096):
```

and

```python
    return UiPathChat(model=_MODEL, temperature=temperature, max_tokens=4096)
```

becomes

```python
    return UiPathChat(model=_MODEL, temperature=temperature, max_tokens=max_tokens)
```

- [ ] **Step 3: Rewrite `prescribe_node`**

In `main.py`, replace the entire `prescribe_node` function (currently lines 278-311) with:

```python
def prescribe_node(state: State) -> dict:
    scores = state.scores or {}
    quality = state.quality or {}
    all_issues = build_issues(scores, quality.get("findings"))
    shown = all_issues[:12]
    # Deterministic floor — a full multi-section briefing built from the scored data.
    det_summary = build_summary_blocks(scores, quality, shown)
    summary, reco = "", ""
    try:
        payload = json.dumps({
            "url": scores.get("url"),
            "forensics": scores.get("forensics"),
            "blast": scores.get("blast"),
            "summary": scores.get("summary"),
            "resources": _worst(scores, ("Dead", "Toxic", "Sluggish")),
            "quality": {"score": quality.get("score"), "rating": quality.get("rating"),
                        "summary": quality.get("llm_summary")},
            "issues": [{k: it.get(k) for k in
                        ("id", "type", "severity", "priority", "labels", "affected", "evidence")}
                       for it in shown],
        }, default=str)
        resp = _get_llm(0.3, max_tokens=6000).invoke(
            [SystemMessage(PRESCRIBE_SYSTEM), HumanMessage(payload)])
        obj = _parse_json(getattr(resp, "content", str(resp))) or {}
        summary = str(obj.get("executive_summary", "")).strip()[:6000]
        reco = str(obj.get("release_recommendation", "")).strip()[:300]
        merge_llm_prose(shown, obj.get("issues"))
    except Exception:
        pass  # fall through to the deterministic floor; templated issue prose stays
    # Use the LLM briefing only when it is substantial; otherwise the deterministic floor.
    if word_count(summary) < 150:
        summary = det_summary
    if not reco:
        v = scores.get("blast", {}).get("verdict", "")
        reco = "GO — safe to deploy." if v == "Safe to deploy" else f"NO-GO — {v}."
    return {"issues": shown, "issues_total": len(all_issues),
            "summary": summary, "release_recommendation": reco}
```

(This also enriches the LLM payload with `summary` resource counts and the worst resources, so the LLM can name them — `_worst` is already defined at `main.py:182`.)

- [ ] **Step 4: Smoke-check the module imports and the graph builds**

Run: `python3 -c "import main; print('graph ok:', main.graph is not None)"`
Expected: prints `graph ok: True` with no traceback. (This compiles the LangGraph graph and imports `prodwatch.summary`; it makes no network/LLM call.)

If `ModuleNotFoundError` for `langgraph`/`uipath_langchain` appears, the environment lacks runtime deps — fall back to a syntax check instead: `python3 -c "import ast; ast.parse(open('main.py').read()); print('syntax ok')"`.

- [ ] **Step 5: Run the full test suite**

Run: `python3 tests/test_scoring.py`
Expected: `ALL TESTS PASSED` (all four added blocks + originals).

- [ ] **Step 6: Commit**

```bash
git add main.py
git commit -m "feat: prescribe_node uses deterministic summary floor + 6k char/token cap

Always builds build_summary_blocks() as the floor, raises the LLM summary cap
600->6000, bumps prescribe max_tokens to 6000, and uses the LLM briefing only
when >=150 words. The no-LLM fallback now renders the full multi-section summary.

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

## Task 5: Integration verification (render a real report)

**Files:**
- None modified — produces a throwaway HTML for visual confirmation.

- [ ] **Step 1: Render a deterministic sample report**

Run this one-liner from the repo root (no network, no LLM — uses the toxic fixture path):

```bash
python3 - <<'PY'
from prodwatch.scoring import score
from prodwatch.issues import build_issues
from prodwatch.summary import build_summary_blocks, word_count
from prodwatch.report import render_report
TOXIC = {"ok": True, "url": "https://y", "ttfb_ms": 1500, "doc_load_ms": 6500,
         "total_bytes": 4_000_000, "js_bytes": 1_800_000, "request_count": 4,
         "resources": [
             {"url": "https://y/vendor.js", "type": "script", "status": 200, "ms": 900, "bytes": 1_800_000},
             {"url": "https://y/api/search", "type": "xhr", "status": 200, "ms": 1800, "bytes": 50_000},
             {"url": "https://y/api/legacy", "type": "xhr", "status": 503, "ms": 300, "bytes": 3_000},
             {"url": "https://y/ping", "type": "xhr", "status": 200, "ms": 120, "bytes": 500}]}
sc = score(TOXIC)
iss = build_issues(sc)
q = {"score": 40, "rating": "Poor", "hygiene_score": 55, "llm_score": 25,
     "llm_summary": "Markup is dated and missing modern basics.", "findings": []}
blocks = build_summary_blocks(sc, q, iss)
print("WORD COUNT:", word_count(blocks))
html = render_report(sc, iss, blocks, "NO-GO — Do not release.", "https://y",
                     "2026-06-02 10:00:00", quality=q, issues_total=len(iss))
open("Output/_sample_summary_preview.html", "w", encoding="utf-8").write(html)
print("wrote Output/_sample_summary_preview.html")
PY
```

Expected: prints a `WORD COUNT:` (a couple hundred words on this fixture; real rich pages clear 500) and writes the file.

- [ ] **Step 2: Eyeball the rendered section ④**

Open `Output/_sample_summary_preview.html` in a browser (or the IDE). Confirm section ④ shows: a bold headline line, several uppercase section headers (Overview, Performance, Quality, Resource Health, Key Issues, Business Impact, Bottom Line), bulleted lists under each, and the unchanged GO/NO-GO Release box below.

- [ ] **Step 3: Remove the throwaway preview**

Run: `rm -f Output/_sample_summary_preview.html`
(`Output/` report files are git-ignored, so nothing to commit.)

---

## Self-Review

**1. Spec coverage** — every spec section maps to a task:
- summary.py builder → Task 1. Prompt rewrite → Task 3. main.py cap/floor/max_tokens → Task 4. report.py renderer → Task 2. Template CSS → Task 2. Tests → Tasks 1-4. ✔
- "Both LLM + fallback" → Task 4 selection logic + Task 1 floor. ✔
- "Intro + grouped sections" + bullets → Task 1 (`## ` + `- `) and Task 2 (renderer). ✔
- "≥500 words when data available, no padding" → Task 3 prompt wording + Task 1 sections omitted when empty. ✔
- "No AgentInput/AgentOutput change → no uipath init" → Task 4 keeps `summary` a string. ✔
- "Resource Health consistency between producers" → Task 1 emits it; Task 3 prompt lists it. ✔

**2. Placeholder scan** — no TBD/TODO; every code step has complete code; every command has expected output. ✔

**3. Type consistency** — `build_summary_blocks(scores, quality, issues) -> str` and `word_count(text) -> int` defined in Task 1; called with the same signatures in Tasks 1 (test), 4 (`main.py`), and 5. Renderer `_render_summary_body(summary) -> str` and `build_prescription_html(summary, recommendation) -> str` (signature unchanged) in Task 2. `_get_llm(temperature, max_tokens)` in Task 4 used as `_get_llm(0.3, max_tokens=6000)`. CSS classes `exec-headline`/`exec-h`/`exec-list` emitted by the renderer (Task 2) match the CSS added (Task 2) and the test assertions (Task 2). Markdown markers (`## `, `- `) emitted by Task 1 and Task 3 match the parser in Task 2. ✔
