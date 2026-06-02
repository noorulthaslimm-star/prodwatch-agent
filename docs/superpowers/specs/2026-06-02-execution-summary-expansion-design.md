# Execution Summary Expansion — Design Spec

**Date:** 2026-06-02
**Topic:** Expand the report's section ④ "Executive Summary" into a comprehensive, bulleted, multi-section briefing (≥500 words when data supports it), on **both** the LLM path and the deterministic fallback.

## Problem

Section ④ ("Executive Summary & Release Decision") is too brief:

- **LLM path** ([main.py:297](../../../main.py)) hard-caps the LLM summary at `[:600]` chars (~100 words), and [PRESCRIBE_SYSTEM](../../../prodwatch/prompts.py) only asks for "2-3 short paragraphs."
- **Deterministic fallback** ([main.py:303-306](../../../main.py)) emits a single line, e.g.
  `Caution — blast 67/100 (performance 92, quality 57). 7 issue(s) to file.`
  This fallback fires whenever the LLM is unavailable/errors — it is what the currently-open report (`Output/report_20260602_042640.html`) shows.
- The renderer ([report.py `build_prescription_html`](../../../prodwatch/report.py)) splits on `\n+` and HTML-escapes each paragraph, so bullet markup can't render as bullets.

## Goals

- Section ④ reads as a thorough briefing: key actions, findings, outcomes, observations, business impact — without reading the whole report.
- **≥500 words when sufficient context/data is available**; shrink honestly (no padding) when data is thin.
- **Bullet-point format**, organized as a headline + grouped sections.
- Applies to **both** the LLM-generated summary and the deterministic fallback.
- Numbers stay deterministic; only prose lengthens (preserves the project's core invariant).

## Non-goals

- No change to scoring, measurement, issues, or the GO/NO-GO `.reco` box.
- No change to `AgentInput`/`AgentOutput` (so no `uipath init` needed).
- No browser-render metrics or new data sources.

## Chosen approach — Markdown-lite string, two producers, one renderer

The summary stays a **single string** in a lightweight convention emitted by both producers:

- First plain line → **headline**
- `## Section Heading` → section header
- `- bullet` (also `•` / `*`) → list item under the current section
- Other plain lines → paragraphs

The renderer parses this into `.exec-headline` + `<h4 class="exec-h">` + `<ul class="exec-list"><li>`. A plain string with no markers (e.g. the test input) renders as one paragraph — **backward compatible**.

Rejected alternatives:
- **Structured JSON object** for the summary: cleaner data model but breaks `render_report`'s signature + the existing test, adds state plumbing, and is heavier than needed for prose.
- **Just raise the cap + lengthen the prompt:** no bullets, no grouped sections, and leaves the fallback one-liner (the open report) untouched.

## Components & changes

### 1. NEW `prodwatch/summary.py` — deterministic block builder
`build_summary_blocks(scores: dict, quality: dict, issues: list) -> str`
Pure stdlib, no framework imports, unit-testable. Returns the markdown-lite string. Sections (each **omitted when its data is absent**):

- **Headline:** `{verdict} — Blast {score}/100 · {GO|NO-GO}`
- **## Overview:** performance + quality scores/ratings, blast score + what gated it (`blast.gated_by`), issue count + worst severity, baseline status (`blast.has_baseline`).
- **## Performance:** load_ms, ttfb_ms, total_bytes, js_bytes, request_count — each a bullet flagged within/over budget against `scoring.BAND_LOAD/BAND_TTFB/BAND_WEIGHT` and the request/JS heuristics already in `report.py`.
- **## Quality:** rating, hygiene vs LLM score (`quality.hygiene_score`/`llm_score`), top failing hygiene signals (from `quality.findings` titles), `quality.llm_summary` if present.
- **## Resource Health:** Healthy/Sluggish/Toxic/Dead counts + `summary.health_score`; worst-named Dead/Toxic resources with evidence.
- **## Key Issues:** top 3–5 issues — `id · priority · title · affected.resource · evidence`.
- **## Business Impact:** conversion heuristic (~1% conversion loss per 100 ms over a ~1000 ms baseline), stated as an approximation; only when load is elevated.
- **## Bottom Line:** verdict + release recommendation.

Helper: a small word-count utility used by the prescribe node's "substantial?" check and by tests.

### 2. `prodwatch/prompts.py` — rewrite `PRESCRIBE_SYSTEM`
Change the `executive_summary` field spec from "2-3 short paragraphs" to: a comprehensive briefing of **at least ~500 words when the data supports it**, emitted as markdown — a leading headline line, then `## Overview`, `## Performance`, `## Quality`, `## Resource Health`, `## Key Issues`, `## Business Impact`, `## Bottom Line` with `- ` bullets (same section vocabulary the deterministic builder uses, so both producers stay consistent). Must quote blast/verdict/performance/quality, name the worst resources/issues, apply the conversion heuristic (as an approximation), give the go/no-go rationale, stay concise and non-repetitive, readable by both a developer and a non-technical stakeholder, and **must not pad** when data is thin. The `release_recommendation` and `issues` fields are unchanged.

### 3. `main.py` — `prescribe_node`
- Raise the cap `[:600]` → `[:6000]`.
- Always compute `det = build_summary_blocks(scores, quality, shown)` as a guaranteed floor.
- Use the LLM summary when present **and substantial** (≥ ~150 words / non-trivial section count); otherwise use `det`. → the fallback path now also renders the full multi-section summary.
- Bump the prescribe LLM call `max_tokens` 4096 → 6000 so ≥500 words + up to 12 issue prose blocks aren't truncated. (Scope this to the prescribe call; leave triage/audit as-is, or raise the shared default — implementation detail for the plan.)
- `AgentOutput.summary` stays the markdown-lite **string**. No I/O schema change.

### 4. `prodwatch/report.py` — rewrite `build_prescription_html(summary, recommendation)`
Parse the markdown-lite string into HTML, all text escaped via `_esc`:
- first plain line → `<p class="exec-headline">`
- `## x` → `<h4 class="exec-h">`
- `- `/`•`/`*` lines → `<li>` grouped into `<ul class="exec-list">`
- other plain lines → `<p class="exec">`
Degrade gracefully on malformed/empty input (current "No summary available." behavior preserved). The `.reco` GO/NO-GO box rendering is unchanged. Signature stays `(summary: str, recommendation: str)` so `render_report` and the test are unaffected.

### 5. `Templates/report.html` — CSS
Add `.exec-headline` (bold lead line), `.exec-h` (section header — small, uppercase/accent, spaced), `.exec-list` + `.exec-list li` (compact bulleted list). Keep existing `.exec` and `.reco*` rules.

### 6. `tests/test_scoring.py` — extend (no network, no LLM)
- Keep the existing plain-string `render_report(...)` assertions (must still pass — backward-compat check).
- Add: `build_summary_blocks(score(TOXIC), {...}, build_issues(...))` returns `## ` section headers and `- ` bullets, and clears a word-count floor on the data-rich toxic fixture.
- Add: `render_report` with that markdown-lite summary emits `exec-h` and `<li>` (bullets render), and no leftover `{{` tokens.

## Data flow

```
measure → score()/assess()/build_issues()        (deterministic numbers + issues)
        → build_summary_blocks() [floor]  +  optional LLM enrichment (prescribe)
        → markdown-lite summary string
        → build_prescription_html() parses → headed bullet HTML in section ④
```

## Risks / mitigations

- **Malformed LLM markdown** → renderer is lenient (unknown lines become paragraphs; no crash).
- **Thin-data pages** → sections with no data are omitted; word count drops without padding (matches "if sufficient context is available").
- **Token truncation** of LLM output → `max_tokens` bumped for the prescribe call; the deterministic floor guarantees a complete summary regardless.
- **Test regression** → renderer signature unchanged; plain-string path explicitly retained and asserted.

## Verification

`python3 tests/test_scoring.py` passes (extended). Optionally, eyeball a rendered `Output/report_*.html` to confirm headed bullet groups and the headline render correctly.
