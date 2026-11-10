"""Engineering knowledge base: expected event patterns per candidate cause.

Every entry is a *hypothesis template*, not a fact. Weights are starting points for the
student prototype and must be revisited once real bench data shows which faults the chosen
sensors can actually distinguish (see docs/experiment_protocol.md).
"""

from __future__ import annotations

FAULT_KB: dict[str, dict] = {
    "mechanical_imbalance": {
        "description": "Rotating mass is off-centre; vibration grows with speed squared and is smooth (sinusoidal).",
        "expected": {"vibration_rms_high": 3.0, "rpm_unstable": 1.0, "current_high": 0.75, "temperature_rising": 0.5},
        "leading": ["vibration_rms_high"],
        "contradicting": {"rpm_drop": 1.5, "vibration_impulsive": 0.75, "sensor_frozen": 1.5, "sensor_dropout": 1.5,
                          "flow_drop": 1.0},
        "profile_checks": [
            {"if": "vib_rms_mean > 3 and vib_crest < 4", "weight": 1.0, "note": "elevated but smooth (non-impulsive) vibration"},
            {"if": "vib_crest > 8", "weight": -1.0, "note": "strongly impulsive vibration is more typical of looseness"},
        ],
        "inspection": [
            "With the motor isolated and stopped, check the rotor/fan/coupling for added or missing mass.",
            "Re-run at a second, lower speed: imbalance vibration should scale roughly with rpm^2.",
        ],
    },
    "loose_mounting": {
        "description": "Mounting bolts or bracket are loose; intermittent impacts give impulsive vibration and speed jitter.",
        "expected": {"vibration_impulsive": 3.0, "rpm_unstable": 1.5, "vibration_rms_high": 1.0},
        "leading": ["vibration_impulsive", "rpm_unstable"],
        "contradicting": {"current_high": 1.5, "rpm_drop": 1.5, "temperature_rising": 0.75, "temperature_high": 1.0,
                          "sensor_frozen": 1.5, "sensor_dropout": 1.5, "flow_drop": 1.0},
        "profile_checks": [
            {"if": "vib_crest > 5", "weight": 1.5, "note": "high crest factor (impulsive vibration)"},
            {"if": "current_a_mean < 3", "weight": 0.5, "note": "electrical load essentially unchanged"},
        ],
        "inspection": [
            "With power isolated, check mounting bolts, bracket and base-plate torque.",
            "Look for fretting marks or movement witness marks at the mounting points.",
        ],
    },
    "increased_load": {
        "description": "Mechanical load on the shaft increased; current rises and speed droops together, heating follows.",
        "expected": {"current_high": 3.0, "rpm_drop": 2.5, "temperature_rising": 1.0, "temperature_high": 1.0},
        "leading": ["current_high", "rpm_drop", "temperature_rising"],
        "contradicting": {"vibration_impulsive": 1.5, "sensor_frozen": 1.5, "sensor_dropout": 1.5, "flow_drop": 0.5},
        "profile_checks": [
            {"if": "current_a_mean > 5 and rpm_mean < -3", "weight": 1.5, "note": "current up while speed down (torque demand)"},
        ],
        "inspection": [
            "Check the load mechanism / brake setting and for friction or binding in the driven assembly.",
            "Check bearings for drag by turning the shaft by hand with power isolated.",
        ],
    },
    "restricted_flow": {
        "description": "(Pump only) Flow path partially blocked; flow falls, pump current usually falls slightly.",
        "expected": {"flow_drop": 4.0},
        "leading": ["flow_drop"],
        "contradicting": {"current_high": 1.0, "sensor_frozen": 1.0, "sensor_dropout": 1.0},
        "profile_checks": [
            {"if": "flow_lpm_mean < -5", "weight": 1.0, "note": "flow well below baseline"},
        ],
        "inspection": ["Check inlet strainer, valves and tubing for blockage or kinks (pump stopped)."],
    },
    "sensor_fault": {
        "description": "A sensor or its wiring failed; readings freeze, drop out or become implausible while the machine is fine.",
        "expected": {"sensor_frozen": 4.0, "sensor_dropout": 4.0},
        "leading": ["sensor_frozen", "sensor_dropout"],
        "contradicting": {},
        "machine_event_penalty": 1.0,   # per distinct machine-event type on OTHER sensors
        "profile_checks": [],
        "inspection": [
            "Check the connector, wiring and power of the flagged sensor; compare against a handheld reference.",
            "Inspect the raw serial log for error codes from the ESP32 for that channel.",
        ],
    },
}

CAUSES = tuple(FAULT_KB)

# Discriminating checks to request when two causes remain plausible (uncertainty handling).
DISAMBIGUATION = {
    frozenset({"mechanical_imbalance", "loose_mounting"}): [
        "Inspect mounting bolt torque (rules looseness in or out).",
        "Repeat at a lower speed: imbalance vibration falls ~rpm^2, looseness impacts often persist.",
        "Higher accelerometer sample rate + FFT: 1x-rpm peak suggests imbalance; broadband/harmonics suggest looseness.",
    ],
    frozenset({"increased_load", "mechanical_imbalance"}): [
        "Check whether current rose before or after vibration (re-run with load fixed).",
        "Inspect the load mechanism and rotor balance separately.",
    ],
    frozenset({"sensor_fault", "increased_load"}): [
        "Verify the current reading with a clamp meter before trusting load-related evidence.",
    ],
}


def eval_profile_condition(cond: str, profile: dict[str, float]) -> bool:
    """Evaluate simple 'feature op number [and ...]' conditions against a deviation profile (z-scores)."""
    for clause in cond.split(" and "):
        feat, op, num = clause.split()
        v = profile.get(feat)
        if v is None:
            return False
        x = float(num)
        if (op == ">" and not v > x) or (op == "<" and not v < x):
            return False
    return True
