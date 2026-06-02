# Design — JIRA-Ready Issues Grid (⑤) + Report Visual Overhaul

- **Date:** 2026-06-02
- **Status:** Approved design, pending spec review
- **Component:** ProdWatch report (`main.py`, `prodwatch/`, `Templates/report.html`)

## Goal

Add a **JIRA-ready issues grid** as a new section of the HTML report, where each issue
carries everything needed to create a JIRA ticket by hand, and **make the whole report
more visually polished** in the same pass.

### In scope
- New report section **⑤ "JIRA-Ready Issues"** — a grid of structured issues framed in
  JIRA's own vocabulary so each row drops straight into a ticket.
- Each issue maps to JIRA fields: **Summary** (title), **Issue Type** (Bug / Improvement),
  **Priority** (P1/P2/P3), **Severity**, **Labels**, **Description**, **Suggested fix**,
  and **Affected resource + evidence**.
- **Hybrid generation, Claude via the UiPath LLM Gateway:** deterministic code decides
  *which* issues exist and their severity/type/priority/labels/evidence; one LLM call
  (**`anthropic.claude-sonnet-4-6`**) writes each issue's title/description/suggested-fix;
  deterministic templates are the fallback.
- **Consolidate ④:** ④ becomes *Executive Summary + Release Decision* only; ⑤ carries
  per-issue detail (removes the old P1/P2/P3 fix-card redundancy).
- A visual refresh of the report (typography, spacing, hero, cards, badges, the grid).

### Out of scope (explicit non-goals)
- No live JIRA integration (no connector, no API token, no issue creation).
- No CSV export, no new structured output field. The grid lives **only in `report_html`**.
- No change to `AgentInput`/`AgentOutput` → **no `uipath init`** → the `filesIncluded`
  packaging fix and the existing output contract stay intact.

## Decisions (from brainstorming)
1. JIRA-ready output only — manual ticket creation.
2. All seven fields per issue (above).
3. Delivery: grid in the HTML report only.
4. Generation: hybrid (deterministic structure + LLM prose + deterministic fallback).
5. ④ consolidated (my call, to keep the visual result clean and non-redundant).
6. **Explicit JIRA framing** — section titled "JIRA-Ready Issues", JIRA field labels
   (Summary / Issue Type / Priority / Labels / Description) and issue types.
7. **LLM model upgraded to Claude Sonnet 4.6**, agent-wide (triage + prescribe/issues),
   via `UiPathChat(model="anthropic.claude-sonnet-4-6")` — UiPath LLM Gateway, **no API
   key**, replacing `gpt-4o-mini`. The `PRODWATCH_MODEL` env override stays; only the
   baked-in default in `main.py` changes (robust for cloud, where `.env` may not
   propagate). Opus 4.7 (`anthropic.claude-opus-4-7`) is the swap-in if max quality is
   wanted.

## Architecture & components

### 1. `prodwatch/issues.py` (new, pure stdlib — unit-testable like `scoring.py`)
`build_issues(scores: dict) -> list[dict]` turns the already-computed `scores` into a
deterministic, worst-first issue list (capped at ~12, with an explicit "+N more" note —
no silent truncation).

Each issue dict:
```
id            stable id, e.g. "PW-1"          (matches LLM enrichment back)
type          "Bug" | "Improvement"
severity      "Critical" | "High" | "Medium" | "Low"
priority      "P1" | "P2" | "P3"
labels        list[str]                        e.g. ["reliability","api"]
affected      {resource, status, ms, bytes}
evidence      short string, e.g. "503 · 320ms"
cause         internal key for template lookup
title         templated fallback
description   templated fallback
suggested_fix templated fallback
```

Deterministic mapping (first match wins, per finding):

| Finding (from `scores`) | type | severity | priority | labels |
|---|---|---|---|---|
| Dead resource (5xx / network) | Bug | Critical | P1 | reliability, <restype> |
| Toxic 4xx | Bug | High | P1 | reliability, <restype> |
| Toxic slow (>1.5 s) | Bug | High | P1 | performance, latency |
| Toxic oversized (>1 MB) | Bug | High | P1 | performance, payload |
| Blast = "Do not release" / critical regression | Bug | Critical | P1 | release, regression |
| Sluggish latency (≥500 ms) | Improvement | Medium | P2 | performance, latency |
| Sluggish payload (≥250 KB) | Improvement | Medium | P2 | performance, payload |
| Heavy page weight / high load (forensics) | Improvement | Medium/Low | P2/P3 | performance, payload |

`cause` keys a curated template table providing the fallback `title`/`description`/
`suggested_fix` (e.g. `server_error`, `client_error`, `slow`, `oversized`,
`regression_load`, `heavy_page`, `sluggish`). Templates reference the measured numbers so
the fallback is still specific and defensible.

