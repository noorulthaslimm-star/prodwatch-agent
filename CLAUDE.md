# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

**ProdWatch** — a UiPath **coded agent** (Python + LangGraph) for the UiPath Test-a-Thon. Given a URL it
measures the live page, scores it deterministically, and uses an LLM to plan re-checks and write a developer
prescription + GO/NO-GO. Spec: `PostProduction_QA_Agent_Submission.docx`. Rubric: `hackathon_requirement.txt`.
User guide: `README.md`. Score definitions: `docs/SCORING.md`.

> **History (important context):** this started as a UiPath Studio *Desktop* workflow (browser + Inject JS Script).
> That approach can't run as a cloud Solution/Agent — which the hackathon requires — so it was re-architected into
> this cloud-native coded agent. The old version is archived under `legacy-studio-desktop/` (superseded; don't build on it).

## Architecture — where things live

- **`main.py`** — the LangGraph agent. Compiled `graph` is the entrypoint (`langgraph.json` → `main:graph`).
  Nodes: `measure → triage → (conditional re-measure) → prescribe → assemble`. Input/output are Pydantic
  models (`AgentInput{url, max_attempts}` / `AgentOutput{blast_score, verdict, critical, ...}`); `State` holds
  the working fields. LLM is reached via `uipath_langchain.chat.UiPathChat` (tenant LLM Gateway — **no API key**),
  instantiated lazily in `_get_llm()`.
- **`prodwatch/`** — framework-free core (imports only stdlib + `requests`), so it's unit-testable without UiPath:
  - `measure.py` — the measurement *tool*: HTTP-only probe of the page + its real sub-resources. **Only captures
    actual loaded assets** (`<script src>`, `<img src>`, stylesheet/icon `<link>`, fetch/API hints) — never `<a href>`.
  - `scoring.py` — deterministic forensics / toxicity classification / blast score. **Single source of truth for
    thresholds** (the `T`-style constants at top); keep `docs/SCORING.md` in sync.
  - `report.py` — renders `Templates/report.html` (token replacement) from a scores dict.
  - `prompts.py` — `TRIAGE_SYSTEM` (re-check decision) and `PRESCRIBE_SYSTEM` (returns an HTML fragment).

**Design rule:** numbers are deterministic (scoring.py); the LLM only *plans re-checks* and *writes prose*. Don't
move scoring into the LLM — reproducibility is the point. The agentic re-plan = the `triage` LLM deciding `CONFIRM`
(re-measure) vs `PROCEED`, routed by `route_after_triage`.

## Build / run / test

No build step runnable headless here (the agent needs the `uipath` runtime + tenant auth). Verify the parts that hold logic:

```bash
python3 tests/test_scoring.py        # deterministic scoring + report render (no network, no LLM)
python3 -m py_compile main.py prodwatch/*.py   # syntax check (won't resolve uipath/langgraph imports)
```

Full run (user's machine, deps installed): `uipath auth` → `uipath init` → `uipath run agent '{"url":"..."}'`.
`measure.py` + `scoring.py` can be exercised live against any URL with just `requests` (see the smoke test in history).

## Gotchas

- `prodwatch/*` must stay import-clean (no `uipath`/`langgraph`/`langchain` imports) so tests run without the SDK.
  All heavy imports live in `main.py`.
- The 7-field delimited contract from the old `collector.js` is gone — the agent passes Python dicts internally now.
- LLM nodes are wrapped in try/except: a failed call never blocks the report (falls back to a placeholder fragment).
- Generated output (`Output/report_*.html`, `Output/baselines/`, `.env`, `*.nupkg`) is git-ignored.
- Measurement is HTTP-only (no headless browser) → no FCP/LCP; forensics use load/TTFB/weight. Swappable for the
  PageSpeed/Lighthouse API later for richer metrics (would change only `measure.py` + a few score bands).
