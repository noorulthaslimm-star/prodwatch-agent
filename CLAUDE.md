# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

**ProdWatch** — a UiPath agent (Test-a-Thon submission) that takes one URL and produces an HTML report with
three deterministic analyses (Live Experience Forensics, API Toxicity Analysis, Deployment Blast Score) plus
an opt-in AI "Dev Prescription Engine". Spec: `PostProduction_QA_Agent_Submission.docx`. User-facing docs:
`README.md`. Score definitions: `docs/SCORING.md`.

## Architecture — the one thing to understand

The intelligence is **not** in the UiPath workflow. It is in **[`Scripts/collector.js`](Scripts/collector.js)**,
a single `function(element, input)` that runs *inside the target page* (via the Inject JS Script activity),
reads the browser Performance/Resource Timing APIs, and computes **everything** — metrics, API toxicity
classes, performance score, Deployment Blast Score (vs. the baseline passed in as `input`), and the
pre-rendered HTML report body.

It returns **one string** whose fields are joined by the sentinel `~|PRODWATCH|~` (7 fields, 0-based):
`criticalFailure | blastScore | verdict | deterministicHtml | aiPromptPayload | newBaseline | fullJson`.
This delimited-string contract is deliberate: the UiPath workflow parses it with a plain `String.Split`, so
the project depends on **only** `UiPath.System.Activities` + `UiPath.UIAutomation.Activities` (no JSON package),
which maximizes clone-and-restore compatibility on older Studio. **If you change the field order/count in
collector.js, update the `parts(...)` reads in `Main.xaml` and the split logic to match.**

`Main.xaml` is intentionally thin: resolve paths → read template + baseline → `While` loop (Open Browser →
Inject collector.js → split → set fields → re-run if `criticalFailure` and attempts remain) → assemble report
via `String.Replace` token substitution → write `Output/report_<ts>.html` and `Data/baseline.json`.

## Constraints that shaped the design (don't undo these without reason)

- **Target: UiPath Studio Desktop 2023.4+, Windows-Legacy framework, VisualBasic expressions.** Chosen for
  broad compatibility with an older Studio. `project.json` pins `[23.4.x]` packages.
- **Browser path uses the *classic* Open Browser + Inject JS Script (file-based `ScriptName`)**, not the modern
  "Use Application/Browser" card — it hand-authors far more reliably, and collector.js only touches *native*
  browser APIs (`performance`, `location`), which are reachable even from the extension's isolated world, so
  ExecutionWorld=Page is not required.
- **The AI step is opt-in and degrades gracefully.** Default `aiHtml` is read from `Templates/ai_placeholder.html`;
  wiring a GenAI Content Generation activity (README § Enable the AI layer) needs the user's tenant connection,
  which can't be embedded. The report is fully functional without it.
- **Scores are deterministic and documented** in `docs/SCORING.md`. The LLM never computes a score — keep it that way.

## Verifying changes

There is no UiPath build step runnable here (Studio is Windows-only). Verify the **collector** — the part that
holds the logic — directly:

- **Logic test (no browser):** mock `performance`/`document`/`location` in Node, `eval` the function, split the
  output on `~|PRODWATCH|~`, and assert fields. (The development smoke test exercised healthy, toxic+regression,
  and cross-origin/legacy scenarios and a full template render.)
- **Real browser:** paste the collector body into Chrome DevTools console as
  `(function(el,inp){ /* body */ })(document.body, "")` on a real page and inspect the returned string.
- **XAML sanity:** `xmllint --noout Main.xaml` confirms well-formedness (it won't validate UiPath semantics —
  only Studio does that).

## Gotchas

- `Main.xaml` is hand-authored. The browser activities (Open Browser / Inject JS Script target) and flow-control
  may need a one-time verify/re-indicate when first opened in Studio — expected, documented in README.
- Generated outputs (`Output/report_*.html`, `Output/ai_prompt_latest.json`, `Data/baseline.json`) are
  git-ignored; the committed seed is `Data/baseline.example.json`.
