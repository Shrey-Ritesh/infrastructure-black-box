"""Claude tool-calling investigation coordinator.

One coordinator, bounded read-only tools, schema-constrained final report (submit_report),
and server-side validation of every cited ID. If the report fails validation the errors are
returned to the model to fix; after `max_fix_attempts` the caller falls back to the
deterministic investigator. The LLM never controls machinery and never sees raw samples.
"""

from __future__ import annotations

import json
from typing import Any

from ..investigation_tools.tools import TOOL_SCHEMAS, InvestigationTools
from .report import REPORT_SCHEMA, validate_report

SYSTEM_PROMPT = """You are the investigation coordinator of Infrastructure Black Box, a failure-investigation system \
for a mini steel plant: electric arc furnace, ladle furnace, continuous caster, reheating furnace, hot strip mill and \
utilities. The plant is a process simulator. Each incident belongs to one unit.

Your job: reconstruct how an incident developed and assess which root cause is best supported by recorded evidence, \
for review by a human engineer.

How to work:
- Gather evidence with the tools. A good order is: timeline -> process context -> trends for the key events -> \
similar confirmed incidents and maintenance history -> evaluate_hypotheses -> your own comparison.
- evaluate_hypotheses is a transparent rule-based scorer. Use it as structured evidence, check its reasoning against \
the timeline and trends, and depart from it when the evidence warrants (say why in the reasoning).
- Finish by calling submit_report exactly once with the complete report. If it returns validation errors, fix them \
and call submit_report again.

Evidence rules (these matter more than sounding confident):
- Only state facts that a tool returned. Cite events as [E<id>] in the summary and list their IDs in \
supporting/contradicting_event_ids. Never invent readings, events or incidents.
- Temporal order is evidence, not proof of causation. Say "preceded", not "caused", unless a confirmed record shows it.
- A frozen, drifting or missing signal is not process evidence. Consider sensor_fault explicitly.
- Use the process context to rule out normal operating changes (grade, product, pace) and causes on other units.
- Compare at least two candidate causes and name the evidence that counts against each.
- Use verdict "inconclusive" when the evidence does not clearly separate the top causes or data quality is poor, and \
list in missing_evidence what measurement or inspection would separate them.
- Confidences are your calibrated estimates in [0,1] and should roughly sum to 1 across the listed hypotheses.
- recommended_inspections are suggestions for a human, safety first. You never issue commands \
to equipment: a human approves any fix.
"""

SUBMIT_TOOL = {
    "name": "submit_report",
    "description": "Submit the final evidence-linked investigation report. All cited event and incident IDs are checked "
                   "against Infrastructure Memory; errors are returned for correction.",
    "input_schema": REPORT_SCHEMA,
}


class LLMInvestigationError(RuntimeError):
    pass


def investigate_llm(tools: InvestigationTools, incident_id: int, model: str, effort: str, max_turns: int,
                    min_conf: float, min_margin: float, max_fix_attempts: int = 2,
                    client: Any = None) -> tuple[dict, list[str], dict]:
    """Returns (report, warnings, usage)."""
    import anthropic

    client = client or anthropic.Anthropic()
    tool_defs = [{**t, "strict": True} for t in (*TOOL_SCHEMAS, SUBMIT_TOOL)]
    messages: list[dict] = [{
        "role": "user",
        "content": f"Investigate incident {incident_id}. Use the tools, then call submit_report.",
    }]
    allowed_history: set[int] = set()
    fix_attempts = 0
    usage = {"input_tokens": 0, "output_tokens": 0, "turns": 0}

    for _turn in range(max_turns):
        try:
            resp = client.beta.messages.create(
                model=model,
                max_tokens=16000,
                system=SYSTEM_PROMPT,
                tools=tool_defs,
                messages=messages,
                thinking={"type": "adaptive"},
                output_config={"effort": effort},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except anthropic.RateLimitError as e:
            raise LLMInvestigationError(f"rate limited: {e}") from e
        except anthropic.APIStatusError as e:
            raise LLMInvestigationError(f"API error {e.status_code}: {e.message}") from e
        except anthropic.APIConnectionError as e:
            raise LLMInvestigationError(f"connection error: {e}") from e

        usage["turns"] += 1
        usage["input_tokens"] += resp.usage.input_tokens
        usage["output_tokens"] += resp.usage.output_tokens
        if resp.stop_reason == "refusal":
            raise LLMInvestigationError("model declined the request")
        if resp.stop_reason == "max_tokens":
            raise LLMInvestigationError("response hit max_tokens")

        messages.append({"role": "assistant", "content": resp.content})
        tool_uses = [b for b in resp.content if b.type == "tool_use"]
        if not tool_uses:
            messages.append({"role": "user", "content": "Please finish by calling submit_report with the full report."})
            continue

        results, final = [], None
        for tu in tool_uses:
            if tu.name == "submit_report":
                report = json.loads(json.dumps(tu.input))
                report, errors, warnings = validate_report(report, tools.ctx.mem, incident_id, min_conf, min_margin,
                                                           allowed_history if tools.ctx.use_history else set())
                if errors:
                    fix_attempts += 1
                    if fix_attempts > max_fix_attempts:
                        raise LLMInvestigationError("report failed validation: " + "; ".join(errors))
                    results.append({"type": "tool_result", "tool_use_id": tu.id, "is_error": True,
                                    "content": "Validation failed. Fix and resubmit:\n- " + "\n- ".join(errors)})
                else:
                    final = (report, warnings)
                    results.append({"type": "tool_result", "tool_use_id": tu.id,
                                    "content": "Report accepted." + (" Notes: " + " ".join(warnings) if warnings else "")})
                continue
            try:
                out = tools.call(tu.name, dict(tu.input))
                for s in out.get("similar", []) + out.get("similar_incidents", []):
                    allowed_history.add(s["incident_id"])
                results.append({"type": "tool_result", "tool_use_id": tu.id, "content": json.dumps(out, default=str)})
            except Exception as e:  # tool errors go back to the model, not up the stack
                results.append({"type": "tool_result", "tool_use_id": tu.id, "is_error": True, "content": f"Error: {e}"})
        messages.append({"role": "user", "content": results})
        if final:
            return final[0], final[1], usage

    raise LLMInvestigationError(f"no valid report after {max_turns} turns")
