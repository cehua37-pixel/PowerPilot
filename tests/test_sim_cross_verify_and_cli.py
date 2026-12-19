"""Executable integration tests for portable reports and independent SPICE runs."""

import json
import re
import subprocess
from pathlib import Path
from tempfile import mkdtemp

import pytest

from powerpilot.design import BuckDesignResult, BuckDesignSpec, design_buck, write_design_report
from powerpilot.simulation.cross_verify import CrossVerifyResult, run_cross_verification
from powerpilot.simulation.report import SimulationReport
from powerpilot.simulation.runner import SimErrorCode

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / ".venv/Scripts/powerpilot.exe"


@pytest.fixture
def root():
    runs = ROOT / "runs"
    runs.mkdir(exist_ok=True)
    return Path(mkdtemp(prefix="phase3_test_", dir=runs))


def test_same_deck_cross_verification(root):
    design = design_buck()
    result = run_cross_verification(design, root)
    assert (
        CrossVerifyResult.model_validate_json((root / "cross_verify.json").read_bytes()) == result
    )
    assert result.agreement_pass and result.identical_inputs
    assert result.ngspice.inputs == result.ltspice.inputs
    for r in (result.ngspice, result.ltspice):
        assert r.error_code == SimErrorCode.OK, r.error_message
        assert r.window.window_cycles == 20 and r.window.steady_converged
        assert not r.metrics.power.can_claim_hardware_efficiency_pass
        for name in (r.netlist, r.waveform, r.stdout_log, r.stderr_log, r.metrics_path):
            assert name.parent == Path(r.simulator)
            assert (root / name).is_file()
        assert (root / r.waveform).stat().st_size > 0
    assert (root / result.ltspice.simulator_log).is_file()
    assert ".options plotwinsize=0" in (root / result.ltspice.netlist).read_text(encoding="ascii")
    for file in ("core.cir", "_models/powerpilot_models.lib"):
        data = (root / "ngspice" / file).read_bytes()
        assert data == (root / "ltspice" / file).read_bytes()
        assert not any(key in data.lower() for key in (b"plotwinsize", b"rser=", b".control"))
    rows = result.comparisons
    for name, limit in [
        ("vout_avg_v", 0.5),
        ("il_avg_a", 0.5),
        ("il_ripple_pp_a", 3),
        ("vout_ripple_pp_v", 5),
    ]:
        row = rows[name]
        assert row.agreement_pass and row.ng_vs_lt_pct < limit
        assert row.ng_vs_lt_abs == pytest.approx(abs(row.ngspice - row.ltspice))
        assert row.ng_vs_lt_pct == pytest.approx(100 * row.ng_vs_lt_abs / row.ltspice)
        assert row.ng_vs_theory_pct == pytest.approx(100 * abs(row.ngspice / row.theory - 1))
    assert rows["efficiency"].theory == design.losses.nominal_efficiency_modeled
    assert rows["v_sw_max_v"].theory == pytest.approx(15)
    assert rows["vout_ripple_pp_v"].theory == pytest.approx(0.01402835, rel=1e-5)
    assert rows["il_ripple_pp_a"].theory == design.operating_points.nominal_point.il_ripple_a
    assert (
        result.ltspice.attribution.esr_est_ohm - result.ngspice.attribution.esr_est_ohm
        == pytest.approx(0.001, abs=1e-5)
    )
    assert rows["vout_avg_v"].ltspice - rows["vout_avg_v"].ngspice == pytest.approx(
        -0.0058, abs=0.0005
    )


def test_timeout_diagnostics_and_incomplete_comparison(root):
    r = run_cross_verification(design_buck(), root, timeout=1e-6)
    assert r.agreement_pass is False
    for record in (r.ngspice, r.ltspice):
        assert record.error_code == SimErrorCode.TIMEOUT
        assert record.metrics is None
        assert record.error_message == f"{record.command[0]} timed out after 1e-06 s"
        assert all(c not in record.error_message for c in ("/", "\\", ":"))
    assert all(x.ng_vs_lt_pct is None for x in r.comparisons.values())


def _cli(out, *options):
    return subprocess.run(
        [CLI, "simulate", "--out-dir", out, *options],
        cwd=ROOT,
        capture_output=True,
        timeout=90,
        check=False,
    )


def _report(out):
    data = (out / "sim_report.json").read_text(encoding="utf-8")
    md = (out / "sim_report.md").read_text(encoding="utf-8")
    json.dumps(json.loads(data), allow_nan=False)
    assert not re.search(r"\b(?:NaN|Inf|Infinity)\b", md + data)
    assert "open_loop" in md and "can_claim_hardware_efficiency_pass=false" in md
    assert "原始证据索引" in md
    for path in re.findall(r"\]\(([^)]+)\)", md):
        assert "\\" not in path and not Path(path).is_absolute()
        assert (out / path).exists()
    for case in json.loads(data)["evidence"]:
        for key in ("netlist", "metrics_path", "stdout_log", "stderr_log", "waveform"):
            path = case[key]
            assert not Path(path).is_absolute() and "\\" not in path and (out / path).is_file()
    return SimulationReport.model_validate_json(data)


@pytest.mark.parametrize("use_json", [False, True])
def test_quick_cli(root, use_json):
    options = ["--suite", "quick"]
    design = design_buck()
    if use_json:
        design = design_buck(BuckDesignSpec(vin_nom_v=11))
        source, _ = write_design_report(design, root / "phase2")
        options.extend(["--design-json", source])
    out = root / "quick"
    proc = _cli(out, *options)
    assert proc.returncode == 0, proc.stderr
    assert b"sim_report.md" in proc.stdout and b"ripple=" in proc.stdout
    r = _report(out)
    assert r.success_count == 2 and not r.failed_count
    assert r.parasitic.inputs.vin_v == design.spec.vin_nom_v
    assert r.ideal.inputs.model_fidelity == "ideal"
    assert r.ideal.metrics.power.efficiency_spec_status == "NOT_APPLICABLE_IDEAL_MODEL"
    assert all(row.agreement_pass for row in r.ideal_vs_l1.values() if row.limit_pct)
    assert BuckDesignResult.model_validate_json((out / r.design_path).read_bytes()) == design


def test_skip_ltspice_without_false_pass(root):
    proc = _cli(root, "--suite", "cross-verify", "--skip-ltspice", "--vin-nom", "11")
    assert proc.returncode == 0, proc.stderr
    r = _report(root)
    assert r.success_count == 1 and r.cross_verify.vin_v == 11
    assert r.cross_verify.ltspice_skipped and r.cross_verify.ltspice is None
    assert r.cross_verify.agreement_pass is None
    assert not (root / "cross-verify/ltspice").exists()


def test_cli_error(root):
    proc = _cli(root, "--design-json", root / "absent.json")
    assert proc.returncode != 0 and b"absent.json" in proc.stderr
    assert not (root / "sim_report.md").exists()
