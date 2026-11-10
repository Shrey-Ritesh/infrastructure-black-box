"""FastAPI backend: bounded queries, investigation trigger, human review, and HTTP ingest.

Run:  ibb api   ->  http://127.0.0.1:8000/docs
"""

from __future__ import annotations

import threading
from typing import Any

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from ..agent.coordinator import investigate
from ..agent.report import render_markdown
from ..config import Config, load_config
from ..investigation_tools.knowledge import CAUSES
from ..memory.db import Memory
from ..pipeline import Pipeline, load_detectors
from ..schema import Sample

app = FastAPI(title="Infrastructure Black Box", version="0.1.0")
_lock = threading.Lock()
_state: dict[str, Any] = {}


def get_ctx() -> tuple[Config, Memory]:
    if "cfg" not in _state:
        cfg = load_config()
        _state["cfg"] = cfg
        _state["mem"] = Memory(cfg.db_path)
    return _state["cfg"], _state["mem"]


def _event_dict(e) -> dict:
    return {k: getattr(e, k) for k in ("event_id", "asset_id", "experiment_id", "start_time", "end_time", "event_type",
                                       "sensor_name", "feature", "observed_value", "baseline_value", "deviation",
                                       "detector", "score", "severity", "quality_flag", "window_ids")}


def _public_incident(inc: dict) -> dict:
    inc = dict(inc)
    inc.pop("ground_truth_label", None)  # never exposed through the API
    return inc


@app.get("/health")
def health(ctx=Depends(get_ctx)):
    cfg, mem = ctx
    return {"ok": True, "db": str(cfg.db_path), "asset_id": cfg.asset_id,
            "baseline": mem.load_baseline(cfg.asset_id) is not None}


@app.get("/latest")
def latest(ctx=Depends(get_ctx)):
    cfg, mem = ctx
    return mem.latest_measurement(cfg.asset_id) or {}


@app.get("/experiments")
def experiments(ctx=Depends(get_ctx)):
    return [{k: v for k, v in e.items() if k not in ("scenario_label", "ground_truth_json")} for e in ctx[1].experiments()]


@app.get("/experiments/{experiment_id}/measurements")
def measurements(experiment_id: str, t0: float | None = None, t1: float | None = None, max_points: int = 2000,
                 ctx=Depends(get_ctx)):
    return ctx[1].measurements(experiment_id, t0, t1, min(max_points, 20000))


@app.get("/experiments/{experiment_id}/events")
def experiment_events(experiment_id: str, ctx=Depends(get_ctx)):
    return [_event_dict(e) for e in ctx[1].events(experiment_id)]


@app.get("/incidents")
def incidents(status: str | None = None, ctx=Depends(get_ctx)):
    return [_public_incident(i) for i in ctx[1].incidents(status=status)]


@app.get("/incidents/{incident_id}")
def incident(incident_id: int, ctx=Depends(get_ctx)):
    mem = ctx[1]
    inc = mem.incident(incident_id)
    if not inc:
        raise HTTPException(404, "incident not found")
    return {"incident": _public_incident(inc), "events": [_event_dict(e) for e in mem.events_by_ids(inc["event_ids"])],
            "links": mem.event_links(inc["event_ids"]), "investigation": mem.latest_investigation(incident_id),
            "reviews": mem.reviews(incident_id)}


@app.get("/incidents/{incident_id}/report.md", response_class=PlainTextResponse)
def incident_report(incident_id: int, ctx=Depends(get_ctx)):
    mem = ctx[1]
    inc, inv = mem.incident(incident_id), mem.latest_investigation(incident_id)
    if not inc or not inv:
        raise HTTPException(404, "no investigation for this incident")
    return render_markdown(inv["report"], inc, inv)


class InvestigateBody(BaseModel):
    mode: str | None = Field(None, description="threshold | anomaly_profile | current_incident | full | llm")


