"""Infrastructure Memory - SQLite schema and repository.

Three kinds of memory (concept doc section 7):
  operational : experiments (runs), feature windows, process events, baselines
  incident    : events, event_links, incidents, incident_events, incident_links
  diagnostic  : investigations, diagnoses (AI hypotheses), reviews, maintenance_actions (human-verified
                outcomes) and commands (fixes a human approved). Findings are kept apart from hypotheses.

Raw telemetry (~50 MB per simulated hour) is not copied here: windows keep the one-minute mean of every signal.
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Iterable

from ..schema import Event, FeatureWindow, Incident
from .similarity import build_signature

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS assets (
    asset_id TEXT PRIMARY KEY,
    name TEXT, kind TEXT, config_json TEXT
);

CREATE TABLE IF NOT EXISTS experiments (
    experiment_id TEXT PRIMARY KEY,
    asset_id TEXT NOT NULL REFERENCES assets(asset_id),
    source TEXT,                 -- simulator | mqtt | replay
    scenario_label TEXT,         -- ground truth label (never shown to the investigator)
    ground_truth_json TEXT,
    split TEXT,                  -- train | test | live
    started_at REAL, ended_at REAL,
    notes TEXT
);

CREATE TABLE IF NOT EXISTS process_events (      -- plant facts (heats, slabs, coils, phases), not detections
    id INTEGER PRIMARY KEY,
    experiment_id TEXT NOT NULL REFERENCES experiments(experiment_id) ON DELETE CASCADE,
    unit TEXT, ts REAL, event TEXT,
    heat_id TEXT, ladle_id TEXT, slab_id TEXT, coil_id TEXT,
    data_json TEXT
);
CREATE INDEX IF NOT EXISTS ix_pe_exp ON process_events(experiment_id, ts);

CREATE TABLE IF NOT EXISTS commands (            -- fixes approved by a human, sent to the plant
    command_id INTEGER PRIMARY KEY,
    experiment_id TEXT NOT NULL REFERENCES experiments(experiment_id) ON DELETE CASCADE,
    incident_id INTEGER REFERENCES incidents(incident_id) ON DELETE CASCADE,
    command_json TEXT NOT NULL,
    status TEXT NOT NULL,        -- approved -> sent -> accepted -> applied | rejected
    detail TEXT, approved_by TEXT, created_at REAL
);

CREATE TABLE IF NOT EXISTS feature_windows (
    window_id INTEGER PRIMARY KEY,
    experiment_id TEXT NOT NULL REFERENCES experiments(experiment_id) ON DELETE CASCADE,
    asset_id TEXT NOT NULL,
    window_start REAL NOT NULL, window_end REAL NOT NULL,
    signals_json TEXT NOT NULL,
    features_json TEXT NOT NULL,
    quality_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_fw_exp ON feature_windows(experiment_id, asset_id, window_start);

CREATE TABLE IF NOT EXISTS baselines (
    asset_id TEXT PRIMARY KEY,
    stats_json TEXT NOT NULL,
    n_windows INTEGER, source TEXT, created_at REAL
);

CREATE TABLE IF NOT EXISTS events (
    event_id INTEGER PRIMARY KEY,
    asset_id TEXT NOT NULL, experiment_id TEXT NOT NULL REFERENCES experiments(experiment_id) ON DELETE CASCADE,
    start_time REAL NOT NULL, end_time REAL,
    event_type TEXT NOT NULL, component TEXT, feature TEXT,
    observed_value REAL, baseline_value REAL, deviation REAL,
    detector TEXT, score REAL, severity TEXT,
    window_ids_json TEXT, details_json TEXT
);
CREATE INDEX IF NOT EXISTS ix_events_exp ON events(experiment_id, start_time);

CREATE TABLE IF NOT EXISTS event_links (
    source_event_id INTEGER NOT NULL REFERENCES events(event_id) ON DELETE CASCADE,
    target_event_id INTEGER NOT NULL REFERENCES events(event_id) ON DELETE CASCADE,
    relation_type TEXT NOT NULL,   -- PRECEDED_BY | CO_OCCURRED_WITH
    confidence REAL, evidence_note TEXT,
    PRIMARY KEY (source_event_id, target_event_id, relation_type)
);

CREATE TABLE IF NOT EXISTS incidents (
    incident_id INTEGER PRIMARY KEY,
    asset_id TEXT NOT NULL, experiment_id TEXT REFERENCES experiments(experiment_id) ON DELETE CASCADE,
    start_time REAL, end_time REAL,
    severity TEXT, status TEXT, trigger TEXT,
    ground_truth_label TEXT,      -- from experiment log; hidden from the investigator
    confirmed_cause TEXT,         -- set ONLY by human review
    signature_json TEXT,
    created_at REAL
);

CREATE TABLE IF NOT EXISTS incident_events (
    incident_id INTEGER NOT NULL REFERENCES incidents(incident_id) ON DELETE CASCADE,
    event_id INTEGER NOT NULL REFERENCES events(event_id) ON DELETE CASCADE,
    PRIMARY KEY (incident_id, event_id)   -- PART_OF_INCIDENT
);

CREATE TABLE IF NOT EXISTS incident_links (
    source_incident_id INTEGER NOT NULL REFERENCES incidents(incident_id) ON DELETE CASCADE,
    target_incident_id INTEGER NOT NULL REFERENCES incidents(incident_id) ON DELETE CASCADE,
    relation_type TEXT NOT NULL,  -- SIMILAR_TO
    score REAL,
    PRIMARY KEY (source_incident_id, target_incident_id, relation_type)
);

CREATE TABLE IF NOT EXISTS investigations (
    investigation_id INTEGER PRIMARY KEY,
    incident_id INTEGER NOT NULL REFERENCES incidents(incident_id) ON DELETE CASCADE,
    mode TEXT, model_version TEXT, verdict TEXT,
    report_json TEXT, tool_trace_json TEXT, validation_json TEXT,
    duration_s REAL, created_at REAL
);

CREATE TABLE IF NOT EXISTS diagnoses (
    diagnosis_id INTEGER PRIMARY KEY,
    incident_id INTEGER NOT NULL REFERENCES incidents(incident_id) ON DELETE CASCADE,
    investigation_id INTEGER REFERENCES investigations(investigation_id) ON DELETE CASCADE,
    candidate_cause TEXT, rank INTEGER,
    supporting_event_ids TEXT, contradicting_event_ids TEXT,
    confidence REAL, status TEXT,   -- hypothesis | confirmed | rejected
    rationale TEXT, model_version TEXT, created_at REAL
);

CREATE TABLE IF NOT EXISTS reviews (
    review_id INTEGER PRIMARY KEY,
    incident_id INTEGER NOT NULL REFERENCES incidents(incident_id) ON DELETE CASCADE,
    investigation_id INTEGER REFERENCES investigations(investigation_id) ON DELETE SET NULL,
    decision TEXT NOT NULL,        -- confirm | correct | inconclusive
    confirmed_cause TEXT, reviewer TEXT, note TEXT, ts REAL
);

CREATE TABLE IF NOT EXISTS maintenance_actions (
    action_id INTEGER PRIMARY KEY,
    incident_id INTEGER REFERENCES incidents(incident_id) ON DELETE SET NULL,
    asset_id TEXT NOT NULL,
    ts REAL, note TEXT, action_taken TEXT, outcome TEXT, author TEXT
);
"""


