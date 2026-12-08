"""Investigation entry point: picks the investigator, validates, stores and renders the report."""

from __future__ import annotations

import time
from pathlib import Path

from ..config import Config
from ..detection.baseline import Baseline
from ..memory.db import Memory
from ..investigation_tools.knowledge import propose_fix
from ..investigation_tools.tools import InvestigationTools, ToolContext
from ..ml.classifier import MODEL_FILE, predict_incident
from ..schema import unit_of
from .deterministic import MODES, investigate_deterministic
from .report import render_markdown, validate_report

DETERMINISTIC_VERSION = "deterministic-steel-v1"


def investigate(cfg: Config, mem: Memory, incident_id: int, baseline: Baseline | None, mode: str | None = None,
                history_experiment_ids: set[str] | None = None, write_markdown: bool = True,
                llm_client=None) -> dict:
    """Run an investigation and store it. mode: threshold|anomaly_profile|current_incident|full|llm.

    Default mode comes from configs/settings.yaml (agent.provider: deterministic -> full, anthropic -> llm).
    Returns the stored investigation (dict with report, verdict, trace, ...).
    """
    acfg = cfg.settings["agent"]
    if mode is None:
        mode = "llm" if acfg.get("provider") == "anthropic" else "full"
    min_conf, min_margin = float(acfg["min_confidence"]), float(acfg["min_margin"])
    ctx = ToolContext(mem, cfg, baseline, use_history=mode in ("full", "llm"),
                      history_experiment_ids=history_experiment_ids)
    tools = InvestigationTools(ctx)
    t0 = time.time()
    warnings: list[str] = []
    meta: dict = {}

    if mode == "llm":
        from .llm import LLMInvestigationError, investigate_llm

        a = acfg["anthropic"]
        try:
            report, warnings, usage = investigate_llm(tools, incident_id, a["model"], a.get("effort", "high"),
                                                      int(a.get("max_tool_turns", 12)), min_conf, min_margin,
                                                      client=llm_client)
            model_version = a["model"]
            meta["usage"] = usage
        except Exception as e:  # noqa: BLE001 - any LLM failure (no credentials, network, validation) -> fallback
            # Fallback keeps the system useful when the LLM is unavailable.
            if not isinstance(e, LLMInvestigationError):
                e = LLMInvestigationError(f"{type(e).__name__}: {e}")
            warnings.append(f"LLM investigation failed ({e}); fell back to deterministic investigator.")
            mode, model_version = "full", DETERMINISTIC_VERSION + " (llm-fallback)"
            report = investigate_deterministic(tools, incident_id, "full", min_conf, min_margin)
    elif mode in MODES:
        model_version = DETERMINISTIC_VERSION
        report = investigate_deterministic(tools, incident_id, mode, min_conf, min_margin)
    else:
        raise ValueError(f"unknown mode {mode}")

    if mode != "threshold":
        report, errors, w2 = validate_report(report, mem, incident_id, min_conf, min_margin)
        warnings += w2
        if errors:  # deterministic output should never fail; surface loudly if it does
            report.setdefault("caveats", []).extend(f"VALIDATION ERROR: {e}" for e in errors)
    for w in warnings:
        if w not in report.setdefault("caveats", []):
            report["caveats"].append(w)

    # The fix always comes from the knowledge base and the recorded events, never from free text by the LLM.
    inc = mem.incident(incident_id)
    top = min(report["hypotheses"], key=lambda h: h["rank"])
    report["proposed_fix"] = propose_fix(top["cause"], unit_of(inc["asset_id"]), mem.events_by_ids(inc["event_ids"]))

    # Second opinion. It never changes the diagnosis or the fix, but a disagreement is a reason to inspect first.
    try:
        report["ml_prediction"] = ml = predict_incident(mem, inc, cfg.resolve(MODEL_FILE)) if mode != "threshold" else None
        if ml and ml["cause"] != top["cause"]:
            says = f"points to {ml['cause'].replace('_', ' ')} instead" if ml["cause"] else "does not recognise a known fault"
            report["caveats"].append(f"The ML classifier {says}. Inspect before approving a fix.")
    except Exception as e:  # noqa: BLE001 - e.g. a model saved by another scikit-learn version; the diagnosis still stands
        report["caveats"].append(f"The ML classifier could not run ({type(e).__name__}). Retrain it with `ibb train`.")

    duration = time.time() - t0
    validation = {"warnings": warnings, **meta}
    inv_id = mem.save_investigation(incident_id, mode, model_version, report["verdict"], report, ctx.trace,
                                    validation, duration)
    if mem.incident(incident_id)["status"] == "open":       # never undo a human review
        mem.set_incident_status(incident_id, "awaiting_review")
    mem.commit()

    inc = mem.incident(incident_id)
    md_path = None
    if write_markdown:
        out_dir = cfg.resolve(cfg.settings["reports"]["incident_dir"])
        out_dir.mkdir(parents=True, exist_ok=True)
        md_path = Path(out_dir) / f"incident_{incident_id:04d}_inv{inv_id}.md"
        md_path.write_text(render_markdown(report, inc, {"mode": mode, "model_version": model_version}))
    return {"investigation_id": inv_id, "incident_id": incident_id, "mode": mode, "model_version": model_version,
            "verdict": report["verdict"], "report": report, "tool_trace": ctx.trace, "duration_s": duration,
            "markdown_path": str(md_path) if md_path else None}
