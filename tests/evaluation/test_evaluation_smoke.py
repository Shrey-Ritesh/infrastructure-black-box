from ibb.evaluation.runner import EvalConfig, run_evaluation, simulated_runs


def test_evaluation_pipeline_runs(cfg, tmp_path):
    ec = EvalConfig(n_baseline=4, n_train=1, n_test=1, n_test_normal=1, duration_s=500, seed=3)
    runs = simulated_runs(ec, "motor-01")
    res = run_evaluation(cfg, runs, tmp_path / "eval.db", tmp_path / "out", log=lambda *_: None)
    assert set(res["classification"]) == {"threshold", "anomaly_profile", "current_incident", "full"}
    assert res["detection"]["tp"] + res["detection"]["fn"] == len(ec.faults)
    assert (tmp_path / "out" / "summary.md").exists() and (tmp_path / "out" / "per_run.csv").exists()
    for m in ("current_incident", "full"):
        assert res["classification"][m]["evidence_validity"] == 1.0
