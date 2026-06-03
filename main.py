"""
ProdWatch — Post-Production Intelligent QA Agent (UiPath coded agent).

A LangGraph agent that runs on UiPath's runtime (LLM via the tenant's LLM Gateway,
no separate key). Flow:

    input {url} -> measure (self-contained HTTP probe tool)
                -> deterministic scoring (forensics / toxicity / blast score)
                -> LLM triage: confirm a critical finding by re-measuring?  (re-plans on the fly)
                -> LLM prescribe: executive summary + P1/P2/P3 fix-cards + GO/NO-GO
                -> assemble HTML report
                -> output {blast_score, verdict, critical, summary, report_html, report_path}

The numeric scores stay deterministic (prodwatch/scoring.py); the LLM only plans
re-checks and writes the prescription.

Run locally:   uipath auth   &&   uipath init   &&   uipath run agent '{"url": "https://example.com"}'
"""
from __future__ import annotations

import datetime
import json
import os
import re
from typing import Optional
from urllib.parse import urlparse

from pydantic import BaseModel, Field
from langgraph.graph import START, END, StateGraph
from langchain_core.messages import SystemMessage, HumanMessage

from prodwatch.measure import measure_page
from prodwatch.scoring import score, apply_quality
from prodwatch.quality import assess as assess_quality
from prodwatch.issues import build_issues, merge_llm_prose
from prodwatch.summary import build_summary_blocks, word_count
from prodwatch.report import render_report
from prodwatch.prompts import TRIAGE_SYSTEM, QUALITY_AUDIT_SYSTEM, PRESCRIBE_SYSTEM

_ROOT = os.path.dirname(os.path.abspath(__file__))
# NOTE: the default MUST be a model the tenant's LLM Gateway can route in its region.
# This tenant is EU; `anthropic.claude-sonnet-4-6` is US-only and returns 417
# ("No llm routing rule found for product agenthub in EU ...") — Sonnet 4.5 is EU-routable.
# Override per-tenant with PRODWATCH_MODEL if your region/data-residency differs.
_MODEL = os.environ.get("PRODWATCH_MODEL", "anthropic.claude-sonnet-4-5-20250929-v1:0")


# ---------- I/O contract (UiPath introspects these) -----------------------
class AgentInput(BaseModel):
    url: str = Field(
        ...,
        description="The live URL to QA after deployment, e.g. https://example.com. "
        "An https:// scheme is added automatically if you omit it.",
    )
    max_attempts: int = Field(
        2,
        ge=1,
        le=5,
        description="Maximum measurement attempts for the agentic re-check loop. A critical "
        "finding can trigger one confirming re-measure to rule out a transient blip; "
        "defaults to 2.",
    )


class AgentOutput(BaseModel):
    blast_score: int = Field(
        0,
        ge=0,
        le=100,
        description="Deployment Blast Score (0-100): the headline release-readiness number. "
        ">=70 is Safe to deploy, 50-69 is Caution, below 50 is Do not release.",
    )
    verdict: str = Field(
        "",
        description="Release verdict derived deterministically from the blast score: "
        "'Safe to deploy', 'Caution', or 'Do not release'.",
    )
    critical: bool = Field(
        False,
        description="True when the run is critical (blast score below 70, or any probed "
        "resource is classified Toxic or Dead) and must not ship as-is.",
    )
    performance_score: int = Field(
        0,
        ge=0,
        le=100,
        description="Live-experience performance sub-score (0-100), computed from TTFB, "
        "document load time, and total page weight.",
    )
    summary: str = Field(
        "",
        description="Executive QA briefing in markdown: overall health, performance, site "
        "quality, resource toxicity, the highest-priority issues, and a GO/NO-GO call.",
    )
    report_path: str = Field(
        "",
        description="Filesystem path to the saved HTML report locally, or the uploaded "
        "job-attachment name when running on a UiPath robot in the cloud.",
    )
    report_html: str = Field(
        "",
        description="The full rendered HTML report for this run (sections 1-4 plus the verdict).",
    )


class State(BaseModel):
    url: str = ""
    max_attempts: int = 2
    attempts: int = 0
    metrics: Optional[dict] = None
    scores: Optional[dict] = None
    quality: Optional[dict] = None
    issues: list = []
    issues_total: int = 0
    decision: str = "PROCEED"
    decision_reason: str = ""
    release_recommendation: str = ""
    # mirrored outputs
    blast_score: int = 0
    verdict: str = ""
    critical: bool = False
    performance_score: int = 0
    summary: str = ""
    report_path: Optional[str] = None
    report_html: str = ""


