"""Evaluation metrics (concept doc section 12)."""

from __future__ import annotations

from collections import Counter, defaultdict

# Physically expected leading sensor per fault (used to score timeline reconstruction).
EXPECTED_LEADING_SENSOR = {
    "mechanical_imbalance": {"vibration"},
    "loose_mounting": {"vibration", "rpm"},
    "increased_load": {"current", "rpm", "temperature"},
    "restricted_flow": {"flow"},
    "sensor_fault": {"current", "temperature", "vibration", "rpm"},  # the faulty channel (data-quality event)
}


def prf(tp: int, fp: int, fn: int) -> dict:
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    f = 2 * p * r / (p + r) if p + r else 0.0
    return {"precision": round(p, 3), "recall": round(r, 3), "f1": round(f, 3), "tp": tp, "fp": fp, "fn": fn}


def classification_metrics(rows: list[dict], labels: list[str]) -> dict:
    """rows: {truth, ranked: [causes], verdict, cited_ok, cited_total, duration_s}"""
    n = len(rows)
    if n == 0:
        return {"n": 0}
    top1 = sum(r["ranked"][:1] == [r["truth"]] for r in rows)
    top3 = sum(r["truth"] in r["ranked"][:3] for r in rows)
    decided = [r for r in rows if r["verdict"] == "diagnosed"]
    dec_correct = sum(r["ranked"][:1] == [r["truth"]] for r in decided)
    wrong = [r for r in rows if r["ranked"][:1] != [r["truth"]]]
    wrong_flagged = sum(r["verdict"] == "inconclusive" for r in wrong)
    confident_wrong = sum(r["verdict"] == "diagnosed" for r in wrong)
    cm: dict[str, Counter] = defaultdict(Counter)
    for r in rows:
        pred = r["ranked"][0] if r["ranked"] else "none"
        if r["verdict"] == "inconclusive":
            pred = f"inconclusive({pred})"
        cm[r["truth"]][pred] += 1
    cited_total = sum(r["cited_total"] for r in rows)
    return {
        "n": n,
        "top1_accuracy": round(top1 / n, 3),
        "top3_accuracy": round(top3 / n, 3),
        "inconclusive_rate": round(1 - len(decided) / n, 3),
        "accuracy_when_diagnosed": round(dec_correct / len(decided), 3) if decided else None,
        "confident_misdiagnoses": confident_wrong,
        "misdiagnoses_flagged_inconclusive": f"{wrong_flagged}/{len(wrong)}",
        "evidence_validity": round(sum(r["cited_ok"] for r in rows) / cited_total, 3) if cited_total else None,
        "mean_investigation_s": round(sum(r["duration_s"] for r in rows) / n, 3),
        "confusion": {t: dict(c) for t, c in cm.items()},
    }


def retrieval_metrics(rows: list[dict], k: int = 3) -> dict:
    """rows: {truth, retrieved: [confirmed causes in rank order]}"""
    rows = [r for r in rows if r["retrieved"]]
    if not rows:
        return {"n": 0}
    hit = sum(r["truth"] in r["retrieved"][:k] for r in rows)
    prec = sum(sum(c == r["truth"] for c in r["retrieved"][:k]) / min(k, len(r["retrieved"])) for r in rows)
    top1 = sum(r["retrieved"][0] == r["truth"] for r in rows)
    return {"n": len(rows), f"hit@{k}": round(hit / len(rows), 3), f"precision@{k}": round(prec / len(rows), 3),
            "top1_case_label_match": round(top1 / len(rows), 3)}
