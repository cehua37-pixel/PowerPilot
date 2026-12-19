"""Frozen recovery clock and real open-loop event evidence."""

import json
from pathlib import Path

import numpy as np
import pytest

from powerpilot.analysis.transient import analyze_load_step, analyze_soft_start
from powerpilot.analysis.waveform import read_raw
from powerpilot.design import design_buck
from powerpilot.simulation.scenarios import run_load_step_scenario, run_soft_start_scenario

RUNS = Path(__file__).resolve().parents[1] / "runs"
START = 125e-6
MID = START + 2.5e-6


def _wave(points, end_us=300):
    # All event times are relative to the edge midpoint, with a settled prefix.
    us = np.arange(-1275, 10 * end_us + 1) / 10
    t = MID + us * 1e-6
    x, y = zip(*[(-2.5, 5.0), (0, 4.8), *points], strict=True)
    current = np.interp(us, [-2.5, 2.5], [1, 3])
    return {
        "time": t,
        "v(out)": np.interp(us, x, y),
        "i(vsense_l)": current,
        "i(vsense_load)": current,
    }


def _measure(wave, **options):
    return analyze_load_step(wave, step_start_s=START, i_start_a=1, i_end_a=3, **options)


@pytest.mark.parametrize(
    ("entry", "passed"), [(120, True), (120.035, True), (200, True), (220, False)]
)
def test_first_entry_time_includes_interpolation_and_deadline(entry, passed):
    r = _measure(_wave([(entry - 1, 4.9), (entry + 1, 5)]))
    assert r.hold_duration_s == pytest.approx(50e-6)
    assert r.recovered and r.recovery_spec_pass is passed
    assert r.recovery_time_s == pytest.approx(entry * 1e-6, abs=1e-13)
    assert r.t_enter_s == pytest.approx(MID + entry * 1e-6, abs=1e-13)
    assert r.undershoot_v == pytest.approx(0.2)
    assert r.excursion_spec_pass


def test_false_entry_does_not_accumulate_disjoint_holds():
    r = _measure(_wave([(59, 4.9), (60, 5), (84, 5), (85, 5.1), (149, 5.1), (151, 5)]))
    assert r.recovery_time_s == pytest.approx(150e-6, abs=1e-13)
    assert r.recovery_spec_pass
    assert r.overshoot_v == pytest.approx(0.1)


def test_exact_hold_and_truncated_hold():
    points = [(119, 4.9), (121, 5)]
    assert _measure(_wave(points, 170)).recovery_spec_pass
    for w in (_wave(points, 169.9), _wave([])):
        r = _measure(w)
        assert not r.recovered and not r.recovery_spec_pass
        assert r.t_enter_s is None and r.recovery_time_s is None
    # Post-DC settling cannot be used as nominal recovery.
    assert _measure(_wave([])).settling_to_post_dc_time_s == 0


def test_reject_unsettled_step_and_inconsistent_current():
    w = _wave([])
    w["i(vsense_l)"] = w["time"] * 1e4
    with pytest.raises(ValueError, match="Unsettled"):
        _measure(w)
    w = _wave([])
    w["i(vsense_load)"] = np.interp(w["time"], [START, START + 4e-6], [1, 3])
    with pytest.raises(ValueError, match="Sensed"):
        _measure(w)


@pytest.mark.parametrize("bad", [{"tol": 0}, {"edge_s": float("nan")}, {"hold_cycles": 2.5}])
def test_invalid_step_parameters(bad):
    with pytest.raises(ValueError):
        _measure(_wave([]), **bad)


def test_incomplete_or_precharged_startup():
    w = {"time": [0, 1e-6], "v(out)": [0, 3], "i(vsense_l)": [0, 2]}
    r = analyze_soft_start(w, i_sat_a=4)
    assert r.rise_time_10_90_s is None and r.t90_s is None
    assert r.inrush_isat_utilization_ratio == 0.5
    for key in ("time", "v(out)", "i(vsense_l)"):
        with pytest.raises(ValueError, match="zero initial"):
            analyze_soft_start({**w, key: [1e-8, w[key][1]]}, i_sat_a=4)


