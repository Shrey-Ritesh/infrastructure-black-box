"""FastAPI backend: read incidents, run investigations, record reviews, approve fixes.

Run:  ibb api   ->  http://127.0.0.1:8000/docs
"""

from __future__ import annotations

import threading
from dataclasses import asdict
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from ..agent.coordinator import investigate
from ..agent.report import render_markdown
from ..config import Config, load_config
from ..investigation_tools.knowledge import causes_for
from ..memory.db import Memory
from ..pipeline import approve_fix, load_baseline
from ..schema import UNITS, asset_id, unit_of

app = FastAPI(title="Infrastructure Black Box - steel plant", version="0.2.0")
_lock = threading.Lock()
_state: dict[str, Any] = {}


def get_ctx() -> tuple[Config, Memory]:
    if "cfg" not in _state:
        _state["cfg"] = load_config()
        _state["mem"] = Memory(_state["cfg"].db_path)
    return _state["cfg"], _state["mem"]


def _public(inc: dict) -> dict:
    return {k: v for k, v in inc.items() if k != "ground_truth_label"}      # the answers are never exposed


def _incident(mem: Memory, incident_id: int) -> dict:
    inc = mem.incident(incident_id)
    if not inc:
        raise HTTPException(404, "incident not found")
    return inc


@app.get("/health")
def health(ctx=Depends(get_ctx)):
    cfg, mem = ctx
    return {"ok": True, "plant_id": cfg.plant_id,
            "baseline": {u: mem.load_baseline(asset_id(cfg.plant_id, u)) is not None for u in UNITS}}


@app.get("/runs")
def runs(ctx=Depends(get_ctx)):
    return [{k: v for k, v in e.items() if k not in ("scenario_label", "ground_truth_json")}
            for e in ctx[1].experiments(split="live")]


@app.get("/runs/{experiment_id}/latest")
def latest(experiment_id: str, ctx=Depends(get_ctx)):
    cfg, mem = ctx
    out = {}
    for u in UNITS:
        w = mem.windows(experiment_id, asset_id(cfg.plant_id, u), limit=1)
        out[u] = {"ts": w[0].end, "signals": w[0].signals, "indicators": w[0].features} if w else None
    return out


@app.get("/incidents")
def incidents(status: str | None = None, ctx=Depends(get_ctx)):
    return [_public(i) for i in ctx[1].incidents(status=status)]


@app.get("/incidents/{incident_id}")
def incident(incident_id: int, ctx=Depends(get_ctx)):
    mem = ctx[1]
    inc = _incident(mem, incident_id)
    return {"incident": _public(inc), "events": [asdict(e) for e in mem.events_by_ids(inc["event_ids"])],
            "links": mem.event_links(inc["event_ids"]), "investigation": mem.latest_investigation(incident_id),
            "reviews": mem.reviews(incident_id), "commands": mem.commands(incident_id=incident_id)}


@app.get("/incidents/{incident_id}/report.md", response_class=PlainTextResponse)
def incident_report(incident_id: int, ctx=Depends(get_ctx)):
    mem = ctx[1]
    inc, inv = _incident(mem, incident_id), mem.latest_investigation(incident_id)
    if not inv:
        raise HTTPException(404, "not investigated yet")
    return render_markdown(inv["report"], inc, inv)


class InvestigateBody(BaseModel):
    mode: Literal["threshold", "anomaly_profile", "current_incident", "full", "llm"] | None = None


@app.post("/incidents/{incident_id}/investigate")
def run_investigation(incident_id: int, body: InvestigateBody, ctx=Depends(get_ctx)):
    cfg, mem = ctx
    inc = _incident(mem, incident_id)
    with _lock:
        return investigate(cfg, mem, incident_id, load_baseline(mem, inc["asset_id"]), mode=body.mode)


class ReviewBody(BaseModel):
    decision: Literal["confirm", "correct", "inconclusive"]
    confirmed_cause: str | None = None
    reviewer: str = "engineer"
    note: str = ""


@app.post("/incidents/{incident_id}/review")
def review(incident_id: int, body: ReviewBody, ctx=Depends(get_ctx)):
    mem = ctx[1]
    possible = causes_for(unit_of(_incident(mem, incident_id)["asset_id"]))
    if body.confirmed_cause and body.confirmed_cause not in possible:
        raise HTTPException(422, f"confirmed_cause must be one of {possible}")
    inv = mem.latest_investigation(incident_id)
    with _lock:
        try:
            rid = mem.add_review(incident_id, body.decision, body.confirmed_cause, body.reviewer, body.note,
                                 inv["investigation_id"] if inv else None)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        mem.commit()
    return {"review_id": rid}


class ApproveBody(BaseModel):
    approved_by: str


@app.post("/incidents/{incident_id}/approve-fix")
def approve(incident_id: int, body: ApproveBody, ctx=Depends(get_ctx)):
    mem = ctx[1]
    _incident(mem, incident_id)
    with _lock:
        try:
            return {"command_ids": approve_fix(mem, incident_id, body.approved_by)}
        except ValueError as e:
            raise HTTPException(409, str(e)) from e