# ---------- LLM (UiPath LLM Gateway, no separate key) ---------------------
def _get_llm(temperature: float = 0.2, max_tokens: int = 4096):
    # UiPathChat is the NORMALIZED gateway client — the gateway performs the vendor call
    # server-side, so Claude ids (e.g. "anthropic.claude-sonnet-4-5-20250929-v1:0") work WITHOUT any
    # local provider extra. (The PASSTHROUGH/Bedrock clients need extras that aren't
    # installed.) max_tokens is raised so the structured issues JSON isn't truncated.
    from uipath_langchain.chat import UiPathChat
    return UiPathChat(model=_MODEL, temperature=temperature, max_tokens=max_tokens)


# ---------- baseline persistence (best-effort; cloud-safe) ----------------
def _baseline_path(url: str):
    host = urlparse(url if re.match(r"^https?://", url, re.I) else "https://" + url).netloc or "default"
    d = os.path.join(_ROOT, "Output", "baselines")
    return d, os.path.join(d, "baseline_" + re.sub(r"[^A-Za-z0-9._-]", "_", host) + ".json")


def _load_baseline(url: str):
    try:
        _, p = _baseline_path(url)
        if os.path.exists(p):
            with open(p, encoding="utf-8") as fh:
                return json.load(fh)
    except Exception:
        pass
    return None


