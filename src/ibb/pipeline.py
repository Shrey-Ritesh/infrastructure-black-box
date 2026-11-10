"""End-to-end streaming pipeline: sample -> validate -> window -> detect -> events -> incidents.

The same `Pipeline` object is used for live ESP32 data, CSV replays and simulator runs.
The LLM is NOT in this path: acquisition and storage keep working if the investigator is down.
"""

from __future__ import annotations

from typing import Callable, Iterable

from .config import Config
from .detection.baseline import Baseline
from .detection.events import EventDetector
from .detection.isolation import IsolationDetector
from .event_store.incidents import IncidentManager
from .features.extract import Windower
from .memory.db import Memory
from .memory.similarity import build_signature
from .preprocessing.validate import Validator
from .schema import Incident, Sample


def load_detectors(cfg: Config, mem: Memory, asset_id: str) -> tuple[Baseline | None, IsolationDetector | None]:
    b = mem.load_baseline(asset_id)
    if b is None:
        return None, None
    baseline = Baseline(stats=b["stats"], n_windows=b["n_windows"], source=b["source"])
    iforest = IsolationDetector.loads(b["model_blob"], baseline) if b.get("model_blob") else None
    return baseline, iforest


def build_asset_baseline(cfg: Config, mem: Memory, asset_id: str, experiment_ids: list[str]) -> Baseline:
    """Fit the normal-operation baseline (and Isolation Forest) from normal experiments only."""
    rows = [w.features for eid in experiment_ids for w in mem.windows(eid)
            if not w.quality.get("low_quality")]
    if len(rows) < 20:
        raise ValueError(f"only {len(rows)} usable normal windows; record more normal runs first")
    baseline = Baseline.fit(rows, cfg.thresholds["baseline"]["std_floor_fraction"], source=",".join(experiment_ids))
    ifc = cfg.thresholds.get("isolation_forest", {})
    blob = IsolationDetector.fit(rows, baseline, ifc.get("contamination", 0.01)).dumps() if ifc.get("enabled") else None
    mem.save_baseline(asset_id, baseline.stats, baseline.n_windows, baseline.source, blob)
    mem.commit()
    return baseline


class Pipeline:
    def __init__(self, cfg: Config, mem: Memory, experiment_id: str, asset_id: str,
                 baseline: Baseline | None = None, iforest: IsolationDetector | None = None,
                 ground_truth_label: str | None = None, run_detection: bool = True,
                 on_incident_closed: Callable[[Incident], None] | None = None):
        self.cfg, self.mem = cfg, mem
        self.experiment_id, self.asset_id = experiment_id, asset_id
        self.validator = Validator(cfg)
        self.windower = Windower(cfg, experiment_id)
        self.baseline = baseline
        self.iforest = iforest
        self.calibrating = baseline is None
        self.calib_s = float(cfg.thresholds["baseline"]["calibration_s"])
        self._calib_rows: list[dict] = []
        self.detector = EventDetector(cfg, baseline, experiment_id, iforest) if baseline else None
        self.incidents = IncidentManager(cfg, mem, experiment_id, asset_id, ground_truth_label)
        self.run_detection = run_detection
        self.on_incident_closed = on_incident_closed
        self._buf: list[Sample] = []
        self.first_ts: float | None = None
        self.last_ts: float | None = None
        self.n_windows = 0
        self.n_events = 0

    # ------------------------------------------------------------------
    def push(self, s: Sample) -> None:
        self.first_ts = s.ts if self.first_ts is None else self.first_ts
        self.last_ts = s.ts
        self.validator.validate(s)
        self._buf.append(s)
        if len(self._buf) >= 200:
            self._flush_measurements()
        w = self.windower.push(s)
        if w is not None:
            self._on_window(w)

    def run(self, samples: Iterable[Sample]) -> list[Incident]:
        for s in samples:
            self.push(s)
        return self.finish()

    def _flush_measurements(self) -> None:
        if self._buf:
            self.mem.insert_measurements(self.experiment_id, self._buf)
            self._buf = []

    def _on_window(self, w) -> None:
        self.mem.insert_window(w)
        self.n_windows += 1
        if not self.run_detection:
            return
        if self.calibrating:
            if not w.quality.get("low_quality"):
                self._calib_rows.append(w.features)
            if w.end - self.first_ts >= self.calib_s:
                self.baseline = Baseline.fit(self._calib_rows, self.cfg.thresholds["baseline"]["std_floor_fraction"],
                                             source=f"in-run calibration ({self.experiment_id})")
                self.detector = EventDetector(self.cfg, self.baseline, self.experiment_id, None)
                self.calibrating = False
            return
        assert self.detector is not None
        for ev, is_new in self.detector.process(w):
            self.mem.save_event(ev)
            self.n_events += int(is_new)
            self.incidents.on_event(ev, is_new, now=w.end)
        closed = self.incidents.tick(w.end, self.detector.active_events())
        if closed:
            self._finalise(closed)
        self.mem.commit()

    def _finalise(self, inc: Incident) -> None:
        evs = self.mem.events_by_ids(inc.event_ids)
        wins = self.mem.windows(self.experiment_id, inc.start_time, inc.end_time)
        sig = build_signature(evs, wins, self.baseline) if self.baseline else {}
        self.mem.save_incident(inc, signature=sig)
        self.mem.commit()
        if self.on_incident_closed:
            self.on_incident_closed(inc)

    def finish(self) -> list[Incident]:
        w = self.windower.flush()
        if w is not None:
            self._on_window(w)
        end = self.last_ts or 0.0
        if self.detector is not None:
            for ev in self.detector.close_all(end):
                self.mem.save_event(ev)
        inc = self.incidents.flush(end)
        if inc:
            self._finalise(inc)
        self._flush_measurements()
        if self.first_ts is not None:
            self.mem.finish_experiment(self.experiment_id, self.first_ts, end)
        self.mem.commit()
        return list(self.incidents.closed)


def ingest_run(cfg: Config, mem: Memory, samples: list[Sample], experiment_id: str, source: str,
               truth: dict | None = None, split: str | None = None, run_detection: bool = True,
               on_incident_closed: Callable[[Incident], None] | None = None) -> list[Incident]:
    asset_id = samples[0].asset_id if samples else cfg.asset_id
    mem.upsert_asset(asset_id, cfg.sensors["asset"].get("name", ""), cfg.sensors["asset"].get("kind", ""),
                     cfg.sensors["asset"])
    label = (truth or {}).get("label")
    mem.create_experiment(experiment_id, asset_id, source, label, truth, split)
    baseline, iforest = load_detectors(cfg, mem, asset_id) if run_detection else (None, None)
    pipe = Pipeline(cfg, mem, experiment_id, asset_id, baseline, iforest, ground_truth_label=label,
                    run_detection=run_detection, on_incident_closed=on_incident_closed)
    return pipe.run(samples)
