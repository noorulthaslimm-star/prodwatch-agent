"""
Deterministic tests for ProdWatch scoring + report rendering.
Run from the repo root:  python3 tests/test_scoring.py
(Plain asserts, no pytest dependency. Does not hit the network or the LLM.)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from prodwatch.scoring import classify, score          # noqa: E402
from prodwatch.report import render_report               # noqa: E402

fails = 0


def check(cond, msg):
    global fails
    print(("  PASS: " if cond else "  FAIL: ") + msg)
    if not cond:
        fails += 1


print("[classify]")
check(classify(200, 1000, 200)[0] == "Healthy", "fast/small/200 -> Healthy")
check(classify(600, 1000, 200)[0] == "Sluggish", "600ms -> Sluggish")
check(classify(100, 300_000, 200)[0] == "Sluggish", "300KB -> Sluggish")
check(classify(1600, 1000, 200)[0] == "Toxic", "1600ms -> Toxic")
check(classify(100, 2_000_000, 200)[0] == "Toxic", ">1MB -> Toxic")
check(classify(100, 1000, 404)[0] == "Toxic", "404 -> Toxic")
check(classify(100, 1000, 503)[0] == "Dead", "503 -> Dead")
check(classify(100, 1000, 0)[0] == "Healthy", "unknown status fast/small -> Healthy")

HEALTHY = {
    "ok": True, "url": "https://x", "ttfb_ms": 120, "doc_load_ms": 1200,
    "total_bytes": 800_000, "js_bytes": 200_000, "request_count": 4,
    "resources": [
        {"url": "https://x/a.js", "type": "script", "status": 200, "ms": 150, "bytes": 200_000},
        {"url": "https://x/img.png", "type": "image", "status": 200, "ms": 80, "bytes": 50_000},
        {"url": "https://x/api/u", "type": "xhr", "status": 200, "ms": 300, "bytes": 4_000},
    ],
}
TOXIC = {
    "ok": True, "url": "https://y", "ttfb_ms": 1500, "doc_load_ms": 6500,
    "total_bytes": 4_000_000, "js_bytes": 1_800_000, "request_count": 4,
    "resources": [
        {"url": "https://y/vendor.js", "type": "script", "status": 200, "ms": 900, "bytes": 1_800_000},
        {"url": "https://y/api/search", "type": "xhr", "status": 200, "ms": 1800, "bytes": 50_000},
        {"url": "https://y/api/legacy", "type": "xhr", "status": 503, "ms": 300, "bytes": 3_000},
        {"url": "https://y/ping", "type": "xhr", "status": 200, "ms": 120, "bytes": 500},
    ],
}

print("\n[score: healthy, no baseline]")
sh = score(HEALTHY)
check(sh["ok"] is True, "ok")
check(sh["forensics"]["performance_score"] >= 80, f"perf high ({sh['forensics']['performance_score']})")
check(sh["summary"]["dead"] == 0 and sh["summary"]["toxic"] == 0, "no dead/toxic")
check(sh["critical"] is False, "not critical")
check(sh["blast"]["has_baseline"] is False, "no baseline")
check(0 <= sh["blast"]["score"] <= 100, f"blast in range ({sh['blast']['score']})")

print("\n[score: toxic, no baseline]")
st = score(TOXIC)
check(st["summary"]["dead"] == 1, f"1 dead ({st['summary']['dead']})")
check(st["summary"]["toxic"] >= 2, f">=2 toxic ({st['summary']['toxic']})")
check(st["forensics"]["performance_score"] < 50, f"perf poor ({st['forensics']['performance_score']})")
check(st["critical"] is True, "critical")
check(st["resources"][0]["toxicity"] in ("Dead", "Toxic"), "worst sorted first")

print("\n[score: strict verdict gating]")
# TOXIC has a Dead resource -> must be 'Do not release' no matter how good the numbers are.
check(st["blast"]["verdict"] == "Do not release", f"dead -> Do not release ({st['blast']['verdict']})")
check(st["blast"].get("gated_by") == "dead", "gated_by dead")
# The thebiguglywebsite.com scenario: fast + lightweight, but ONE Toxic resource.
# Raw numbers land in the Safe band; gating must drop it out of 'Safe to deploy'.
TOXIC_ONLY = {
    "ok": True, "url": "https://ugly", "ttfb_ms": 120, "doc_load_ms": 900,
    "total_bytes": 60_000, "js_bytes": 0, "request_count": 3,
    "resources": [
        {"url": "https://ugly/a.js", "type": "script", "status": 200, "ms": 120, "bytes": 9_000},
        {"url": "https://ugly/slow", "type": "xhr", "status": 200, "ms": 1700, "bytes": 4_000},  # Toxic (>1500ms)
    ],
}
sg = score(TOXIC_ONLY)
check(sg["forensics"]["performance_score"] >= 80, f"perf still high ({sg['forensics']['performance_score']})")
check(sg["summary"]["toxic"] == 1 and sg["summary"]["dead"] == 0, "one toxic, no dead")
check(sg["blast"]["raw_score"] >= 70, f"raw score was Safe-band pre-gating ({sg['blast']['raw_score']})")
check(sg["blast"]["verdict"] != "Safe to deploy", f"toxic must NOT be Safe ({sg['blast']['verdict']})")
check(sg["blast"]["verdict"] == "Caution", f"toxic -> Caution ({sg['blast']['verdict']})")
check(sg["blast"].get("gated_by") == "toxic", "gated_by toxic")
check(sg["critical"] is True, "critical")

print("\n[score: toxic vs baseline -> regression]")
sb = score(TOXIC, baseline={"load_ms": 1850, "total_bytes": 1_310_720, "fail_rate": 0.0})
check(sb["blast"]["has_baseline"] is True, "baseline detected")
check(sb["blast"]["deltas"]["load_pct"] > 100, f"load regression ({sb['blast']['deltas']['load_pct']}%)")
check(sb["blast"]["score"] < 70, f"blast below safe ({sb['blast']['score']})")
check(sb["blast"]["verdict"] in ("Caution", "Do not release"), f"verdict ({sb['blast']['verdict']})")

print("\n[quality hygiene]")
from prodwatch.quality import hygiene, extract_signals   # noqa: E402
BARE = {"final_url": "http://x", "headers": {}, "html_excerpt": "<html><body>hi</body></html>"}
hb = hygiene(extract_signals(BARE))
check(hb["score"] < 50, f"bare page is Poor ({hb['score']})")
check(len(hb["findings"]) >= 5, f"bare page raises findings ({len(hb['findings'])})")
check(any("https" in f["cause"] for f in hb["findings"]), "flags non-HTTPS as a finding")
CLEAN = {"final_url": "https://x",
         "html_excerpt": ('<!doctype html><html lang="en"><head><meta charset="utf-8"><title>T</title>'
                          '<meta name="viewport" content="width=device-width">'
                          '<meta name="description" content="d"></head><body><h1>H</h1></body></html>'),
         "headers": {"content-security-policy": "x", "strict-transport-security": "x",
                     "x-content-type-options": "nosniff", "x-frame-options": "SAMEORIGIN",
                     "content-encoding": "gzip", "cache-control": "max-age=60"}}
hc = hygiene(extract_signals(CLEAN))
check(hc["score"] >= 90, f"clean page scores high ({hc['score']})")

print("\n[apply_quality blend]")
from prodwatch.scoring import apply_quality   # noqa: E402
# A fast/light page (HEALTHY) with a Poor quality score must drop out of "Safe to deploy".
sq = apply_quality(score(HEALTHY), quality_score=35)
check(sq["blast"]["verdict"] != "Safe to deploy", f"poor quality blocks Safe ({sq['blast']['verdict']})")
check(sq["blast"]["gated_by"] == "quality", "gated_by quality")
check(sq["blast"]["technical_score"] >= 70, "technical score preserved")
check(sq["critical"] is True, "poor quality -> critical")

print("\n[build_issues + merge_llm_prose]")
from prodwatch.issues import build_issues, merge_llm_prose   # noqa: E402
iss = build_issues(st)   # st = score(TOXIC): 1 Dead + 2 Toxic + slow-page
check(len(iss) >= 3, f"issues built ({len(iss)})")
check(any(i["type"] == "Bug" and i["severity"] == "Critical" for i in iss), "a Critical Bug (Dead) present")
check(all(("id" in i and "priority" in i and "affected" in i) for i in iss), "issues carry id/priority/affected")
check(iss[0]["severity"] == "Critical", "sorted worst-first")
merge_llm_prose(iss, [{"id": iss[0]["id"], "title": "LLM TITLE"}, {"id": "PW-999", "title": "x"}])
check(iss[0]["title"] == "LLM TITLE", "LLM prose merged by id (unknown id ignored)")

print("\n[render_report]")
html = render_report(st, iss, "Sample executive summary.", "NO-GO — Do not release.",
                     "https://y", "2026-06-02 10:00:00",
                     quality={"score": 40, "rating": "Poor"}, issues_total=len(iss))
check("{{" not in html, "no leftover tokens")
check(all(s in html for s in ["Live Experience Forensics", "Toxicity", "Deployment Blast Score",
                              "Executive Summary", "JIRA-Ready Issues"]), "all 5 sections present")
check("badge-dead" in html, "dead badge rendered")
check("issues-grid" in html, "JIRA issues grid rendered")
check("exec-headline" in html, "plain (legacy) summary renders as exec-headline")

print("\n[build_summary_blocks]")
from prodwatch.summary import build_summary_blocks, word_count   # noqa: E402
_iss = build_issues(st)   # fresh issues — `iss` was mutated by merge_llm_prose above
_q = {"score": 40, "rating": "Poor", "hygiene_score": 55, "llm_score": 25,
      "llm_summary": "Markup is dated and missing modern basics.", "findings": []}
blocks = build_summary_blocks(st, _q, _iss)   # st = score(TOXIC)
_lines = blocks.splitlines()
check(_lines[0].strip() != "" and not _lines[0].startswith(("##", "-")),
      "summary starts with a headline line")
check("## Overview" in blocks, "summary has Overview section")
check("## Performance" in blocks, "summary has Performance section")
check("## Quality" in blocks, "summary has Quality section")
check("## Resource Health" in blocks, "summary has Resource Health section")
check("## Key Issues" in blocks, "summary has Key Issues section")
check("## Business Impact" in blocks, "summary has Business Impact section (elevated load)")
check("## Bottom Line" in blocks, "summary has Bottom Line section")
check(any(line.startswith("- ") for line in _lines), "summary uses '- ' bullets")
check(word_count(blocks) >= 120, f"summary is a full briefing ({word_count(blocks)} words)")

print("\n[render_report with bulleted summary]")
html2 = render_report(st, _iss, blocks, "NO-GO — Do not release.",
                      "https://y", "2026-06-02 10:00:00",
                      quality={"score": 40, "rating": "Poor"}, issues_total=len(_iss))
check("exec-h" in html2, "section headers rendered (exec-h)")
check("exec-list" in html2 and "<li>" in html2, "bullets rendered as <li>")
check("exec-headline" in html2, "headline line rendered (exec-headline)")
check("Business Impact" in html2, "section title round-trips through the renderer")
check("{{" not in html2, "no leftover tokens with bulleted summary")

print("\n[PRESCRIBE_SYSTEM prompt]")
from prodwatch.prompts import PRESCRIBE_SYSTEM   # noqa: E402
check("500" in PRESCRIBE_SYSTEM, "prompt asks for a 500-word summary")
check("## Overview" in PRESCRIBE_SYSTEM and "## Bottom Line" in PRESCRIBE_SYSTEM,
      "prompt names the markdown sections")
check("## Business Impact" in PRESCRIBE_SYSTEM and "conversion" in PRESCRIBE_SYSTEM,
      "prompt keeps the Business Impact / conversion section")
check("- " in PRESCRIBE_SYSTEM, "prompt requests bullet format")

print("\n" + ("ALL TESTS PASSED" if fails == 0 else f"{fails} TEST(S) FAILED"))
sys.exit(0 if fails == 0 else 1)
