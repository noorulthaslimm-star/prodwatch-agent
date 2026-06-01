/*
 * ProdWatch — collector.js
 * ------------------------------------------------------------------
 * The "brain" of the Post-Production Intelligent QA Agent.
 *
 * This runs INSIDE the target page via UiPath's "Inject JS Script" activity
 * (set ExecutionWorld = Page so it can read window.performance).
 *
 * UiPath contract:
 *   - Must be a single anonymous function: function(element, input){ ... }
 *   - `element` = the DOM element the activity targets (unused here).
 *   - `input`   = the previous run's baseline as a JSON string (or "" / null on the first run).
 *   - Must RETURN a single string. We return one JSON string.
 *
 * It computes EVERYTHING deterministically (Live Experience Forensics,
 * API Toxicity Analysis, Deployment Blast Score) and also pre-renders the
 * HTML fragments for the report, so the UiPath workflow stays thin.
 * Thresholds are documented in docs/SCORING.md — keep the two in sync.
 *
 * It is also directly pasteable into a Chrome DevTools console for testing:
 *   (function(element,input){ ...paste body... })(document.body, "")
 */
function (element, input) {
  "use strict";

  var COLLECTOR_VERSION = "1.0.0";
  var SEP = "~|PRODWATCH|~"; // field separator for the returned string (content never contains this)

  // ---- Tunable thresholds (mirror docs/SCORING.md) ----------------------
  var T = {
    // API toxicity (per request)
    api: {
      durToxicMs: 1500,
      durSluggishMs: 500,
      sizeToxicBytes: 1048576,   // 1 MB
      sizeSluggishBytes: 256000  // 250 KB
    },
    // Core Web Vitals bands [good, poor] in ms
    cwv: {
      lcp:  [2500, 4000],
      fcp:  [1800, 3000],
      ttfb: [800, 1800],
      load: [3000, 6000]
    },
    // Performance score weights (must sum to 1)
    weights: { lcp: 0.35, load: 0.30, fcp: 0.20, ttfb: 0.15 },
    // Deployment Blast Score
    blast: {
      safeThreshold: 70,        // below this => agentic re-check + "do not release"
      cautionThreshold: 50,
      maxLoadPenalty: 40,
      maxPayloadPenalty: 25,
      maxApiFailPenalty: 35
    }
  };

  // ---- Helpers ----------------------------------------------------------
  function num(v) { return (typeof v === "number" && isFinite(v)) ? v : 0; }
  function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)); }
  function round(v) { return Math.round(num(v)); }

  function fmtMs(v) { return round(v).toLocaleString() + " ms"; }
  function fmtBytes(b) {
    b = num(b);
    if (b >= 1048576) return (b / 1048576).toFixed(2) + " MB";
    if (b >= 1024) return (b / 1024).toFixed(1) + " KB";
    return b + " B";
  }
  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }
  function shortUrl(u) {
    try {
      var a = document.createElement("a");
      a.href = u;
      var p = a.pathname || "/";
      if (p.length > 48) p = p.slice(0, 45) + "...";
      return (a.host || "") + p + (a.search ? "?…" : "");
    } catch (e) { return String(u).slice(0, 60); }
  }

  // Maps a metric value to 0..100 (good threshold => 100, poor => 0, linear between).
  function scoreMetric(value, band) {
    var good = band[0], poor = band[1];
    if (value <= good) return 100;
    if (value >= poor) return 0;
    return Math.round(100 * (poor - value) / (poor - good));
  }

  try {
    // ===== 1. PARSE BASELINE (from prior run) ============================
    var baseline = null;
    try {
      if (input && String(input).trim() && String(input).trim() !== "null") {
        baseline = JSON.parse(input);
      }
    } catch (e) { baseline = null; }

    // ===== 2. NAVIGATION + PAINT + LCP TIMING ===========================
    var nav = null;
    try { nav = performance.getEntriesByType("navigation")[0] || null; } catch (e) {}

    var t = performance.timing || {};  // legacy fallback
    function navOr(field, legacyStart, legacyEnd) {
      if (nav && isFinite(nav[field])) return nav[field];
      // legacy timing is absolute epoch ms; convert to relative
      if (t[legacyEnd] && t[legacyStart]) return t[legacyEnd] - t[legacyStart];
      return 0;
    }

    var navStart = nav ? 0 : num(t.navigationStart);
    var loadMs = nav ? num(nav.loadEventEnd) : (num(t.loadEventEnd) - navStart);
    var ttfbMs = nav ? num(nav.responseStart) : (num(t.responseStart) - navStart);
    var domReadyMs = nav ? num(nav.domContentLoadedEventEnd) : (num(t.domContentLoadedEventEnd) - navStart);
    var domInteractiveMs = nav ? num(nav.domInteractive) : (num(t.domInteractive) - navStart);

    // First Contentful Paint
    var fcpMs = 0;
    try {
      var paints = performance.getEntriesByType("paint") || [];
      for (var i = 0; i < paints.length; i++) {
        if (paints[i].name === "first-contentful-paint") { fcpMs = num(paints[i].startTime); break; }
      }
    } catch (e) {}

    // Largest Contentful Paint (buffered entries, last one wins)
    var lcpMs = 0;
    try {
      var lcps = performance.getEntriesByType("largest-contentful-paint") || [];
      if (lcps.length) lcpMs = num(lcps[lcps.length - 1].renderTime || lcps[lcps.length - 1].startTime);
    } catch (e) {}
    if (!lcpMs) lcpMs = fcpMs; // graceful fallback

    // Load-timeline phase breakdown (from navigation entry)
    var timeline = { dns: 0, tcp: 0, ssl: 0, request: 0, response: 0, domProcessing: 0 };
    if (nav) {
      timeline.dns = round(nav.domainLookupEnd - nav.domainLookupStart);
      timeline.tcp = round(nav.connectEnd - nav.connectStart);
      timeline.ssl = nav.secureConnectionStart ? round(nav.connectEnd - nav.secureConnectionStart) : 0;
      timeline.request = round(nav.responseStart - nav.requestStart);
      timeline.response = round(nav.responseEnd - nav.responseStart);
      timeline.domProcessing = round(nav.domComplete - nav.responseEnd);
    }

    // ===== 3. RESOURCE TIMING (assets + APIs) ===========================
    var resources = [];
    try { resources = performance.getEntriesByType("resource") || []; } catch (e) {}

    var pageWeightBytes = nav ? num(nav.transferSize) : 0; // include the HTML document
    var jsBytes = 0;
    var crossOriginOpaque = 0;
    var apis = [];

    function classify(durationMs, sizeBytes, status) {
      // status may be 0/undefined for cross-origin without Timing-Allow-Origin
      var hasStatus = (typeof status === "number" && status > 0);
      var reasons = [];
      var cls = "Healthy";

      if (hasStatus && status >= 500) { cls = "Dead"; reasons.push("server error " + status); }
      else if ((hasStatus && status >= 400) ||
               durationMs > T.api.durToxicMs ||
               sizeBytes > T.api.sizeToxicBytes) {
        cls = "Toxic";
        if (hasStatus && status >= 400) reasons.push("client error " + status);
        if (durationMs > T.api.durToxicMs) reasons.push("slow " + round(durationMs) + "ms");
        if (sizeBytes > T.api.sizeToxicBytes) reasons.push("oversized " + fmtBytes(sizeBytes));
      } else if (durationMs >= T.api.durSluggishMs || sizeBytes >= T.api.sizeSluggishBytes) {
        cls = "Sluggish";
        if (durationMs >= T.api.durSluggishMs) reasons.push("elevated latency " + round(durationMs) + "ms");
        if (sizeBytes >= T.api.sizeSluggishBytes) reasons.push("heavy payload " + fmtBytes(sizeBytes));
      } else {
        reasons.push("within limits");
      }
      return { cls: cls, reason: reasons.join(", ") };
    }

    for (var r = 0; r < resources.length; r++) {
      var e = resources[r];
      var size = num(e.transferSize) || num(e.encodedBodySize) || num(e.decodedBodySize);
      pageWeightBytes += num(e.transferSize);

      var it = e.initiatorType || "";
      var isScript = (it === "script") || /\.js(\?|$)/i.test(e.name);
      if (isScript) jsBytes += num(e.transferSize) || num(e.decodedBodySize);

      if (num(e.transferSize) === 0 && (num(e.decodedBodySize) > 0 || it === "fetch" || it === "xmlhttprequest")) {
        crossOriginOpaque++; // sizes likely masked by cross-origin policy
      }

      // Treat fetch / XHR as "API calls"
      if (it === "fetch" || it === "xmlhttprequest") {
        var status = (typeof e.responseStatus === "number") ? e.responseStatus : 0;
        var c = classify(num(e.duration), size, status);
        apis.push({
          url: e.name,
          type: it,
          status: status > 0 ? status : null,
          durationMs: round(e.duration),
          sizeBytes: size,
          toxicity: c.cls,
          reason: c.reason
        });
      }
    }

    // Sort APIs worst-first (Dead > Toxic > Sluggish > Healthy, then by duration)
    var rank = { Dead: 0, Toxic: 1, Sluggish: 2, Healthy: 3 };
    apis.sort(function (a, b) {
      if (rank[a.toxicity] !== rank[b.toxicity]) return rank[a.toxicity] - rank[b.toxicity];
      return b.durationMs - a.durationMs;
    });
    var apisTrimmed = apis.slice(0, 40); // keep the returned string modest

    // API summary
    var summary = { total: apis.length, healthy: 0, sluggish: 0, toxic: 0, dead: 0 };
    for (var k = 0; k < apis.length; k++) {
      var key = apis[k].toxicity.toLowerCase();
      summary[key]++;
    }
    var failCount = summary.toxic + summary.dead;
    summary.failRate = summary.total ? failCount / summary.total : 0;
    summary.apiHealthScore = clamp(100 - summary.dead * 20 - summary.toxic * 12 - summary.sluggish * 4, 0, 100);

    // ===== 4. PERFORMANCE SCORE (Core Web Vitals) =======================
    var sub = {
      lcp: scoreMetric(lcpMs, T.cwv.lcp),
      fcp: scoreMetric(fcpMs, T.cwv.fcp),
      ttfb: scoreMetric(ttfbMs, T.cwv.ttfb),
      load: scoreMetric(loadMs, T.cwv.load)
    };
    var perfScore = round(
      sub.lcp * T.weights.lcp + sub.load * T.weights.load +
      sub.fcp * T.weights.fcp + sub.ttfb * T.weights.ttfb
    );
    var perfRating = perfScore >= 80 ? "Good" : (perfScore >= 50 ? "Needs Work" : "Poor");

    // ===== 5. DEPLOYMENT BLAST SCORE (vs baseline) ======================
    var blast = {
      score: 0, verdict: "", hasBaseline: !!baseline,
      deltas: { loadPct: null, payloadPct: null, apiFailPctPoints: null },
      threshold: T.blast.safeThreshold
    };

    if (baseline && num(baseline.loadMs) > 0) {
      var loadPct = (loadMs - num(baseline.loadMs)) / num(baseline.loadMs);
      var basePayload = num(baseline.pageWeightBytes) || 1;
      var payloadPct = (pageWeightBytes - basePayload) / basePayload;
      var apiFailPts = (summary.failRate - num(baseline.apiFailRate)); // fraction point delta

      var pLoad = clamp(loadPct * 100, 0, T.blast.maxLoadPenalty);
      var pPay = clamp(payloadPct * 100 * 0.5, 0, T.blast.maxPayloadPenalty);
      var pApi = clamp(apiFailPts * 100, 0, T.blast.maxApiFailPenalty);

      blast.score = clamp(round(100 - pLoad - pPay - pApi), 0, 100);
      blast.deltas.loadPct = +(loadPct * 100).toFixed(1);
      blast.deltas.payloadPct = +(payloadPct * 100).toFixed(1);
      blast.deltas.apiFailPctPoints = +(apiFailPts * 100).toFixed(1);
    } else {
      // No baseline yet: absolute estimate so run #1 still shows a number.
      blast.score = clamp(round(0.6 * perfScore + 0.4 * summary.apiHealthScore), 0, 100);
    }

    blast.verdict = blast.score >= T.blast.safeThreshold ? "Safe to deploy"
      : (blast.score >= T.blast.cautionThreshold ? "Caution" : "Do not release");

    var criticalFailure = (blast.score < T.blast.safeThreshold) || summary.dead > 0 || summary.toxic > 0;

    // ===== 6. PRE-RENDER HTML FRAGMENTS =================================
    function bar(label, value, max, suffix) {
      var pct = clamp(max ? (value / max) * 100 : 0, 0, 100);
      return '<div class="bar-row"><span class="bar-label">' + esc(label) + '</span>' +
        '<span class="bar-track"><span class="bar-fill" style="width:' + pct.toFixed(0) + '%"></span></span>' +
        '<span class="bar-val">' + esc(suffix) + '</span></div>';
    }

    function metricCard(label, valueStr, sub100) {
      var rateClass = sub100 >= 80 ? "good" : (sub100 >= 50 ? "warn" : "bad");
      return '<div class="metric"><div class="metric-val ' + rateClass + '">' + esc(valueStr) +
        '</div><div class="metric-label">' + esc(label) + '</div></div>';
    }

    var forensicsHtml =
      '<div class="cards">' +
        metricCard("Load Time", fmtMs(loadMs), sub.load) +
        metricCard("TTFB", fmtMs(ttfbMs), sub.ttfb) +
        metricCard("FCP", fmtMs(fcpMs), sub.fcp) +
        metricCard("LCP", fmtMs(lcpMs), sub.lcp) +
        metricCard("DOM Ready", fmtMs(domReadyMs), sub.load) +
        metricCard("Page Weight", fmtBytes(pageWeightBytes), pageWeightBytes < 1572864 ? 100 : 40) +
        metricCard("JS Bundle", fmtBytes(jsBytes), jsBytes < 512000 ? 100 : 40) +
        metricCard("Requests", String(resources.length), resources.length < 80 ? 100 : 40) +
      '</div>' +
      '<div class="timeline"><h4>Load Timeline</h4>' +
        bar("DNS", timeline.dns, loadMs, fmtMs(timeline.dns)) +
        bar("TCP", timeline.tcp, loadMs, fmtMs(timeline.tcp)) +
        bar("SSL", timeline.ssl, loadMs, fmtMs(timeline.ssl)) +
        bar("Request", timeline.request, loadMs, fmtMs(timeline.request)) +
        bar("Response", timeline.response, loadMs, fmtMs(timeline.response)) +
        bar("DOM Processing", timeline.domProcessing, loadMs, fmtMs(timeline.domProcessing)) +
      '</div>';

    var apiRows = "";
    if (apisTrimmed.length === 0) {
      apiRows = '<tr><td colspan="5" class="muted">No fetch/XHR API calls captured during load.</td></tr>';
    } else {
      for (var a = 0; a < apisTrimmed.length; a++) {
        var ap = apisTrimmed[a];
        apiRows +=
          '<tr>' +
            '<td><span class="badge badge-' + ap.toxicity.toLowerCase() + '">' + esc(ap.toxicity) + '</span></td>' +
            '<td class="url" title="' + esc(ap.url) + '">' + esc(shortUrl(ap.url)) + '</td>' +
            '<td>' + (ap.status == null ? '<span class="muted">n/a</span>' : esc(ap.status)) + '</td>' +
            '<td>' + esc(fmtMs(ap.durationMs)) + '</td>' +
            '<td>' + (ap.sizeBytes ? esc(fmtBytes(ap.sizeBytes)) : '<span class="muted">n/a</span>') + '</td>' +
          '</tr>';
      }
    }
    var apiToxicityHtml =
      '<div class="api-summary">' +
        '<span class="badge badge-healthy">Healthy ' + summary.healthy + '</span>' +
        '<span class="badge badge-sluggish">Sluggish ' + summary.sluggish + '</span>' +
        '<span class="badge badge-toxic">Toxic ' + summary.toxic + '</span>' +
        '<span class="badge badge-dead">Dead ' + summary.dead + '</span>' +
        '<span class="api-health">API Health Score: <b>' + summary.apiHealthScore + '/100</b></span>' +
      '</div>' +
      '<table class="api-table"><thead><tr>' +
        '<th>Class</th><th>Endpoint</th><th>Status</th><th>Time</th><th>Payload</th>' +
      '</tr></thead><tbody>' + apiRows + '</tbody></table>' +
      (crossOriginOpaque > 0
        ? '<p class="muted small">Note: ' + crossOriginOpaque + ' cross-origin response(s) had size/status masked by browser policy (missing Timing-Allow-Origin); classified on timing only.</p>'
        : "");

    var deltaHtml = "";
    if (blast.hasBaseline) {
      function deltaBar(label, pct) {
        var worse = pct > 0;
        var w = clamp(Math.abs(pct), 0, 100);
        return '<div class="bar-row"><span class="bar-label">' + esc(label) + '</span>' +
          '<span class="bar-track"><span class="bar-fill ' + (worse ? "bad" : "good") + '" style="width:' + w.toFixed(0) + '%"></span></span>' +
          '<span class="bar-val">' + (worse ? "+" : "") + pct + '%</span></div>';
      }
      deltaHtml = '<div class="timeline"><h4>Regression vs Baseline</h4>' +
        deltaBar("Load time", blast.deltas.loadPct) +
        deltaBar("Page weight", blast.deltas.payloadPct) +
        deltaBar("API failure rate (pts)", blast.deltas.apiFailPctPoints) +
        '</div>';
    } else {
      deltaHtml = '<p class="muted">No historical baseline yet — this run establishes the baseline. The score above is an absolute estimate; the next run will compare against it.</p>';
    }

    var verdictClass = blast.score >= T.blast.safeThreshold ? "good" : (blast.score >= T.blast.cautionThreshold ? "warn" : "bad");
    var blastHtml =
      '<div class="blast"><div class="blast-score ' + verdictClass + '">' + blast.score +
        '<span class="blast-out">/100</span></div>' +
        '<div class="blast-verdict ' + verdictClass + '">' + esc(blast.verdict) + '</div></div>' +
      deltaHtml;

    var deterministicHtml =
      '<section><h2>① Live Experience Forensics</h2>' +
        '<p class="score-line">Performance Score: <b class="' + verdictClass + '">' + perfScore + '/100</b> — ' + esc(perfRating) + '</p>' +
        forensicsHtml + '</section>' +
      '<section><h2>② API Toxicity Analysis</h2>' + apiToxicityHtml + '</section>' +
      '<section><h2>③ Deployment Blast Score</h2>' + blastHtml + '</section>';

    // ===== 7. COMPACT PAYLOAD FOR THE LLM ===============================
    var worst = apisTrimmed.filter(function (x) { return x.toxicity === "Toxic" || x.toxicity === "Dead"; }).slice(0, 8)
      .map(function (x) { return { endpoint: shortUrl(x.url), status: x.status, ms: x.durationMs, bytes: x.sizeBytes, class: x.toxicity, reason: x.reason }; });

    var aiPayloadObj = {
      url: (location && location.href) || "",
      performanceScore: perfScore, performanceRating: perfRating,
      metrics: { loadMs: round(loadMs), ttfbMs: round(ttfbMs), fcpMs: round(fcpMs), lcpMs: round(lcpMs), pageWeightBytes: round(pageWeightBytes), jsBytes: round(jsBytes), requests: resources.length },
      apiSummary: summary,
      worstApis: worst,
      blastScore: blast.score, verdict: blast.verdict, hasBaseline: blast.hasBaseline, deltas: blast.deltas
    };

    // ===== 8. BUILD CURRENT BASELINE (to persist for next run) ==========
    var newBaseline = {
      capturedAt: new Date().toISOString(),
      url: aiPayloadObj.url,
      loadMs: round(loadMs), ttfbMs: round(ttfbMs), fcpMs: round(fcpMs), lcpMs: round(lcpMs),
      pageWeightBytes: round(pageWeightBytes), jsBytes: round(jsBytes),
      apiFailRate: summary.failRate, apiTotal: summary.total, performanceScore: perfScore
    };

    // Full structured object (kept for transparency/debugging — emitted as the last field).
    var result = {
      ok: true,
      meta: { url: aiPayloadObj.url, generatedAt: new Date().toISOString(), collectorVersion: COLLECTOR_VERSION },
      forensics: {
        loadMs: round(loadMs), ttfbMs: round(ttfbMs), fcpMs: round(fcpMs), lcpMs: round(lcpMs),
        domReadyMs: round(domReadyMs), domInteractiveMs: round(domInteractiveMs),
        pageWeightBytes: round(pageWeightBytes), jsBytes: round(jsBytes), requests: resources.length,
        performanceScore: perfScore, performanceRating: perfRating, subScores: sub, timeline: timeline
      },
      apis: apisTrimmed,
      apiSummary: summary,
      blast: blast,
      criticalFailure: criticalFailure
    };

    // ===== RETURN ========================================================
    // Inject JS Script returns ONE string. To keep the UiPath workflow free of
    // any JSON-parsing package dependency, we return the fields the workflow
    // needs joined by a sentinel the content cannot contain. UiPath splits it
    // with a plain String.Split. Field order (0-based):
    //   0 criticalFailure ("true"/"false")
    //   1 blastScore (int as string)
    //   2 verdict
    //   3 deterministicHtml (report body)
    //   4 aiPromptPayload (JSON for the LLM)
    //   5 newBaseline (JSON to persist for next run)
    //   6 fullJson (entire result object, for debugging)
    return [
      criticalFailure ? "true" : "false",
      String(blast.score),
      blast.verdict,
      deterministicHtml,
      JSON.stringify(aiPayloadObj),
      JSON.stringify(newBaseline),
      JSON.stringify(result)
    ].join(SEP);
  } catch (err) {
    var msg = String(err && err.message ? err.message : err);
    // Same 7-field shape on error so the workflow's parser never breaks.
    return [
      "true", "0", "Error",
      '<section><h2>Collector Error</h2><p class="bad">' + esc(msg) + '</p></section>',
      "{}", "{}",
      JSON.stringify({ ok: false, error: msg, meta: { collectorVersion: COLLECTOR_VERSION } })
    ].join(SEP);
  }
}