def _j(x: Any) -> str:
    return json.dumps(x, default=float)


def _uj(s: str | None, default: Any = None) -> Any:
    return json.loads(s) if s else default


class Memory:
    """Thin repository over SQLite. Everything the agent may read goes through methods here."""

    def __init__(self, path: Path | str):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    def commit(self) -> None:
        self.conn.commit()

    def _q(self, sql: str, args: Iterable = ()) -> list[sqlite3.Row]:
        return self.conn.execute(sql, tuple(args)).fetchall()

    # ------------------------------------------------------------------ assets & experiments
    def upsert_asset(self, asset_id: str, name: str = "", kind: str = "", config: dict | None = None) -> None:
        self.conn.execute(
            "INSERT INTO assets(asset_id,name,kind,config_json) VALUES(?,?,?,?) "
            "ON CONFLICT(asset_id) DO UPDATE SET name=excluded.name, kind=excluded.kind, config_json=excluded.config_json",
            (asset_id, name, kind, _j(config or {})),
        )

    def create_experiment(self, experiment_id: str, asset_id: str, source: str, scenario_label: str | None = None,
                          ground_truth: dict | None = None, split: str | None = None, notes: str = "",
                          replace: bool = True) -> None:
        if replace:
            self.delete_experiment(experiment_id)
        self.conn.execute(
            "INSERT INTO experiments(experiment_id,asset_id,source,scenario_label,ground_truth_json,split,started_at,notes)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (experiment_id, asset_id, source, scenario_label, _j(ground_truth or {}), split, None, notes),
        )

    def delete_experiment(self, experiment_id: str) -> None:
        self.conn.execute("DELETE FROM experiments WHERE experiment_id=?", (experiment_id,))

    def finish_experiment(self, experiment_id: str, started_at: float, ended_at: float) -> None:
        self.conn.execute("UPDATE experiments SET started_at=?, ended_at=? WHERE experiment_id=?",
                          (started_at, ended_at, experiment_id))

    def experiments(self, split: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM experiments", []
        if split:
            sql, args = sql + " WHERE split=?", [split]
        return [dict(r) for r in self._q(sql + " ORDER BY started_at", args)]

    def experiment(self, experiment_id: str) -> dict | None:
        r = self._q("SELECT * FROM experiments WHERE experiment_id=?", [experiment_id])
        return dict(r[0]) if r else None

    # ------------------------------------------------------------------ operational memory
    def insert_windows(self, windows: list[FeatureWindow]) -> None:
        for w in windows:
            w.window_id = self.conn.execute(
                "INSERT INTO feature_windows(experiment_id,asset_id,window_start,window_end,signals_json,features_json,"
                "quality_json) VALUES(?,?,?,?,?,?,?)",
                (w.experiment_id, w.asset_id, w.start, w.end, _j(w.signals), _j(w.features), _j(w.quality))).lastrowid

    def windows(self, experiment_id: str, asset_id: str | None = None, t0: float | None = None,
                t1: float | None = None, limit: int | None = None) -> list[FeatureWindow]:
        """Oldest first. `limit` keeps the most recent ones."""
        sql, args = "SELECT * FROM feature_windows WHERE experiment_id=?", [experiment_id]
        if asset_id:
            sql += " AND asset_id=?"; args.append(asset_id)
        if t0 is not None:
            sql += " AND window_end>?"; args.append(t0)
        if t1 is not None:
            sql += " AND window_start<?"; args.append(t1)
        sql += " ORDER BY window_start DESC"
        if limit:
            sql += " LIMIT ?"; args.append(limit)
        return [self._row_window(r) for r in reversed(self._q(sql, args))]

    def windows_by_ids(self, ids: list[int]) -> list[FeatureWindow]:
        qs = ",".join("?" * len(ids))
        return [self._row_window(r) for r in self._q(f"SELECT * FROM feature_windows WHERE window_id IN ({qs}) "
                                                     "ORDER BY window_start", ids)] if ids else []

    @staticmethod
    def _row_window(r: sqlite3.Row) -> FeatureWindow:
        return FeatureWindow(r["window_id"], r["experiment_id"], r["asset_id"], r["window_start"], r["window_end"],
                             _uj(r["signals_json"], {}), _uj(r["features_json"], {}), _uj(r["quality_json"], {}))

    def insert_process_events(self, experiment_id: str, rows: list[dict]) -> None:
        self.conn.executemany(
            "INSERT INTO process_events(experiment_id,unit,ts,event,heat_id,ladle_id,slab_id,coil_id,data_json)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            [(experiment_id, r["unit"], r["ts"], r["event"], *(r["material"].get(k) for k in
              ("heat_id", "ladle_id", "slab_id", "coil_id")), _j(r["data"])) for r in rows])

    def process_events(self, experiment_id: str, unit: str | None = None, t0: float | None = None,
                       t1: float | None = None, material_id: str | None = None, limit: int = 100) -> list[dict]:
        sql, args = "SELECT * FROM process_events WHERE experiment_id=?", [experiment_id]
        if unit:
            sql += " AND unit=?"; args.append(unit)
        if t0 is not None:
            sql += " AND ts>=?"; args.append(t0)
        if t1 is not None:
            sql += " AND ts<=?"; args.append(t1)
        if material_id:
            sql += " AND ? IN (heat_id, ladle_id, slab_id, coil_id)"; args.append(material_id)
        rows = [dict(r) for r in self._q(sql + " ORDER BY ts DESC, id DESC LIMIT ?", [*args, limit])]
        for r in rows:
            r["data"] = _uj(r.pop("data_json"), {})
        return rows[::-1]

    def save_baseline(self, asset_id: str, stats: dict, n_windows: int, source: str) -> None:
        self.conn.execute("INSERT OR REPLACE INTO baselines(asset_id,stats_json,n_windows,source,created_at) "
                          "VALUES(?,?,?,?,?)", (asset_id, _j(stats), n_windows, source, time.time()))

    def load_baseline(self, asset_id: str) -> dict | None:
        r = self._q("SELECT * FROM baselines WHERE asset_id=?", [asset_id])
        return {**_uj(r[0]["stats_json"]), "n_windows": r[0]["n_windows"], "source": r[0]["source"]} if r else None

    # ------------------------------------------------------------------ incident memory
    def save_event(self, e: Event) -> int:
        vals = (e.asset_id, e.experiment_id, e.start_time, e.end_time, e.event_type, e.component, e.feature,
                e.observed_value, e.baseline_value, e.deviation, e.detector, e.score, e.severity,
                _j([w for w in e.window_ids if w is not None]), _j(e.details))
        if e.event_id is None:
            cur = self.conn.execute(
                "INSERT INTO events(asset_id,experiment_id,start_time,end_time,event_type,component,feature,"
                "observed_value,baseline_value,deviation,detector,score,severity,window_ids_json,details_json)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", vals)
            e.event_id = cur.lastrowid
        else:
            self.conn.execute(
                "UPDATE events SET asset_id=?,experiment_id=?,start_time=?,end_time=?,event_type=?,component=?,"
                "feature=?,observed_value=?,baseline_value=?,deviation=?,detector=?,score=?,severity=?,"
                "window_ids_json=?,details_json=? WHERE event_id=?", (*vals, e.event_id))
        return e.event_id

    @staticmethod
    def _row_event(r: sqlite3.Row) -> Event:
        return Event(r["event_id"], r["asset_id"], r["experiment_id"], r["start_time"], r["end_time"], r["event_type"],
                     r["component"], r["feature"], r["observed_value"], r["baseline_value"], r["deviation"],
                     r["detector"], r["score"], r["severity"], _uj(r["window_ids_json"], []),
                     _uj(r["details_json"], {}))

    def events(self, experiment_id: str | None = None, asset_id: str | None = None, t0: float | None = None,
               t1: float | None = None) -> list[Event]:
        sql, args = "SELECT * FROM events WHERE 1=1", []
        if experiment_id:
            sql += " AND experiment_id=?"; args.append(experiment_id)
        if asset_id:
            sql += " AND asset_id=?"; args.append(asset_id)
        if t0 is not None:
            sql += " AND COALESCE(end_time, 1e18)>=?"; args.append(t0)
        if t1 is not None:
            sql += " AND start_time<=?"; args.append(t1)
        return [self._row_event(r) for r in self._q(sql + " ORDER BY start_time, event_id", args)]

    def events_by_ids(self, ids: list[int]) -> list[Event]:
        if not ids:
            return []
        qs = ",".join("?" * len(ids))
        return [self._row_event(r) for r in self._q(f"SELECT * FROM events WHERE event_id IN ({qs}) "
                                                     "ORDER BY start_time, event_id", ids)]

    def add_event_link(self, src: int, dst: int, relation: str, confidence: float = 1.0, note: str = "") -> None:
        self.conn.execute("INSERT OR REPLACE INTO event_links VALUES(?,?,?,?,?)", (src, dst, relation, confidence, note))

    def event_links(self, event_ids: list[int]) -> list[dict]:
        if not event_ids:
            return []
        qs = ",".join("?" * len(event_ids))
        return [dict(r) for r in self._q(f"SELECT * FROM event_links WHERE source_event_id IN ({qs})", event_ids)]

    def save_incident(self, inc: Incident) -> int:
        """Status and confirmed cause are set by investigation/review (possibly in another process), never here."""
        if inc.incident_id is None:
            inc.incident_id = self.conn.execute(
                "INSERT INTO incidents(asset_id,experiment_id,start_time,end_time,severity,status,trigger,"
                "ground_truth_label,signature_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (inc.asset_id, inc.experiment_id, inc.start_time, inc.end_time, inc.severity, inc.status, inc.trigger,
                 inc.ground_truth_label, "{}", time.time())).lastrowid
        for eid in inc.event_ids:
            self.conn.execute("INSERT OR IGNORE INTO incident_events VALUES(?,?)", (inc.incident_id, eid))
        self.conn.execute("UPDATE incidents SET start_time=?,end_time=?,severity=?,signature_json=? WHERE incident_id=?",
                          (inc.start_time, inc.end_time, inc.severity, _j(build_signature(self.events_by_ids(inc.event_ids))),
                           inc.incident_id))
        return inc.incident_id

    def incident(self, incident_id: int) -> dict | None:
        r = self._q("SELECT * FROM incidents WHERE incident_id=?", [incident_id])
        if not r:
            return None
        d = dict(r[0])
        d["signature"] = _uj(d.pop("signature_json"), {})
        d["event_ids"] = [x["event_id"] for x in self._q(
            "SELECT ie.event_id FROM incident_events ie JOIN events e USING(event_id) WHERE incident_id=? "
            "ORDER BY e.start_time, e.event_id", [incident_id])]
        return d

    def incidents(self, asset_id: str | None = None, status: str | None = None,
                  experiment_ids: list[str] | None = None) -> list[dict]:
        sql, args = "SELECT incident_id FROM incidents WHERE 1=1", []
        if asset_id:
            sql += " AND asset_id=?"; args.append(asset_id)
        if status:
            sql += " AND status=?"; args.append(status)
        if experiment_ids is not None:
            if not experiment_ids:
                return []
            sql += f" AND experiment_id IN ({','.join('?' * len(experiment_ids))})"; args += experiment_ids
        return [self.incident(r["incident_id"]) for r in self._q(sql + " ORDER BY incident_id DESC", args)]

    def set_incident_status(self, incident_id: int, status: str, confirmed_cause: str | None = None) -> None:
        self.conn.execute("UPDATE incidents SET status=?, confirmed_cause=COALESCE(?, confirmed_cause) "
                          "WHERE incident_id=?", (status, confirmed_cause, incident_id))

    def add_incident_link(self, src: int, dst: int, relation: str, score: float) -> None:
        self.conn.execute("INSERT OR REPLACE INTO incident_links VALUES(?,?,?,?)", (src, dst, relation, score))

    # ------------------------------------------------------------------ diagnostic memory
    def save_investigation(self, incident_id: int, mode: str, model_version: str, verdict: str, report: dict,
                           trace: list, validation: dict, duration_s: float) -> int:
        cur = self.conn.execute(
            "INSERT INTO investigations(incident_id,mode,model_version,verdict,report_json,tool_trace_json,"
            "validation_json,duration_s,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (incident_id, mode, model_version, verdict, _j(report), _j(trace), _j(validation), duration_s, time.time()))
        inv_id = cur.lastrowid
        for h in report.get("hypotheses", []):
            self.conn.execute(
                "INSERT INTO diagnoses(incident_id,investigation_id,candidate_cause,rank,supporting_event_ids,"
                "contradicting_event_ids,confidence,status,rationale,model_version,created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (incident_id, inv_id, h["cause"], h["rank"], _j(h.get("supporting_event_ids", [])),
                 _j(h.get("contradicting_event_ids", [])), h.get("confidence"), "hypothesis", h.get("reasoning", ""),
                 model_version, time.time()))
        return inv_id

    def investigations(self, incident_id: int) -> list[dict]:
        out = []
        for r in self._q("SELECT * FROM investigations WHERE incident_id=? ORDER BY created_at DESC", [incident_id]):
            d = dict(r)
            d["report"] = _uj(d.pop("report_json"), {})
            d["tool_trace"] = _uj(d.pop("tool_trace_json"), [])
            d["validation"] = _uj(d.pop("validation_json"), {})
            out.append(d)
        return out

    def latest_investigation(self, incident_id: int) -> dict | None:
        inv = self.investigations(incident_id)
        return inv[0] if inv else None

    def add_review(self, incident_id: int, decision: str, confirmed_cause: str | None, reviewer: str, note: str,
                   investigation_id: int | None = None) -> int:
        if decision not in ("confirm", "correct", "inconclusive"):
            raise ValueError("decision must be confirm | correct | inconclusive")
        if decision in ("confirm", "correct") and not confirmed_cause:
            raise ValueError("confirm/correct requires confirmed_cause")
        cur = self.conn.execute(
            "INSERT INTO reviews(incident_id,investigation_id,decision,confirmed_cause,reviewer,note,ts)"
            " VALUES(?,?,?,?,?,?,?)", (incident_id, investigation_id, decision, confirmed_cause, reviewer, note, time.time()))
        status = {"confirm": "confirmed", "correct": "corrected", "inconclusive": "inconclusive"}[decision]
        self.conn.execute("UPDATE incidents SET status=?, confirmed_cause=? WHERE incident_id=?",
                          (status, confirmed_cause if decision != "inconclusive" else None, incident_id))
        if investigation_id is not None and confirmed_cause:
            self.conn.execute("UPDATE diagnoses SET status=CASE WHEN candidate_cause=? THEN 'confirmed' ELSE 'rejected' END "
                              "WHERE investigation_id=?", (confirmed_cause, investigation_id))
        return cur.lastrowid

    def reviews(self, incident_id: int) -> list[dict]:
        return [dict(r) for r in self._q("SELECT * FROM reviews WHERE incident_id=? ORDER BY ts", [incident_id])]

    def add_maintenance(self, asset_id: str, note: str, action_taken: str = "", outcome: str = "",
                        incident_id: int | None = None, author: str = "", ts: float | None = None) -> int:
        cur = self.conn.execute(
            "INSERT INTO maintenance_actions(incident_id,asset_id,ts,note,action_taken,outcome,author) VALUES(?,?,?,?,?,?,?)",
            (incident_id, asset_id, ts or time.time(), note, action_taken, outcome, author))
        return cur.lastrowid

    def maintenance(self, asset_id: str, before_ts: float | None = None, limit: int = 20) -> list[dict]:
        sql, args = "SELECT * FROM maintenance_actions WHERE asset_id=?", [asset_id]
        if before_ts is not None:
            sql += " AND ts<=?"; args.append(before_ts)
        return [dict(r) for r in self._q(sql + " ORDER BY ts DESC LIMIT ?", [*args, limit])]

    # ------------------------------------------------------------------ approved fixes
    def add_command(self, experiment_id: str, incident_id: int, command: dict, approved_by: str) -> int:
        return self.conn.execute(
            "INSERT INTO commands(experiment_id,incident_id,command_json,status,approved_by,created_at) VALUES(?,?,?,?,?,?)",
            (experiment_id, incident_id, _j(command), "approved", approved_by, time.time())).lastrowid

    def commands(self, experiment_id: str | None = None, incident_id: int | None = None,
                 status: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM commands WHERE 1=1", []
        for col, v in (("experiment_id", experiment_id), ("incident_id", incident_id), ("status", status)):
            if v is not None:
                sql += f" AND {col}=?"; args.append(v)
        rows = [dict(r) for r in self._q(sql + " ORDER BY command_id", args)]
        for r in rows:
            r["command"] = _uj(r.pop("command_json"))
        return rows

    def set_command_status(self, command_id: int, status: str, detail: str = "") -> None:
        self.conn.execute("UPDATE commands SET status=?, detail=? WHERE command_id=?", (status, detail, command_id))
