"""Each scan runs once. Validate persisted measurements without rerunning the solver."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from powerpilot.design import BuckDesignSpec, design_buck
from powerpilot.simulation.batch import (
    BatchExecutionSummary,
    SimulationCaseRecord,
    SimulationCaseSpec,
    run_batch,
)
from powerpilot.simulation.netlist_builder import build_parasitic_buck_netlist
from powerpilot.simulation.runner import SimErrorCode
from powerpilot.simulation.sweeps import SweepSummary, run_load_sweep, run_vin_sweep

RUNS = Path(__file__).resolve().parents[1] / "runs"


@pytest.fixture(scope="module")
def design():
    return design_buck()


@pytest.fixture(scope="module")
def vin(design):
    return run_vin_sweep(design, RUNS)


@pytest.fixture(scope="module")
def loads(design):
    return run_load_sweep(design, RUNS)


def _read(path, model):
    data = json.loads(path.read_bytes())
    json.dumps(data, allow_nan=False)
    return model.model_validate(data)


def test_batch_fault_isolation(design):
    b = build_parasitic_buck_netlist(design)

    def faulty(case_id, line):
        deck = b.netlist_text.replace(".end", line + "\n.end")
        return SimulationCaseSpec(
            case_id=case_id, bundle=b.model_copy(update={"netlist_text": deck})
        )

    short = b.netlist_text.split(".tran ")[0] + ".tran 25n 10u 0 25n\n.end\n"
    cases = [
        SimulationCaseSpec(case_id="before", bundle=b),
        faulty("missing", '.include "removed.lib"'),
        faulty("syntax", "Rbad out"),
        faulty("singular", "Vshort source 0 1"),
        SimulationCaseSpec(case_id="timeout", bundle=b, timeout_s=1e-6),
        SimulationCaseSpec(
            case_id="truncated", bundle=b.model_copy(update={"netlist_text": short})
        ),
        SimulationCaseSpec(case_id="after", bundle=b, simulator="ltspice"),
    ]
    batch = run_batch(design, cases, RUNS)
    root = batch.batch_dir
    assert batch.total_count == 7 and batch.success_count == 2 and batch.failed_count == 5
    assert _read(root / "batch_summary.json", BatchExecutionSummary) == batch
    records = list(batch.records())
    assert [r.case_id for r in records] == [c.case_id for c in cases]
    assert [r.error_code for r in records] == [
        SimErrorCode.OK,
        SimErrorCode.MISSING_MODEL,
        SimErrorCode.NETLIST_SYNTAX_ERROR,
        SimErrorCode.CONVERGENCE_FAILURE,
        SimErrorCode.TIMEOUT,
        SimErrorCode.INCOMPLETE_TRANSIENT,
        SimErrorCode.OK,
    ]
    assert records[0].simulator_version == "47"
    assert records[-1].simulator_version == "26.1.1"
    assert "removed.lib" in records[1].error_message
    assert (root / records[-1].simulator_log).is_file()
    for r in records:
        assert _read(root / r.metrics_path, SimulationCaseRecord) == r
        assert r.run_id == f"{batch.batch_id}/{r.case_id}"
        assert r.git_commit == batch.git_commit and r.command[1] == "-b"
        for path in (r.netlist, r.stdout_log, r.stderr_log, r.metrics_path):
            assert path.parent == Path(r.case_id) and (root / path).is_file()
        assert (root / r.case_id / "_models/powerpilot_models.lib").is_file()
        if r.status == "failed":
            assert r.metrics is None and r.error_message and r.window is None
        else:
            assert (root / r.waveform).stat().st_size > 0
            assert r.window.steady_converged and r.metrics.power.efficiency_sim > 0
            assert r.attribution.esr_est_ohm > 0
            assert r.stress_flags == r.metrics.stress.stress_flags


@pytest.mark.parametrize("scan", ["vin", "loads"])
def test_sweep_archive(scan, request, design):
    s = request.getfixturevalue(scan)
    root = s.batch_dir
    assert _read(root / f"{s.axis}_sweep_summary.json", SweepSummary) == s
    assert json.loads((root / "design_report.json").read_bytes()) == design.model_dump(mode="json")
    batch = _read(root / "batch_summary.json", BatchExecutionSummary)
    assert batch.success_count == s.converged_count == s.total_count == len(s.points)
    assert batch.failed_count == s.failed_count == 0
    assert len({p.case_id for p in s.points}) == s.total_count
    assert not s.can_claim_hardware_efficiency_pass and s.control_mode == "open_loop"
    assert s.cin_design_worst_rms_a == design.input_capacitor.i_cin_rms_worst_a
    for p, record in zip(s.points, batch.records(), strict=True):
        assert p.error_code == SimErrorCode.OK and p.steady_converged
        assert p.stress_flags == record.stress_flags == record.metrics.stress.stress_flags
        assert p.case_id == record.case_id
        assert p.duty_cmd == record.inputs.duty
        assert p.vout_error_v == record.metrics.stress.vout_dc_error_v
        assert p.vout_ripple_cycle_worst_v <= p.vout_ripple_pp_v
        assert p.il_ripple_cycle_worst_a <= p.il_ripple_pp_a
        assert p.efficiency_sim == record.metrics.power.efficiency_sim
        assert p.metrics_path.parent == p.netlist.parent == p.waveform.parent == Path(p.case_id)
        assert (root / p.waveform).stat().st_size > 0
        assert (root / p.netlist).is_file() and (
            root / p.case_id / "_models/powerpilot_models.lib"
        ).is_file()
    for field, worst in s.worst_cases.items():
        pick = min if field == "efficiency_sim" else max
        point = pick(s.points, key=lambda p: getattr(p, field))
        assert worst.case_id == point.case_id and worst.value == getattr(point, field)


def test_wide_input_points(design, vin):
    assert [p.vin_v for p in vin.points] == [9, 12, 16]
    assert [p.duty_cmd for p in vin.points] == [p.duty_loss for p in design.operating_points.points]
    lo, nom, hi = vin.points
    assert all(p.iout_a == 3 and p.conduction_mode == "CCM" for p in vin.points)
    assert lo.il_ripple_pp_a < nom.il_ripple_pp_a < hi.il_ripple_pp_a
    assert lo.v_sw_max_v < nom.v_sw_max_v < hi.v_sw_max_v
    assert lo.stress_flags["il_ripple_ratio"] == hi.stress_flags["il_ripple_ratio"] == "FAIL"
    assert nom.stress_flags["il_ripple_ratio"] == vin.nominal_full_load_il_ripple_status == "PASS"
    assert hi.stress_flags["ls_vds_v"] == "FAIL" and hi.v_sw_max_v > 24
    assert hi.overlimit_components == [design.mosfets.low_side.selected.part_id]
    assert vin.worst_cases["v_sw_max_v"].vin_v == 16
    assert nom.cin_i_rms_a == pytest.approx(0.43, abs=0.01)
    assert vin.cin_design_worst_rms_a > 1.5
    for text in ("Rfeed", "阶段 5", "固定电感", "il_ripple_ratio"):
        assert text in "".join(vin.notes)


def test_load_points(loads):
    assert [p.iout_a for p in loads.points] == [0.3, 0.5, 1, 2, 3]
    light, full = loads.points[0], loads.points[-1]
    assert all(p.vin_v == 12 for p in loads.points)
    assert light.zero_crossing_detected and light.reverse_current_peak_a > 0.1
    assert light.conduction_mode == "FCCM_REVERSE"
    assert full.conduction_mode == "CCM" and not full.zero_crossing_detected
    assert 0.9 < full.efficiency_sim < light.efficiency_sim < 1
    assert all(
        0.01 < p.vout_ripple_pp_v < 0.02 and 0.85 < p.il_ripple_pp_a < 0.95 for p in loads.points
    )
    assert loads.worst_cases["vout_ripple_pp_v"].iout_a == 0.3
    assert loads.worst_cases["efficiency_sim"].iout_a == 3

    def duration(point):
        return _read(
            loads.batch_dir / point.metrics_path, SimulationCaseRecord
        ).inputs.expected_stop_s

    assert duration(light) > duration(full)


def test_no_valid_worst_case(design):
    s = run_vin_sweep(design, RUNS, vin_points=[12], timeout=1e-6)
    assert s.failed_count == 1 and s.converged_count == 0
    assert s.points[0].error_code == SimErrorCode.TIMEOUT
    assert s.points[0].efficiency_sim is None and s.points[0].overlimit_components is None
    assert all(point is None for point in s.worst_cases.values())


def test_output_guards(design, tmp_path):
    b = build_parasitic_buck_netlist(design)
    case = SimulationCaseSpec(case_id="safe", bundle=b)
    for invalid in (
        {"case_id": "../escape"},
        {"case_id": "CON"},
        {"timeout_s": float("inf")},
        {"extra": 1},
    ):
        with pytest.raises(ValidationError):
            SimulationCaseSpec.model_validate(case.model_dump() | invalid)
    with pytest.raises(ValueError, match="unique"):
        run_batch(design, [case, case.model_copy(update={"case_id": "SAFE"})], tmp_path)
    with pytest.raises(ValueError):
        run_batch(design, [case], tmp_path, batch_id="../escape")
    (tmp_path / "existing").mkdir()
    with pytest.raises(FileExistsError):
        run_batch(design, [case], tmp_path, batch_id="existing")


def test_zero_minimum_has_no_zero_resistor():
    d = design_buck(BuckDesignSpec(iout_min_a=0))
    b = build_parasitic_buck_netlist(d, iout_a=d.spec.iout_min_a)
    assert "Iload load 0 0" in b.netlist_text and "Rload" not in b.netlist_text
    assert b.expected_stop_s > build_parasitic_buck_netlist(d).expected_stop_s
