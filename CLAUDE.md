# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

@AGENTS.md

> `@AGENTS.md` (above) and the `.agent/` files are the **generic UiPath coded-agent / SDK
> reference**. Everything below is **specific to ProdWatch**.

## What this is

ProdWatch is a UiPath coded agent (Python + LangGraph) that takes one **URL** and acts like a
post-production QA engineer: it measures the live page over HTTP, scores it deterministically,
lets an LLM decide whether to re-check, writes a developer-facing prescription, and emits an HTML
report with a GO/NO-GO verdict. Built for the UiPath Test-a-Thon (see `hackathon_requirement.txt`).

## Commands

```bash
python3 tests/test_scoring.py        # the test suite — plain asserts, NO pytest, no network, no LLM
uipath run agent '{"url": "https://www.python.org"}'   # run locally against the tenant LLM gateway
uipath run agent '{"url": "...", "max_attempts": 3}'   # optional re-check cap (default 2)
uipath init                          # regenerate I/O schema after editing AgentInput/AgentOutput
uipath auth                          # browser login; writes .env (UIPATH_* tokens) — prerequisite for run
export PRODWATCH_MODEL=gpt-4o        # override model (default gpt-4o-mini-2024-07-18)
```

There is no build/lint step and no single-test runner — `test_scoring.py` is one script; run the
whole file. `uipath pack` / `uipath publish` build and deploy a `.nupkg` (Community tier can run
locally but cannot deploy).

## Architecture

The defining design decision: **numbers are deterministic, the LLM only plans and writes prose.**
Scores are computed in pure stdlib code so they're reproducible and defensible; the model never
recomputes a score (both system prompts enforce this).

The LangGraph pipeline lives in [main.py](main.py) (`graph = _build()` is the entrypoint that
`langgraph.json` maps as `agent`):

```
START → measure → triage →(conditional)→ measure   (re-check loop)
                          └──────────────→ prescribe → assemble → END
```

- **measure** — calls `measure_page()`, then `score()`; loads any per-host baseline first.
- **triage** — the *only* re-planning step. Spends an LLM call **only** when the run is `critical`
  and re-checks remain; decides `CONFIRM` (loop back to measure) vs `PROCEED`. This is the
  "agentic / re-plans on the fly" behavior the rubric rewards.
- **prescribe** — LLM writes the section ④ HTML fragment (exec summary + P1/P2/P3 fix cards + GO/NO-GO).
- **assemble** — renders the full report and writes `Output/report_<ts>.html`, then saves the new baseline.

Module responsibilities (the deterministic core has zero framework imports, so it's unit-testable
in isolation):

| File | Role |
|------|------|
| [main.py](main.py) | LangGraph nodes/edges, `State`/`AgentInput`/`AgentOutput`, LLM wiring, baseline persistence |
| [prodwatch/measure.py](prodwatch/measure.py) | HTTP-only page+resource probe (no browser, no key) → metrics dict |
| [prodwatch/scoring.py](prodwatch/scoring.py) | deterministic forensics / toxicity / blast score → scores dict |
| [prodwatch/report.py](prodwatch/report.py) | renders `Templates/report.html`, builds sections ①②③ |
| [prodwatch/prompts.py](prodwatch/prompts.py) | `TRIAGE_SYSTEM` + `PRESCRIBE_SYSTEM` |

The data contract between modules is plain dicts: `measure_page() → metrics`, `score(metrics, baseline) → scores`,
`render_report(scores, ai_html, ...) → html`. Section ④ is **not** built in `report.py` — it comes
from the LLM and is injected via the `{{AI}}` token in the template.

## Things that will bite you

- **`docs/SCORING.md` is stale.** It still documents the *legacy* `collector.js` (Core Web Vitals
  LCP/FCP weights). The live Python engine in `scoring.py` is HTTP-only — no browser, so no FCP/LCP —
  and scores performance from TTFB/load/page-weight bands (`BAND_*`, `WEIGHTS` at the top of
  `scoring.py`). Treat **`scoring.py` as the source of truth** for thresholds; the doc references a
  file that no longer drives behavior.
- **Tunable thresholds live at the top of `scoring.py`** (`DUR_TOXIC_MS`, `SIZE_*`, `BAND_*`,
  `*_THRESHOLD`, penalty caps). Change them there; the report's color bands in `report.py` hardcode
  the same 70/50 cutoffs, so keep them aligned.
- **`critical` drives the whole agentic loop:** `blast < 70 OR any Dead OR any Toxic`. If you change
  this in `scoring.py`, the triage node's behavior changes too.
- **LLM steps degrade gracefully on purpose** — every LLM call is wrapped so a failure never blocks
  the report; the deterministic report still renders with a placeholder. Don't "fix" this by letting
  exceptions propagate.
- **Baselines** are per-host JSON under `Output/baselines/` (git-ignored), written best-effort. First
  run has no baseline → blast score is an absolute estimate, not a regression delta.
- **`legacy-studio-desktop/`** is the superseded UiPath Studio Desktop attempt — reference only, not
  part of the running agent. Don't wire new work into it.
- After editing `AgentInput`/`AgentOutput`, run `uipath init` to regenerate `uipath.json` /
  `entry-points.json` / `bindings.json` (these are committed so the package is complete).
