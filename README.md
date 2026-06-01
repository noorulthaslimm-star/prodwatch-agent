# ProdWatch — Post-Production Intelligent QA Agent

A UiPath agent that takes **one URL** and investigates a live web page like a senior engineer —
returning a single, self-contained HTML report in under a minute. Built for the UiPath Test-a-Thon.

It introduces three ideas, all computed from the page's own browser timing data:

- **① Live Experience Forensics** — load, TTFB, FCP, LCP, DOM-ready, page weight, JS bytes, load timeline.
- **② API Toxicity Analysis** — every `fetch`/XHR classified **Healthy / Sluggish / Toxic / Dead**, ranked worst-first.
- **③ Deployment Blast Score (0–100)** — current run vs. a stored baseline → **Safe / Caution / Do not release**.
- **④ Dev Prescription Engine** — an LLM turns the metrics into copy-paste developer fix-cards *(opt-in, see below)*.

The numeric scores/classifications are **deterministic** (see [docs/SCORING.md](docs/SCORING.md)); the AI only writes the narrative.

---

## How it works

```
in_TargetUrl ─▶ Open Browser (Chrome) ─▶ Inject collector.js (reads window.performance)
            ─▶ collector returns one delimited string with metrics + scores + report HTML
            ─▶ workflow splits it (no JSON package needed)
            ─▶ agentic re-check: if a Dead/Toxic API or low Blast Score is found, re-run to confirm
            ─▶ assemble report.html  ──▶  Output/report_<timestamp>.html
            ─▶ persist this run        ──▶  Data/baseline.json   (next run compares against it)
```

All the analysis logic lives in [`Scripts/collector.js`](Scripts/collector.js), which runs *inside the page*
via the Inject JS Script activity. The UiPath workflow ([`Main.xaml`](Main.xaml)) just orchestrates browser →
JS → file output, so it stays small and easy to follow.

---

## Run it (clone into Studio)

> Built and pinned for **UiPath Studio Desktop 2023.4+ (Windows-Legacy, VisualBasic)**. The browser
> activities require the **UiPath Chrome extension** (Studio → Tools → UiPath Extensions → Chrome).

1. **Clone:** Studio Home → **Source control → Clone Repository** → paste this repo's URL. `project.json` is
   at the repo root, so Studio opens the project directly.
2. **Restore packages:** Studio restores `UiPath.System.Activities` + `UiPath.UIAutomation.Activities` on open.
   If it shows a version prompt, click **Resolve/Update** (any near version is fine).
3. **First-open touch-up (one time):** open `Main.xaml`. If the **Inject collector.js** activity (inside
   *Open Browser*) shows a missing-target warning, click **Indicate target** and pick the page `<body>` —
   any page works, e.g. open `https://example.com` and click its background. This is the only manual binding.
4. **Run:** press **Debug File** (or Run). Enter the input argument **`in_TargetUrl`** = the URL to test
   (default `https://example.com`). Optional: `in_MaxAttempts` (default `3`, the agentic re-check cap).
5. **Read the report:** open the newest file in **`Output/report_*.html`**.

### Want a Blast Score comparison on the very first run?
The Blast Score needs a baseline. To demo a regression immediately, seed one before your first run:

```
copy Data\baseline.example.json Data\baseline.json
```

Otherwise run #1 establishes the baseline (the report says so) and run #2 onward compares against it.

---

## Enable the AI layer (④ Dev Prescription Engine)

By default the report's section ④ shows a placeholder — everything else is fully functional. To generate
real AI fix-cards using your **UiPath GenAI credits (no API key)**:

1. **One-time connection (~30s, no admin):** in the cloud portal → **Orchestrator → (your folder) →
   Connections → Add connection → "UiPath GenAI Activities" → Connect**.
2. In `Main.xaml`, open the **"AI Dev Prescription"** sequence. Drag in a **Content Generation** activity.
3. Set its **System Prompt** to the text in [`Scripts/ai_system_prompt.txt`](Scripts/ai_system_prompt.txt),
   its **Prompt** to the `aiPromptPayload` variable (also written each run to `Output/ai_prompt_latest.json`),
   and choose a model (e.g. Anthropic Claude / GPT-4o).
4. **Assign** the activity's *Top Generated Text* output to the **`aiHtml`** variable (this replaces the
   placeholder that `Main.xaml` reads from `Templates/ai_placeholder.html`).

The system prompt instructs the model to return an **HTML fragment** that drops straight into the report.

**No GenAI activity in your Studio?** Then either update Studio to 2023.10+, or use a plain **HTTP Request**
to an LLM instead: POST `https://api.anthropic.com/v1/messages` with headers `x-api-key` (an Anthropic key
from console.anthropic.com, stored as an Orchestrator Asset — never hardcoded) and `anthropic-version: 2023-06-01`;
parse the response text into `aiHtml`.

---

## Outputs

| Path | What |
|------|------|
| `Output/report_<timestamp>.html` | The full self-contained report (open in any browser). |
| `Output/ai_prompt_latest.json` | The exact payload to feed the AI step. |
| `Data/baseline.json` | The current run, persisted as the next run's baseline. |

(Generated files are git-ignored; `Data/baseline.example.json` is the committed seed.)

## Repo layout

```
Main.xaml                  the workflow
project.json               UiPath project manifest (Windows-Legacy / VB)
Scripts/collector.js       the forensics + scoring + report-HTML engine (runs in-page)
Scripts/ai_system_prompt.txt   instructions for the AI fix-card step
Templates/report.html      report shell (token placeholders)
Templates/ai_placeholder.html  default section ④ until AI is wired
Data/baseline.example.json seed baseline
docs/SCORING.md            exact thresholds for every score
```

## Troubleshooting

- **"Dependencies could not be resolved"** → let Studio update to the nearest available package versions.
- **Inject JS Script returns empty / errors** → make sure the UiPath Chrome extension is installed and
  enabled, and that the activity's target is the page `<body>` (step 3 above). On very old Studio (<2023),
  open the Inject JS Script properties and paste the contents of `Scripts/collector.js` into the inline
  Code field if `ScriptName` (file path) isn't supported.
- **Report opens but section ④ is a placeholder** → that's expected until you wire the AI step (above).
- **Cross-origin APIs show `n/a` status/size** → the browser masks these without a `Timing-Allow-Origin`
  header; ProdWatch reports them honestly and classifies on timing only.