### 2. `prodwatch/prompts.py`
Replace `PRESCRIBE_SYSTEM` with a structured prompt that receives the deterministic
skeleton (ids + cause + affected + evidence + type/severity) and returns **strict JSON**:
```json
{
  "executive_summary": "...",
  "release_recommendation": "GO|NO-GO — one line",
  "issues": [{"id": "PW-1", "title": "...", "description": "...", "suggested_fix": "..."}]
}
```
The prompt states that severity/type/priority/labels are authoritative and must not be
changed — the LLM writes prose only.

### 3. `main.py` — `prescribe_node`
```
skeleton = build_issues(scores)
resp_json = LLM(PRESCRIBE_SYSTEM, {scores summary + skeleton})   # one call
issues = merge(skeleton, resp_json["issues"])   # match by id; per-issue template fallback
summary = resp_json["executive_summary"]        # → State.summary (first ~280 chars)
recommendation = resp_json["release_recommendation"]
```
On any LLM/JSON failure: `issues = skeleton` (templated prose), `summary`/`recommendation`
from a deterministic fallback built off `blast`. `summary` keeps populating the **existing
`AgentOutput.summary`** field as today; `issues` and `recommendation` are **new `State`-only
fields** (rendered into `report_html`, not added to Output).

### 4. `prodwatch/report.py`
- `build_prescription_html(summary, recommendation, blast)` → section ④ body.
- `build_issues_html(issues)` → section ⑤ grid (one styled card per issue: priority+
  severity accent, type badge, title, affected+evidence in monospace, description,
  suggested-fix callout, label chips). Healthy/no-issues → a "Nothing to file — safe to
  ship" state.
- `render_report(scores, issues, summary, recommendation, url, generated_at)` fills the
  template, including the new `{{ISSUES}}` token.

### 5. `Templates/report.html` — visual overhaul (self-contained inline CSS)
Builds on the existing dark theme/CSS variables. Improvements:
- **Hero header:** prominent blast-score dial/chip + verdict pill + a one-line summary
  stat strip (perf score, resource health, request count).
- **Section headers:** the ①–⑤ numerals as styled chips; consistent spacing scale.
- **Forensics cards:** refined responsive grid, clearer color coding.
- **Toxicity table:** sticky header, zebra rows, the existing colored badges kept.
- **Issues grid (⑤):** card layout with a left color accent by priority, type badge,
  label chips, monospace evidence, suggested-fix in a subtle code/callout box.
- Polished typography/weights, rounded corners, light shadows; **print-friendly** and
  responsive; remains a single standalone file (no external assets — required for the
  job-attachment download).
- New tokens: `{{ISSUES}}`; ④ heading text updated; `{{AI}}` replaced by report.py-built
  prescription HTML (or reused as the ④ body slot).

## Data flow
```
score → build_issues(scores)                       # deterministic skeleton (always valid)
prescribe_node: issues = merge(skeleton, LLM_json) # by id; per-issue fallback
assemble_node → render_report(..., issues, summary, recommendation)
              → report_html (sections ①②③④⑤)  → attachment + output
```

## Error handling (matches existing "never block the run" pattern)
- LLM call or JSON parse fails entirely → all issues use templated prose; ④ uses
  deterministic summary/recommendation. Grid still renders.
- LLM returns partial / unknown / missing ids → matched issues get LLM prose; the rest
  fall back. Extra ids ignored.
- No issues (healthy) → ⑤ shows the safe-to-ship empty state.

## Testing (deterministic, no network/LLM — extends `tests/test_scoring.py` style)
- `build_issues(TOXIC)` → ≥1 Critical Bug (Dead) + ≥2 P1 Bugs (Toxic), worst-first, each
  with affected/evidence/labels populated.
- `build_issues(HEALTHY)` → empty (or only low-priority improvements).
- `merge`: unknown id → template fallback retained; known id → LLM prose applied.
- `render_report` output contains section ⑤, the priority/type badges, and no leftover
  `{{...}}` tokens.

## Files touched
- `prodwatch/issues.py` (new)
- `prodwatch/prompts.py` (rewrite prescribe prompt → structured JSON; JIRA wording)
- `prodwatch/report.py` (⑤ builder, ④ builder, render signature)
- `main.py` (`prescribe_node` structured flow + fallback; pass issues to render;
  switch `_MODEL` default to `anthropic.claude-sonnet-4-6`)
- `Templates/report.html` (visual overhaul + `{{ISSUES}}` token)
- `tests/test_scoring.py` or new `tests/test_issues.py` (issue tests)
- `docs/SCORING.md` optional note that issues derive from the same thresholds

## Verification note (model)
`anthropic.claude-sonnet-4-6` was confirmed available on the tenant via `uipath list-models`.
Because it runs through the UiPath LLM Gateway, no Anthropic key is required; existing
graceful fallbacks already cover any LLM error, so a model that a tenant doesn't expose
would degrade to the deterministic templates rather than crash.
