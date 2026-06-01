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

print("\n[score: toxic vs baseline -> regression]")
sb = score(TOXIC, baseline={"load_ms": 1850, "total_bytes": 1_310_720, "fail_rate": 0.0})
check(sb["blast"]["has_baseline"] is True, "baseline detected")
check(sb["blast"]["deltas"]["load_pct"] > 100, f"load regression ({sb['blast']['deltas']['load_pct']}%)")
check(sb["blast"]["score"] < 70, f"blast below safe ({sb['blast']['score']})")
check(sb["blast"]["verdict"] in ("Caution", "Do not release"), f"verdict ({sb['blast']['verdict']})")

print("\n[render_report]")
html = render_report(st, "<h3>Executive Summary</h3><p>Sample.</p>", "https://y", "2026-06-02 10:00:00")
check("{{" not in html, "no leftover tokens")
check(all(s in html for s in ["① Live", "② API", "③ Deployment", "④ Dev Prescription"]), "all 4 sections present")
check("badge-dead" in html, "dead badge rendered")

print("\n" + ("ALL TESTS PASSED" if fails == 0 else f"{fails} TEST(S) FAILED"))
sys.exit(0 if fails == 0 else 1)