@app.post("/incidents/{incident_id}/investigate")
def run_investigation(incident_id: int, body: InvestigateBody, ctx=Depends(get_ctx)):
    cfg, mem = ctx
    if not mem.incident(incident_id):
        raise HTTPException(404, "incident not found")
    baseline, _ = load_detectors(cfg, mem, cfg.asset_id)
    with _lock:
        res = investigate(cfg, mem, incident_id, baseline, mode=body.mode)
    return res


class ReviewBody(BaseModel):
    decision: str = Field(..., pattern="^(confirm|correct|inconclusive)$")
    confirmed_cause: str | None = None
    reviewer: str = "technician"
    note: str = ""
    action_taken: str | None = None
    outcome: str | None = None


@app.post("/incidents/{incident_id}/review")
def review(incident_id: int, body: ReviewBody, ctx=Depends(get_ctx)):
    cfg, mem = ctx
    if body.confirmed_cause and body.confirmed_cause not in CAUSES:
        raise HTTPException(422, f"confirmed_cause must be one of {CAUSES}")
    inv = mem.latest_investigation(incident_id)
    with _lock:
        try:
            rid = mem.add_review(incident_id, body.decision, body.confirmed_cause, body.reviewer, body.note,
                                 inv["investigation_id"] if inv else None)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        if body.action_taken:
            mem.add_maintenance(cfg.asset_id, body.note, body.action_taken, body.outcome or "", incident_id, body.reviewer)
        mem.commit()
    return {"review_id": rid}


class MaintenanceBody(BaseModel):
    note: str
    action_taken: str = ""
    outcome: str = ""
    incident_id: int | None = None
    author: str = "technician"


@app.post("/maintenance")
def add_maintenance(body: MaintenanceBody, ctx=Depends(get_ctx)):
    cfg, mem = ctx
    with _lock:
        aid = mem.add_maintenance(cfg.asset_id, body.note, body.action_taken, body.outcome, body.incident_id, body.author)
        mem.commit()
    return {"action_id": aid}


# ---------------------------------------------------------------- HTTP ingest (ESP32 over Wi-Fi, optional)
class StartBody(BaseModel):
    experiment_id: str
    label: str | None = None
    notes: str = ""


class PacketBody(BaseModel):
    ts: float
    seq: int
    vib_rms: float | None = None
    vib_peak: float | None = None
    current_a: float | None = None
    temp_c: float | None = None
    rpm: float | None = None
    flow_lpm: float | None = None
    flags: int = 0


@app.post("/ingest/start")
def ingest_start(body: StartBody, ctx=Depends(get_ctx)):
    cfg, mem = ctx
    with _lock:
        if "pipe" in _state:
            _state.pop("pipe").finish()
        mem.upsert_asset(cfg.asset_id, cfg.sensors["asset"].get("name", ""), cfg.sensors["asset"].get("kind", ""))
        mem.create_experiment(body.experiment_id, cfg.asset_id, "http", body.label,
                              {"label": body.label, "source": "bench", "notes": body.notes}, "live")
        baseline, iforest = load_detectors(cfg, mem, cfg.asset_id)
        pipe = Pipeline(cfg, mem, body.experiment_id, cfg.asset_id, baseline, iforest, body.label)
        pipe.on_incident_closed = lambda inc: investigate(cfg, mem, inc.incident_id, pipe.baseline)
        _state["pipe"] = pipe
    return {"ok": True}


@app.post("/ingest/packets")
def ingest_packets(packets: list[PacketBody], ctx=Depends(get_ctx)):
    cfg, _ = ctx
    if "pipe" not in _state:
        raise HTTPException(409, "call /ingest/start first")
    with _lock:
        for p in packets:
            d = p.model_dump()
            _state["pipe"].push(Sample(ts=d.pop("ts"), seq=d.pop("seq"), asset_id=cfg.asset_id,
                                       flags=d.pop("flags"), values=d))
    return {"accepted": len(packets)}


@app.post("/ingest/stop")
def ingest_stop():
    with _lock:
        if "pipe" not in _state:
            return {"incidents": []}
        incs = _state.pop("pipe").finish()
    return {"incidents": [i.incident_id for i in incs]}
