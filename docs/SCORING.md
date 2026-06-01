# ProdWatch — Scoring Rules

These are the deterministic rules computed in [`Scripts/collector.js`](../Scripts/collector.js).
They are intentionally documented here so scores are **explainable and defensible** —
the AI layer never invents a score; it only writes the narrative/prescription.
If you change a threshold in `collector.js` (the `T` object at the top), update this file.

## ① Live Experience Forensics — Performance Score (0–100)

Each Core Web Vital is mapped to a 0–100 sub-score by linear interpolation between a
"good" and a "poor" threshold (value ≤ good → 100, value ≥ poor → 0):

| Metric | Good (=100) | Poor (=0) | Weight |
|--------|------------:|----------:|-------:|
| LCP (Largest Contentful Paint) | 2500 ms | 4000 ms | 0.35 |
| Load (loadEventEnd) | 3000 ms | 6000 ms | 0.30 |
| FCP (First Contentful Paint) | 1800 ms | 3000 ms | 0.20 |
| TTFB (Time To First Byte) | 800 ms | 1800 ms | 0.15 |

`performanceScore = round(Σ subScore × weight)`

| Score | Rating |
|------:|--------|
| ≥ 80 | Good |
| 50–79 | Needs Work |
| < 50 | Poor |

Thresholds follow Google's Core Web Vitals guidance. Data source: the page's own
`PerformanceNavigationTiming`, `paint`, and `largest-contentful-paint` entries
(with a fallback to the legacy `performance.timing` API).

## ② API Toxicity Analysis — per-request classification

Every `fetch` / `xmlhttprequest` resource captured during page load is classified.
`status` comes from `PerformanceResourceTiming.responseStatus` and may be unavailable
(`null`) for cross-origin responses without a `Timing-Allow-Origin` header — in that
case classification falls back to timing + payload size only.

Checked in order (first match wins):

| Class | Condition |
|-------|-----------|
| **Dead** | HTTP status ≥ 500 |
| **Toxic** | HTTP status 4xx, **or** duration > 1500 ms, **or** payload > 1 MB |
| **Sluggish** | duration ≥ 500 ms, **or** payload ≥ 250 KB |
| **Healthy** | none of the above |

**API Health Score** = `clamp(100 − 20×Dead − 12×Toxic − 4×Sluggish, 0, 100)`
**Failure rate** = `(Toxic + Dead) / total APIs`

## ③ Deployment Blast Score (0–100)

Compares the current run against the stored baseline (`Data/baseline.json`, passed into
the collector as its `input`). Starts at 100 and subtracts penalties for regressions:

| Regression | Penalty | Cap |
|------------|---------|----:|
| Load time slower | `loadDeltaPct` points | 40 |
| Page weight heavier | `payloadDeltaPct × 0.5` points | 25 |
| API failure rate up | `failRateDeltaPoints` | 35 |

`blastScore = clamp(100 − penalties, 0, 100)`

**First run (no baseline):** there is nothing to compare against, so the score is an
absolute estimate — `round(0.6 × performanceScore + 0.4 × apiHealthScore)` — and the
report says the baseline was just established. The next run compares against it.

| Score | Verdict |
|------:|---------|
| ≥ 70 | Safe to deploy |
| 50–69 | Caution |
| < 50 | Do not release |

## Agentic re-check trigger

`criticalFailure = (blastScore < 70) OR (any Dead API) OR (any Toxic API)`

When true, the UiPath workflow re-runs the live capture up to 2 more times to confirm
the result before escalating — eliminating one-off false positives.
