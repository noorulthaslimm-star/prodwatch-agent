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
from prodwatch.scoring import score
from prodwatch.report import render_report
from prodwatch.prompts import TRIAGE_SYSTEM, PRESCRIBE_SYSTEM

_ROOT = os.path.dirname(os.path.abspath(__file__))
_MODEL = os.environ.get("PRODWATCH_MODEL", "gpt-4o-mini-2024-07-18")


# ---------- I/O contract (UiPath introspects these) -----------------------
class AgentInput(BaseModel):
    url: str = Field(..., description="The URL to investigate, e.g. https://example.com")
    max_attempts: int = Field(2, description="Max measurement attempts for the agentic re-check")


class AgentOutput(BaseModel):
    blast_score: int = 0
    verdict: str = ""
    critical: bool = False
    performance_score: int = 0
    summary: str = ""
    report_path: Optional[str] = None
    report_html: str = ""


class State(BaseModel):
    url: str = ""
    max_attempts: int = 2
    attempts: int = 0
    metrics: Optional[dict] = None
    scores: Optional[dict] = None
    decision: str = "PROCEED"
    decision_reason: str = ""
    ai_html: str = ""
    # mirrored outputs
    blast_score: int = 0
    verdict: str = ""
    critical: bool = False
    performance_score: int = 0
    summary: str = ""
    report_path: Optional[str] = None
    report_html: str = ""


# ---------- LLM (UiPath LLM Gateway, no separate key) ---------------------
def _get_llm(temperature: float = 0.2):
    from uipath_langchain.chat import UiPathChat
    return UiPathChat(model=_MODEL, temperature=temperature)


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


def _parse_decision(text: str):
    try:
        obj = json.loads(_strip_fences(text))
        d = str(obj.get("decision", "")).upper()
        if d in ("CONFIRM", "PROCEED"):
            return d, str(obj.get("reason", ""))[:160]
    except Exception:
        pass
    up = text.upper()
    return ("CONFIRM" if "CONFIRM" in up and "PROCEED" not in up else "PROCEED"), "heuristic parse"


def _worst(scores, classes):
    return [r for r in scores.get("resources", []) if r["toxicity"] in classes][:10]


# ---------- nodes ----------------------------------------------------------
def measure_node(state: State) -> dict:
    metrics = measure_page(state.url)
    scores = score(metrics, _load_baseline(state.url))
    f = scores.get("forensics", {})
    return {
        "metrics": metrics, "scores": scores, "attempts": state.attempts + 1,
        "blast_score": scores.get("blast", {}).get("score", 0),
        "verdict": scores.get("blast", {}).get("verdict", ""),
        "critical": scores.get("critical", False),
        "performance_score": f.get("performance_score", 0),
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
    try:
        payload = json.dumps({
            "url": scores.get("url"),
            "forensics": scores.get("forensics"),
            "blast": scores.get("blast"),
            "summary": scores.get("summary"),
            "worst_resources": _worst(scores, ("Dead", "Toxic", "Sluggish")),
        }, default=str)
        resp = _get_llm(0.3).invoke([SystemMessage(PRESCRIBE_SYSTEM), HumanMessage(payload)])
        ai_html = _strip_fences(getattr(resp, "content", str(resp)))
        return {"ai_html": ai_html, "summary": _first_text(ai_html)}
    except Exception as e:
        b = scores.get("blast", {})
        return {
            "ai_html": (f'<div class="fix-card"><b>AI prescription unavailable</b>'
                        f'<p class="muted">{type(e).__name__}: {e}. The deterministic report above is complete.</p></div>'),
            "summary": f'{b.get("verdict","")} (blast {b.get("score",0)}/100); AI narrative unavailable.',
        }


def assemble_node(state: State) -> dict:
    now = datetime.datetime.now()
    scores = state.scores or {}
    report_html = render_report(scores, state.ai_html, state.url, now.strftime("%Y-%m-%d %H:%M:%S"))
    report_path = None
    try:
        outdir = os.path.join(_ROOT, "Output")
        os.makedirs(outdir, exist_ok=True)
        report_path = os.path.join(outdir, "report_" + now.strftime("%Y%m%d_%H%M%S") + ".html")
        with open(report_path, "w", encoding="utf-8") as fh:
            fh.write(report_html)
        _save_baseline(state.url, scores.get("new_baseline"))
    except Exception:
        report_path = None
    return {"report_html": report_html, "report_path": report_path}


# ---------- graph ----------------------------------------------------------
def _build():
    try:
        builder = StateGraph(State, input=AgentInput, output=AgentOutput)
    except TypeError:  # newer langgraph kwarg names
        builder = StateGraph(State, input_schema=AgentInput, output_schema=AgentOutput)
    builder.add_node("measure", measure_node)
    builder.add_node("triage", triage_node)
    builder.add_node("prescribe", prescribe_node)
    builder.add_node("assemble", assemble_node)
    builder.add_edge(START, "measure")
    builder.add_edge("measure", "triage")
    builder.add_conditional_edges("triage", route_after_triage, {"measure": "measure", "prescribe": "prescribe"})
    builder.add_edge("prescribe", "assemble")
    builder.add_edge("assemble", END)
    return builder.compile()


graph = _build()
