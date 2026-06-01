# ProdWatch — Post-Production Intelligent QA Agent

A **UiPath coded agent** (Python + LangGraph) that takes one **URL** and autonomously
investigates the live page like a senior QA engineer — then writes a developer-ready
report and a GO/NO-GO release decision. Built for the UiPath Test-a-Thon.

It runs on UiPath's runtime, reasons with your tenant's LLM (via the **LLM Gateway — no
API key**), and is **agentic by architecture**: it plans, calls a measurement tool,
**re-plans on the fly** to confirm critical findings, and prescribes fixes.

```
input {url}
  ──▶ measure   (self-contained HTTP probe tool: timing / size / status of the page + its resources)
  ──▶ score     (deterministic: Live Experience Forensics · API/Resource Toxicity · Deployment Blast Score)
  ──▶ 🧠 triage  (LLM decides: re-measure to CONFIRM a critical finding, or proceed?)  ← re-plans on the fly
  ──▶ 🧠 prescribe (LLM: executive summary · P1/P2/P3 fix-cards · GO/NO-GO)
  ──▶ assemble  (HTML report)
  ──▶ output {blast_score, verdict, critical, performance_score, summary, report_html, report_path}
```

The **numbers stay deterministic** (`prodwatch/scoring.py`, documented in [docs/SCORING.md](docs/SCORING.md));
the **LLM only plans re-checks and writes prose** — so scores are reproducible and defensible.
See a rendered example: [docs/sample_report.html](docs/sample_report.html).

## The three concepts (computed in code)

- **① Live Experience Forensics** — load, TTFB, page weight, JS bytes, request count, and a 0–100 performance score.
- **② API / Resource Toxicity Analysis** — every probed request classified **Healthy / Sluggish / Toxic / Dead** (by time, size, status).
- **③ Deployment Blast Score (0–100)** — current run vs. a stored baseline → **Safe / Caution / Do not release**.
- **④ Dev Prescription Engine** — the LLM turns the above into copy-paste fix cards + a release recommendation.

## Run it (from your Mac — no Windows, no Studio)

Prerequisites: **Python ≥ 3.11**. Use a fresh virtualenv so deps stay isolated:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install uipath-langchain requests        # brings langgraph + the `uipath` CLI

uipath auth                                   # opens a browser; log into your tenant (writes .env)
uipath init                                   # introspects the agent's input/output schema

# Run the agent locally (executes here, calls your tenant's LLM gateway — no extra key):
uipath run agent '{"url": "https://www.python.org"}'
```

The agent prints structured output and writes the report to **`Output/report_<timestamp>.html`** — open it in a browser.

Optional inputs: `{"url": "...", "max_attempts": 3}` (re-check cap). Model override: `export PRODWATCH_MODEL=gpt-4o`
(default `gpt-4o-mini-2024-07-18`; pick a model your tenant exposes under AI Trust Layer).

### Deploy to the cloud (optional)

```bash
uipath pack                                   # builds a .nupkg
uipath publish                                # uploads to Orchestrator; run as a job or orchestrate in Maestro
```

> **Licensing note:** Free/Community tiers can **design and run locally** (`uipath run`) but **cannot deploy to
> production**. For a hackathon demo, `uipath run` against your tenant's LLM is enough to show it working end-to-end.

## How it maps to the rubric

- **Agentic (25%):** explicit plan→measure→reason→**re-plan**→prescribe loop; the LLM decides whether to re-measure to kill false positives.
- **Technical / reusable (20%):** cloud-native coded agent, no brittle selectors, single URL parameter, deterministic + documented scoring, packaged as a NuPkg.
- **Completeness (15%):** working agent, tests, scoring spec, sample report, this guide; deployable via `uipath pack`/`publish`.

## Repo layout

```
main.py                  the LangGraph agent (compiled `graph` is the entrypoint)
langgraph.json           maps "agent" -> main:graph
pyproject.toml           deps (uipath-langchain, requests, pydantic)
prodwatch/
  measure.py             self-contained page measurement tool (HTTP only, no key)
  scoring.py             deterministic forensics / toxicity / blast score
  report.py              HTML report renderer (reuses Templates/report.html)
  prompts.py             triage + prescription system prompts
Templates/report.html    report shell (token placeholders)
docs/SCORING.md          exact thresholds; docs/sample_report.html  rendered example
tests/test_scoring.py    deterministic tests (python3 tests/test_scoring.py)
Output/                  generated reports + per-host baselines (git-ignored)
legacy-studio-desktop/   the earlier Studio Desktop attempt (superseded; kept for reference)
```

## Test

```bash
python3 tests/test_scoring.py     # deterministic scoring + report rendering (no network/LLM)
```

## Notes & honesty

- Measurement is **HTTP-only** (no headless browser), so there are no render metrics (FCP/LCP); forensics use
  load/TTFB/weight. It's the minimal-but-works data source — swappable for the PageSpeed/Lighthouse API later for
  richer numbers. "Toxicity" is classified over the page's real sub-resources (scripts, styles, images, API-looking endpoints).
- The LLM steps degrade gracefully: if a call fails, the deterministic report still renders with a clear placeholder.