def _save_baseline(url: str, new_baseline):
    if not new_baseline:
        return
    try:
        d, p = _baseline_path(url)
        os.makedirs(d, exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            json.dump(new_baseline, fh, indent=2)
    except Exception:
        pass


def _upload_report_attachment(html: str, stamp: str):
    """Best-effort: attach the rendered report to the current job so it can be
    downloaded from Orchestrator / Studio Web. Returns (attachment_name, status).

    Linking requires a real job (UIPATH_JOB_KEY in the execution context). A Studio
    Web in-browser test run has no job, so the SDK falls back to temp storage and
    produces NO downloadable attachment. The returned status makes that visible
    instead of failing silently. Never blocks the run."""
    if not html:
        return None, "no report html"
    job_key = os.environ.get("UIPATH_JOB_KEY")
    name = "prodwatch_report_" + stamp + ".html"
    try:
        from uipath.platform import UiPath
        UiPath().jobs.create_attachment(name=name, content=html)
        if job_key:
            status = "attached to job — see the job's Attachments: " + name
            print("[prodwatch] " + status)
            return name, status
        status = ("no job context (UIPATH_JOB_KEY unset) — saved to temp storage, so "
                  "no downloadable attachment. Run the agent as a job to get one.")
        print("[prodwatch] " + status)
        return None, status
    except Exception as e:
        status = "attachment upload failed: " + type(e).__name__ + ": " + str(e)[:180]
        print("[prodwatch] " + status)
        return None, status


# ---------- helpers --------------------------------------------------------
def _strip_fences(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        t = re.sub(r"^```[a-zA-Z]*\n?", "", t)
        t = re.sub(r"\n?```$", "", t)
    return t.strip()


def _first_text(html_fragment: str) -> str:
    m = re.search(r"<p>(.*?)</p>", html_fragment, re.S | re.I)
    raw = m.group(1) if m else html_fragment
    return re.sub(r"<[^>]+>", "", raw).strip()[:280]


def _parse_json(text: str):
    try:
        return json.loads(_strip_fences(text))
    except Exception:
        return None


def _parse_decision(text: str):
    obj = _parse_json(text)
    if isinstance(obj, dict):
        d = str(obj.get("decision", "")).upper()
        if d in ("CONFIRM", "PROCEED"):
            return d, str(obj.get("reason", ""))[:160]
    up = text.upper()
    return ("CONFIRM" if "CONFIRM" in up and "PROCEED" not in up else "PROCEED"), "heuristic parse"


def _worst(scores, classes):
    return [r for r in scores.get("resources", []) if r["toxicity"] in classes][:10]


# ---------- nodes ----------------------------------------------------------
def measure_node(state: State) -> dict:
    metrics = measure_page(state.url)
    scores = score(metrics, _load_baseline(state.url))
    quality = assess_quality(metrics)  # deterministic hygiene floor (LLM refines it in audit)
    f = scores.get("forensics", {})
    return {
        "metrics": metrics, "scores": scores, "quality": quality, "attempts": state.attempts + 1,
        "blast_score": scores.get("blast", {}).get("score", 0),
        "verdict": scores.get("blast", {}).get("verdict", ""),
        "critical": scores.get("critical", False),
        "performance_score": f.get("performance_score", 0),
    }


def audit_node(state: State) -> dict:
    """LLM Site Quality Auditor — judges page QUALITY (not speed) and blends a quality
    score into the deployment blast. Deterministic hygiene is the floor; the LLM lowers
    the score and adds qualitative findings. Degrades to hygiene-only on any LLM error."""
    scores = state.scores or {}
    quality = dict(state.quality or {})
    hygiene_score = int(quality.get("score", 100))
    llm_score, llm_findings = None, []
    try:
        m = state.metrics or {}
        payload = json.dumps({
            "forensics": scores.get("forensics"),
            "hygiene_signals": quality.get("signals"),
            "hygiene_score": hygiene_score,
            "html_excerpt": (m.get("html_excerpt") or "")[:8000],
        }, default=str)
        resp = _get_llm(0.0).invoke([SystemMessage(QUALITY_AUDIT_SYSTEM), HumanMessage(payload)])
        obj = _parse_json(getattr(resp, "content", str(resp))) or {}
        if isinstance(obj.get("quality_score"), (int, float)):
            llm_score = int(obj["quality_score"])
        quality["llm_summary"] = str(obj.get("summary", ""))[:400]
        for fnd in (obj.get("findings") or [])[:6]:
            if isinstance(fnd, dict) and fnd.get("title"):
                llm_findings.append({
                    "cause": "llm_quality", "type": "Improvement",
                    "severity": fnd.get("severity", "Medium"),
                    "labels": fnd.get("labels") or ["quality"],
                    "title": str(fnd.get("title"))[:120],
                    "description": str(fnd.get("description", ""))[:500],
                    "suggested_fix": str(fnd.get("suggested_fix", ""))[:500],
                    "affected": {"resource": "page", "status": None, "ms": 0, "bytes": 0},
                    "evidence": "LLM quality audit",
                })
    except Exception as e:
        quality["llm_error"] = type(e).__name__

    combined = round((hygiene_score + llm_score) / 2) if llm_score is not None else hygiene_score
    quality["hygiene_score"] = hygiene_score
    quality["llm_score"] = llm_score
    quality["score"] = combined
    quality["rating"] = "Good" if combined >= 80 else ("Needs Work" if combined >= 50 else "Poor")
    quality["findings"] = (quality.get("findings") or []) + llm_findings
    quality["engine"] = _MODEL
    quality["llm_ok"] = llm_score is not None
    apply_quality(scores, combined)
    return {
        "scores": scores, "quality": quality,
        "blast_score": scores.get("blast", {}).get("score", 0),
        "verdict": scores.get("blast", {}).get("verdict", ""),
        "critical": scores.get("critical", False),
    }


def triage_node(state: State) -> dict:
    # Only spend an LLM call when a critical finding could still be re-confirmed.
    if not state.critical or state.attempts >= state.max_attempts:
        return {"decision": "PROCEED", "decision_reason": "no re-check needed"}
    try:
        payload = json.dumps({
            "blast": (state.scores or {}).get("blast"),
            "performance_score": (state.scores or {}).get("forensics", {}).get("performance_score"),
            "worst": _worst(state.scores or {}, ("Dead", "Toxic")),
            "attempt": state.attempts, "max_attempts": state.max_attempts,
        }, default=str)
        resp = _get_llm(0.0).invoke([SystemMessage(TRIAGE_SYSTEM), HumanMessage(payload)])
        decision, reason = _parse_decision(getattr(resp, "content", str(resp)))
        return {"decision": decision, "decision_reason": reason}
    except Exception as e:  # never block the report on a triage hiccup
        return {"decision": "PROCEED", "decision_reason": f"triage skipped ({type(e).__name__})"}


def route_after_triage(state: State) -> str:
    if state.decision == "CONFIRM" and state.attempts < state.max_attempts:
        return "measure"
    return "prescribe"


def prescribe_node(state: State) -> dict:
    scores = state.scores or {}
    quality = state.quality or {}
    all_issues = build_issues(scores, quality.get("findings"))
    shown = all_issues[:12]
    # Deterministic floor — a full multi-section briefing built from the scored data.
    det_summary = build_summary_blocks(scores, quality, shown)
    summary, reco = "", ""
    try:
        payload = json.dumps({
            "url": scores.get("url"),
            "forensics": scores.get("forensics"),
            "blast": scores.get("blast"),
            "summary": scores.get("summary"),
            "resources": _worst(scores, ("Dead", "Toxic", "Sluggish")),
            "quality": {"score": quality.get("score"), "rating": quality.get("rating"),
                        "summary": quality.get("llm_summary")},
            "issues": [{k: it.get(k) for k in
                        ("id", "type", "severity", "priority", "labels", "affected", "evidence")}
                       for it in shown],
        }, default=str)
        resp = _get_llm(0.3, max_tokens=6000).invoke(
            [SystemMessage(PRESCRIBE_SYSTEM), HumanMessage(payload)])
        obj = _parse_json(getattr(resp, "content", str(resp))) or {}
        summary = str(obj.get("executive_summary", "")).strip()[:6000]
        reco = str(obj.get("release_recommendation", "")).strip()[:300]
        merge_llm_prose(shown, obj.get("issues"))
    except Exception:
        pass  # fall through to the deterministic floor; templated issue prose stays
    # Prefer the LLM briefing only when it is substantial; otherwise use the deterministic
    # floor. 150 is a "did the LLM actually produce a real briefing?" gate, deliberately well
    # below the ≥500-word target asked of the LLM — a short/truncated/empty reply (word_count
    # 0 on failure) loses to the full multi-section floor; a genuine briefing wins.
    if word_count(summary) < 150:
        summary = det_summary
    if not reco:
        v = scores.get("blast", {}).get("verdict", "")
        reco = "GO — safe to deploy." if v == "Safe to deploy" else f"NO-GO — {v}."
    return {"issues": shown, "issues_total": len(all_issues),
            "summary": summary, "release_recommendation": reco}


def assemble_node(state: State) -> dict:
    now = datetime.datetime.now()
    scores = state.scores or {}
    stamp = now.strftime("%Y%m%d_%H%M%S")
    report_html = render_report(scores, state.issues, state.summary, state.release_recommendation,
                                state.url, now.strftime("%Y-%m-%d %H:%M:%S"),
                                quality=state.quality, issues_total=state.issues_total)
    report_path = None
    try:
        outdir = os.path.join(_ROOT, "Output")
        os.makedirs(outdir, exist_ok=True)
        report_path = os.path.join(outdir, "report_" + stamp + ".html")
        with open(report_path, "w", encoding="utf-8") as fh:
            fh.write(report_html)
        _save_baseline(state.url, scores.get("new_baseline"))
    except Exception:
        report_path = None
    # Attach the report to the job so it's downloadable from the cloud run (the local
    # Output/ file does not survive the cloud's ephemeral filesystem). When there is no
    # local file (cloud), surface the attachment name OR the reason there is none in
    # report_path, so the run output explains where the report is (and why if it's not
    # a downloadable attachment).
    attachment_name, attach_status = _upload_report_attachment(report_html, stamp)
    if not report_path:
        report_path = attachment_name or ("[no attachment] " + attach_status)
    return {"report_html": report_html, "report_path": report_path}


# ---------- graph ----------------------------------------------------------
def _build():
    try:
        builder = StateGraph(State, input=AgentInput, output=AgentOutput)
    except TypeError:  # newer langgraph kwarg names
        builder = StateGraph(State, input_schema=AgentInput, output_schema=AgentOutput)
    builder.add_node("measure", measure_node)
    builder.add_node("audit", audit_node)
    builder.add_node("triage", triage_node)
    builder.add_node("prescribe", prescribe_node)
    builder.add_node("assemble", assemble_node)
    builder.add_edge(START, "measure")
    builder.add_edge("measure", "audit")
    builder.add_edge("audit", "triage")
    builder.add_conditional_edges("triage", route_after_triage, {"measure": "measure", "prescribe": "prescribe"})
    builder.add_edge("prescribe", "assemble")
    builder.add_edge("assemble", END)
    return builder.compile()


graph = _build()
