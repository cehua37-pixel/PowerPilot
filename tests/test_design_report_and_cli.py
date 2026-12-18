"""End-to-end tests for design_buck engine, JSON/Markdown reports, sensitivity, and CLI."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from powerpilot.design import (
    BuckDesignResult,
    BuckDesignSpec,
    design_buck,
    write_design_report,
)


def test_nominal_end_to_end_closed_loop_consistency_and_reports(tmp_path: Path):
    result = design_buck()
    json_path, md_path = write_design_report(result, tmp_path)

    assert json_path == (tmp_path / "design_report.json").resolve()
    assert md_path == (tmp_path / "design_report.md").resolve()
    assert json_path.is_file() and md_path.is_file()

    # Strict JSON round-trip back to BuckDesignResult (no NaN/Inf)
    raw_json = json_path.read_text(encoding="utf-8")
    assert "NaN" not in raw_json and "Infinity" not in raw_json
    parsed = BuckDesignResult.model_validate(json.loads(raw_json))
    assert parsed == result

    # Bitwise closed-loop self-consistency across operating_points, inductor, and losses
    assert result.operating_points == result.inductor.operating_summary
    assert result.operating_points == result.losses.operating_summary
    assert result.operating_points.inductance_h == result.inductor.selected.inductance_h
    assert result.operating_points.parasitics.r_dcr_ohm == result.inductor.selected.dcr_ohm
    assert result.operating_points.parasitics.r_ds_on_hs_ohm == pytest.approx(
        result.losses.r_ds_on_hs_hot_ohm, rel=1e-12
    )
    assert result.operating_points.parasitics.r_ds_on_ls_ohm == pytest.approx(
        result.losses.r_ds_on_ls_hot_ohm, rel=1e-12
    )
    for op_pt, loss_pt in zip(result.operating_points.points, result.losses.points):
        assert op_pt.vin_v == loss_pt.vin_v
        assert op_pt.duty_loss == loss_pt.duty_loss
        assert op_pt.il_ripple_a == loss_pt.il_ripple_a
        assert op_pt.il_rms_a == loss_pt.il_rms_a

    # Verify Markdown contains all 6 engineering sections, SI/engineering units, provenance, & audit
    md = md_path.read_text(encoding="utf-8")
    for required_fragment in (
        "## 1. 设计输入条件与指标约束",
        "## 2. 模型假设与未计入损耗边界",
        "## 3. 多输入点占空比、电感纹波与 CCM/DCM 边界",
        "## 4. 功率级解析目标与标称器件选型建议",
        "## 5. 分项损耗拆解与建模效率",
        "## 6. 降额与设计裕量校核预警表",
        "200000 Hz",
        "200.0 kHz",
        "50.00 mV pp",
        "D_loss =",
        "未绑定(模板估算)",
        "template_estimate",
        "p_gate_drive_ref_w",
        "D = 0.5",
        result.inductor.selected.part_id,
        result.output_capacitor.selected.part_id,
        result.mosfets.high_side.selected.part_id,
        result.mosfets.low_side.selected.part_id,
        "inductor_isat_derating",
        "efficiency_target",
        "catalog_provenance_notice",
    ):
        assert required_fragment in md


def test_input_voltage_sensitivity_updates_reports_and_selections(tmp_path: Path):
    base_res = design_buck(BuckDesignSpec())
    hv_spec = BuckDesignSpec(vin_min_v=20.0, vin_nom_v=24.0, vin_max_v=36.0, vout_v=5.0)
    hv_res = design_buck(hv_spec)

    base_json, base_md = write_design_report(base_res, tmp_path / "base")
    hv_json, hv_md = write_design_report(hv_res, tmp_path / "hv")

    assert base_json.read_text(encoding="utf-8") != hv_json.read_text(encoding="utf-8")
    assert base_md.read_text(encoding="utf-8") != hv_md.read_text(encoding="utf-8")

    # Higher Vin lowers nominal duty, raises target/selected inductance, and upgrades voltage tiers
    assert hv_res.operating_points.nominal_point.duty_loss < (
        base_res.operating_points.nominal_point.duty_loss
    )
    assert hv_res.inductor.l_target_nom_h > base_res.inductor.l_target_nom_h
    assert hv_res.inductor.selected.inductance_h > base_res.inductor.selected.inductance_h
    assert hv_res.input_capacitor.selected.voltage_rated_v > (
        base_res.input_capacitor.selected.voltage_rated_v
    )
    assert hv_res.mosfets.high_side.selected.v_ds_max_v > (
        base_res.mosfets.high_side.selected.v_ds_max_v
    )
    assert hv_res.mosfets.low_side.selected.v_ds_max_v > (
        base_res.mosfets.low_side.selected.v_ds_max_v
    )
    assert hv_res.margins.fail_count == 0


def test_load_current_sensitivity_updates_reports_and_selections(tmp_path: Path):
    base_res = design_buck(BuckDesignSpec())
    hi_load_spec = BuckDesignSpec(iout_max_a=6.0, iout_step_low_a=1.0, iout_step_high_a=6.0)
    hi_load_res = design_buck(hi_load_spec)

    base_json, base_md = write_design_report(base_res, tmp_path / "base")
    hi_json, hi_md = write_design_report(hi_load_res, tmp_path / "hi_load")

    assert base_json.read_text(encoding="utf-8") != hi_json.read_text(encoding="utf-8")
    assert base_md.read_text(encoding="utf-8") != hi_md.read_text(encoding="utf-8")

    # Higher load raises current stress/loss and upgrades L, Cin/Cout ripple capability, and HS Rds_on
    assert hi_load_res.inductor.il_rms_worst_a > base_res.inductor.il_rms_worst_a
    assert hi_load_res.losses.worst_loss_total_w > base_res.losses.worst_loss_total_w
    assert hi_load_res.inductor.selected.i_sat_a > base_res.inductor.selected.i_sat_a
    assert hi_load_res.inductor.selected.i_rms_a > base_res.inductor.selected.i_rms_a
    assert hi_load_res.input_capacitor.i_rms_rated_total_a > (
        base_res.input_capacitor.i_rms_rated_total_a
    )
    assert hi_load_res.mosfets.high_side.selected.r_ds_on_ohm < (
        base_res.mosfets.high_side.selected.r_ds_on_ohm
    )


def test_cli_design_default_custom_iout_catalog_and_invalid_inputs(tmp_path: Path):
    # 1. Default nominal CLI invocation
    out_default = tmp_path / "cli_default"
    proc_def = subprocess.run(
        [sys.executable, "-m", "powerpilot.cli", "design", "--out-dir", str(out_default)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc_def.returncode == 0, proc_def.stderr
    assert (out_default / "design_report.json").is_file()
    assert (out_default / "design_report.md").is_file()
    assert "Audit:" in proc_def.stdout

    # 2. Custom wide-Vin + high-load CLI (verifies friendly --iout auto-sync to 6 A)
    out_custom = tmp_path / "cli_custom"
    proc_custom = subprocess.run(
        [
            sys.executable,
            "-m",
            "powerpilot.cli",
            "design",
            "--vin-min",
            "20",
            "--vin-nom",
            "24",
            "--vin-max",
            "36",
            "--iout",
            "6",
            "--out-dir",
            str(out_custom),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc_custom.returncode == 0, proc_custom.stderr
    custom_data = BuckDesignResult.model_validate(
        json.loads((out_custom / "design_report.json").read_text(encoding="utf-8"))
    )
    assert custom_data.spec.vin_max_v == pytest.approx(36.0)
    assert custom_data.spec.iout_max_a == pytest.approx(6.0)
    assert custom_data.spec.iout_step_high_a == pytest.approx(6.0)
    assert custom_data.mosfets.high_side.selected.v_ds_max_v >= 60.0

    # 3. Low-load CLI --iout 1.5 (verifies friendly downward sync without step-current clash)
    out_low = tmp_path / "cli_low_iout"
    proc_low = subprocess.run(
        [
            sys.executable,
            "-m",
            "powerpilot.cli",
            "design",
            "--iout",
            "1.5",
            "--out-dir",
            str(out_low),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc_low.returncode == 0, proc_low.stderr
    low_data = BuckDesignResult.model_validate(
        json.loads((out_low / "design_report.json").read_text(encoding="utf-8"))
    )
    assert low_data.spec.iout_max_a == pytest.approx(1.5)
    assert low_data.spec.iout_step_high_a == pytest.approx(1.5)
    assert low_data.spec.iout_step_low_a == pytest.approx(0.5)
    assert low_data.spec.iout_min_a == pytest.approx(0.15)

    # 4. --spec-json + --catalog-json override
    spec_json = tmp_path / "spec.json"
    spec_json.write_text(json.dumps({"vout_v": 5.0, "iout_max_a": 3.0}), encoding="utf-8")
    cat_json = tmp_path / "cat.json"
    cat_json.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "inductors": [
                    {
                        "part_id": "IND-E24-16U-8A",
                        "name": "Lab Verified 16uH 8A Inductor",
                        "manufacturer": "LabBench",
                        "mpn": "LB-16U-8A",
                        "lcsc": None,
                        "footprint": "SMD-1250",
                        "data_origin": "verified_datasheet",
                        "source_note": "CLI test fixture datasheet",
                        "estimated_fields": [],
                        "inductance_h": 16e-6,
                        "tolerance_ratio": 0.15,
                        "dcr_ohm": 0.015,
                        "i_sat_a": 10.0,
                        "i_rms_a": 8.5,
                        "core_type": "molded_metal_alloy",
                    }
                ],
                "capacitors": [],
                "mosfets": [],
            }
        ),
        encoding="utf-8",
    )
    out_cat = tmp_path / "cli_cat"
    proc_cat = subprocess.run(
        [
            sys.executable,
            "-m",
            "powerpilot.cli",
            "design",
            "--spec-json",
            str(spec_json),
            "--catalog-json",
            str(cat_json),
            "--out-dir",
            str(out_cat),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc_cat.returncode == 0, proc_cat.stderr
    cat_data = BuckDesignResult.model_validate(
        json.loads((out_cat / "design_report.json").read_text(encoding="utf-8"))
    )
    assert cat_data.inductor.selected.data_origin == "verified_datasheet"
    assert cat_data.inductor.selected.dcr_ohm == pytest.approx(0.015)

    # 5. Invalid CLI inputs return non-zero exit code with clear error message
    proc_bad_vout = subprocess.run(
        [
            sys.executable,
            "-m",
            "powerpilot.cli",
            "design",
            "--vout",
            "20",
            "--vin-min",
            "9",
            "--out-dir",
            str(tmp_path / "bad_vout"),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc_bad_vout.returncode != 0
    assert "vout_v" in proc_bad_vout.stderr

    proc_bad_vin = subprocess.run(
        [
            sys.executable,
            "-m",
            "powerpilot.cli",
            "design",
            "--vin-min",
            "20",
            "--out-dir",
            str(tmp_path / "bad_vin"),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc_bad_vin.returncode != 0
    assert "vin_min_v" in proc_bad_vin.stderr