def _evidence(summary, name):
    root = summary.batch_dir
    data = json.loads((root / f"{name}_summary.json").read_bytes())
    json.dumps(data, allow_nan=False)
    assert type(summary).model_validate(data) == summary
    assert summary.success_count == summary.total_count == 2
    for r in summary.records():
        assert r.status == "success" and r.error_code == "OK", r.error_message
        assert r.window.steady_converged
        assert not r.window.shoot_through_detected
        assert r.metrics.transient.control_mode == "open_loop"
        assert r.metrics.transient == getattr(summary, r.case_id)
        for path in (r.netlist, r.stdout_log, r.stderr_log, r.waveform, r.metrics_path):
            assert (root / path).is_file()
        models = root / r.case_id / "_models"
        assert (models / "powerpilot_models.lib").is_file()
        assert ".control" not in (models / "core.cir").read_text(encoding="ascii")
        yield r


def test_ngspice_independent_bidirectional_steps():
    s = run_load_step_scenario(design_buck(), RUNS)
    for record in _evidence(s, "load_step"):
        r = record.metrics.transient
        assert r.pre_steady_converged and r.post_steady_converged
        assert r.direction == record.case_id
        assert (r.i_start_a, r.i_end_a) == ((1, 3) if r.direction == "step_up" else (3, 1))
        assert r.v_min_v < 4.75 and r.v_max_v > 5.25
        assert not r.excursion_spec_pass and not r.recovery_spec_pass
        assert r.recovery_time_s is None or r.recovery_time_s > 200e-6
        assert r.edge_measured_s == pytest.approx(5e-6, abs=1e-9)
        assert r.edge_midpoint_measured_s == pytest.approx(r.edge_midpoint_s, abs=1e-9)
        wave = read_raw(s.batch_dir / record.waveform)
        t = wave["time"]
        measured = np.interp(r.step_start_s + np.arange(6) * 1e-6, t, wave["i(vsense_load)"])
        assert measured == pytest.approx(np.linspace(r.i_start_a, r.i_end_a, 6), abs=1e-4)
        if r.recovered:
            inside = (t >= r.t_enter_s) & (t <= r.t_enter_s + r.hold_duration_s)
            assert np.max(abs(wave["v(out)"][inside] - 5)) <= 0.05
    assert s.step_up.v_pre_avg_v == pytest.approx(s.step_down.v_post_avg_v, abs=0.002)
    assert s.step_down.v_pre_avg_v == pytest.approx(s.step_up.v_post_avg_v, abs=0.002)


def test_ngspice_failed_start_without_baseline_preserves_evidence():
    s = run_soft_start_scenario(
        design_buck(), RUNS, include_hard_start_baseline=False, timeout_s=1e-6
    )
    assert s.failed_count == s.total_count == 1
    assert s.soft_start is None and s.hard_start is None
    assert s.overshoot_reduction_pct is None and s.inrush_reduction_pct is None
    (record,) = s.records()
    assert record.error_code == "TIMEOUT" and record.metrics is None
    assert (s.batch_dir / record.stderr_log).is_file()
    assert (s.batch_dir / "soft_start_summary.json").is_file()


def test_ngspice_zero_state_soft_and_hard_start():
    s = run_soft_start_scenario(design_buck(), RUNS)
    soft, hard = list(_evidence(s, "soft_start"))
    exclude = {"mode", "soft_start_s"}
    assert soft.inputs.model_dump(exclude=exclude) == hard.inputs.model_dump(exclude=exclude)
    for record in (soft, hard):
        r = record.metrics.transient
        assert record.inputs.save_start_s == 0
        assert abs(r.initial_vout_v) < 1e-9 and abs(r.initial_il_a) < 1e-9
        assert r.shoot_through_detected is False
        assert r.dead_time_hl_measured_s == pytest.approx(50e-9, abs=2e-9)
        assert r.dead_time_lh_measured_s == pytest.approx(50e-9, abs=2e-9)
        assert r.vout_startup_overshoot_v == pytest.approx(r.vout_startup_peak_v - 5)
    assert s.soft_start.rise_time_10_90_s == pytest.approx(0.8e-3, rel=0.05)
    assert s.soft_start.inrush_isat_utilization_ratio < 0.5
    assert s.hard_start.inrush_isat_utilization_ratio > 0.8
    assert s.overshoot_reduction_pct > 90 and s.inrush_reduction_pct > 50
    assert s.overshoot_reduction_v > 2 and s.inrush_reduction_a > 4
