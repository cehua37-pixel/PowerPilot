"""Unit tests for SI Buck design spec schema and multi-Vin operating point solver."""

from __future__ import annotations

import json
import math

import pytest
from pydantic import ValidationError

from powerpilot.design import (
    BuckDesignSpec,
    BuckModelAssumptions,
    DeratingPolicy,
    ParasiticDrops,
    solve_operating_points,
)


def test_default_spec_si_values_and_helpers():
    spec = BuckDesignSpec()

    assert spec.vin_min_v == 9.0
    assert spec.vin_nom_v == 12.0
    assert spec.vin_max_v == 16.0
    assert spec.vout_v == 5.0
    assert spec.iout_max_a == 3.0
    assert spec.iout_min_a == 0.3
    assert spec.fsw_hz == 200_000.0
    assert spec.vout_ripple_max_v == 0.05
    assert spec.esr_ripple_share_ratio == 0.5
    assert spec.vin_ripple_max_v is None
    assert spec.resolved_vin_ripple_max_v() == pytest.approx(0.24)
    assert spec.vin_esr_ripple_share_ratio == 0.3
    assert spec.inductor_ripple_ratio_min == 0.25
    assert spec.inductor_ripple_ratio_target == 0.30
    assert spec.inductor_ripple_ratio_max == 0.35
    assert spec.vout_dc_tolerance_ratio == 0.01
    assert spec.target_efficiency_min == 0.90
    assert spec.iout_step_low_a == 1.0
    assert spec.iout_step_high_a == 3.0
    assert spec.vout_step_overshoot_max_ratio == 0.05
    assert spec.load_step_edge_s == 5e-6
    assert spec.load_step_recovery_max_s == 200e-6
    assert spec.resolved_vin_points() == [9.0, 12.0, 16.0]

    assert spec.assumptions.ambient_temp_c == 25.0
    assert spec.assumptions.max_junction_temp_c == 125.0
    assert spec.assumptions.vdrive_v == 5.0
    assert spec.assumptions.dead_time_hl_s == 50e-9
    assert spec.assumptions.dead_time_lh_s == 50e-9
    assert spec.assumptions.sw_ringing_factor == 1.25
    assert spec.assumptions.rds_on_temp_factor == 1.25
    assert spec.assumptions.inductor_core_loss_ratio_of_copper == 0.35
    assert spec.assumptions.synchronous_forced_pwm is True

    assert spec.derating.mosfet_vds_warn_ratio == 0.70
    assert spec.derating.mosfet_vds_fail_ratio == 0.80

    # Strict JSON serializability with no NaN/Inf
    dumped = json.dumps(spec.model_dump(mode="json"), allow_nan=False)
    assert json.loads(dumped)["fsw_hz"] == 200_000.0


def test_vin_points_deduplication_sorting_and_single_vin():
    spec_multi = BuckDesignSpec(vin_points_v=[16.0, 12.0, 9.0, 10.5, 12.0])
    assert spec_multi.resolved_vin_points() == [9.0, 10.5, 12.0, 16.0]

    spec_single = BuckDesignSpec(vin_min_v=12.0, vin_nom_v=12.0, vin_max_v=12.0)
    assert spec_single.resolved_vin_points() == [12.0]

    spec_custom_ripple = BuckDesignSpec(vin_ripple_max_v=0.15)
    assert spec_custom_ripple.resolved_vin_ripple_max_v() == pytest.approx(0.15)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"vout_v": 9.0, "vin_min_v": 9.0},
        {"vout_v": 10.0, "vin_min_v": 9.0},
        {"vin_min_v": 13.0, "vin_nom_v": 12.0, "vin_max_v": 16.0},
        {"vin_min_v": 9.0, "vin_nom_v": 17.0, "vin_max_v": 16.0},
        {"vin_points_v": []},
        {"vin_points_v": [8.5, 9.0, 12.0, 16.0]},
        {"vin_points_v": [9.0, 12.0, 16.5]},
        {"vin_points_v": [9.0, 16.0]},  # missing vin_nom_v
        {"fsw_hz": 0.0},
        {"fsw_hz": -100_000.0},
        {"iout_max_a": 0.0},
        {"iout_max_a": -1.0},
        {"iout_min_a": -0.1},
        {"iout_min_a": 3.5},
        {"iout_step_low_a": 3.0, "iout_step_high_a": 3.0},
        {"iout_step_low_a": 1.0, "iout_step_high_a": 3.5},
        {"vout_ripple_max_v": 0.0},
        {"vout_ripple_max_v": -0.01},
        {"vout_ripple_max_v": 5.0},
        {"vin_ripple_max_v": 0.0},
        {"vin_ripple_max_v": 9.0},
        {"esr_ripple_share_ratio": 0.0},
        {"esr_ripple_share_ratio": 1.0},
        {"vin_esr_ripple_share_ratio": 0.0},
        {"vin_esr_ripple_share_ratio": 1.0},
        {"inductor_ripple_ratio_min": 0.32, "inductor_ripple_ratio_target": 0.30},
        {"inductor_ripple_ratio_target": 0.36, "inductor_ripple_ratio_max": 0.35},
        {"inductor_ripple_ratio_max": 2.0},
        {"target_efficiency_min": 1.0},
        {"vout_step_overshoot_max_ratio": 0.5},
        {"load_step_edge_s": 0.0},
        {"load_step_recovery_max_s": -1e-6},
        {"unknown_extra_field": 123},
        {"vin_nom_v": math.nan},
        {"fsw_hz": math.inf},
        {"vout_v": -math.inf},
        {"vin_points_v": [9.0, math.nan, 12.0, 16.0]},
    ],
)
def test_invalid_design_spec_raises_validation_error(kwargs):
    with pytest.raises(ValidationError):
        BuckDesignSpec(**kwargs)


def test_invalid_assumptions_derating_and_dead_time():
    # Single dead time >= 1 / (4 * fsw) = 1.25 us at 200 kHz
    with pytest.raises(ValidationError, match="dead_time_hl_s"):
        BuckDesignSpec(assumptions=BuckModelAssumptions(dead_time_hl_s=1.25e-6, dead_time_lh_s=0.0))

    # Combined dead time >= 0.2 / fsw = 1.0 us at 200 kHz
    with pytest.raises(ValidationError, match="Total dead time"):
        BuckDesignSpec(
            assumptions=BuckModelAssumptions(dead_time_hl_s=0.5e-6, dead_time_lh_s=0.5e-6)
        )

    # Thermal ordering & bounds
    with pytest.raises(ValidationError, match="max_junction_temp_c"):
        BuckModelAssumptions(ambient_temp_c=85.0, max_junction_temp_c=85.0)
    with pytest.raises(ValidationError):
        BuckModelAssumptions(ambient_temp_c=-45.0)
    with pytest.raises(ValidationError):
        BuckModelAssumptions(max_junction_temp_c=180.0)
    with pytest.raises(ValidationError):
        BuckModelAssumptions(extra_param=1.0)

    # Derating ordering & bounds
    with pytest.raises(ValidationError, match="mosfet_vds_warn_ratio"):
        DeratingPolicy(mosfet_vds_warn_ratio=0.80, mosfet_vds_fail_ratio=0.80)
    with pytest.raises(ValidationError):
        DeratingPolicy(cap_voltage_fail_ratio=1.05)
    with pytest.raises(ValidationError):
        DeratingPolicy(unknown=0.5)

    # Parasitics validation
    with pytest.raises(ValidationError):
        ParasiticDrops(r_dcr_ohm=-0.001)
    with pytest.raises(ValidationError):
        ParasiticDrops(r_dcr_ohm=math.nan)
    with pytest.raises(ValidationError):
        ParasiticDrops(extra_ohm=0.01)


def test_analytical_operating_points_match_demo_buck_and_hand_math():
    spec = BuckDesignSpec()
    parasitics = ParasiticDrops(r_dcr_ohm=0.020, r_ds_on_hs_ohm=0.010, r_ds_on_ls_ohm=0.010)
    summary = solve_operating_points(spec, inductance_h=16e-6, parasitics=parasitics)

    assert len(summary.points) == 3
    assert [p.vin_v for p in summary.points] == [9.0, 12.0, 16.0]
    assert summary.inductance_source == "specified"
    assert summary.inductance_h == pytest.approx(16e-6)

    p9, p12, p16 = summary.points
    assert p9.is_nominal is False
    assert p12.is_nominal is True
    assert p16.is_nominal is False

    # Ideal duty ratios
    assert p9.duty_ideal == pytest.approx(5.0 / 9.0, rel=1e-12)
    assert p12.duty_ideal == pytest.approx(5.0 / 12.0, rel=1e-12)
    assert p16.duty_ideal == pytest.approx(5.0 / 16.0, rel=1e-12)

    # Phase 1 demo-buck nominal point check (12 V, L=16 uH, DCR=20 mOhm, Ron=10 mOhm)
    expected_d12 = 5.09 / 12.0
    expected_ripple12 = 5.09 * (1.0 - expected_d12) / (200_000.0 * 16e-6)
    assert p12.duty_loss == pytest.approx(expected_d12, rel=1e-9)
    assert p12.il_ripple_a == pytest.approx(0.91593, rel=1e-4)
    assert p12.il_ripple_a == pytest.approx(expected_ripple12, rel=1e-12)
    assert p12.il_ripple_ratio == pytest.approx(expected_ripple12 / 3.0, rel=1e-12)
    assert p12.il_peak_a == pytest.approx(3.0 + expected_ripple12 / 2.0, rel=1e-12)
    assert p12.il_valley_a == pytest.approx(3.0 - expected_ripple12 / 2.0, rel=1e-12)
    assert p12.il_rms_a == pytest.approx(math.sqrt(3.0**2 + expected_ripple12**2 / 12.0), rel=1e-12)

    # Worst-case point identification across 9 / 12 / 16 V
    assert summary.nominal_vin_v == 12.0
    assert summary.nominal_point.vin_v == 12.0
    assert summary.max_duty_vin_v == 9.0
    assert summary.max_duty_point.vin_v == 9.0
    assert summary.max_il_ripple_vin_v == 16.0
    assert summary.max_il_ripple_point.vin_v == 16.0
    assert summary.max_il_peak_vin_v == 16.0
    assert summary.max_il_peak_point.vin_v == 16.0

    # Strict JSON output check
    serialized = json.dumps(summary.model_dump(mode="json"), allow_nan=False)
    decoded = json.loads(serialized)
    assert len(decoded["points"]) == 3
    assert isinstance(decoded["points"][1]["duty_loss"], float)


def test_asymmetric_mosfet_rds_on_volt_second_balance():
    spec = BuckDesignSpec()
    # Asymmetric: high-side Rds_on != low-side Rds_on
    parasitics = ParasiticDrops(r_dcr_ohm=0.025, r_ds_on_hs_ohm=0.035, r_ds_on_ls_ohm=0.012)
    summary = solve_operating_points(spec, inductance_h=16e-6, parasitics=parasitics)

    for pt in summary.points:
        v_eff_off = spec.vout_v + spec.iout_max_a * (
            parasitics.r_dcr_ohm + parasitics.r_ds_on_ls_ohm
        )
        denom = pt.vin_v - spec.iout_max_a * (parasitics.r_ds_on_hs_ohm - parasitics.r_ds_on_ls_ohm)
        expected_d = v_eff_off / denom
        assert pt.duty_loss == pytest.approx(expected_d, rel=1e-12)

        # Verify on-time volt-seconds equal off-time volt-seconds
        v_l_on = (
            pt.vin_v
            - spec.vout_v
            - spec.iout_max_a * (parasitics.r_ds_on_hs_ohm + parasitics.r_dcr_ohm)
        )
        ripple_from_on = v_l_on * pt.duty_loss / (spec.fsw_hz * pt.inductance_h)
        ripple_from_off = v_eff_off * (1.0 - pt.duty_loss) / (spec.fsw_hz * pt.inductance_h)
        assert ripple_from_on == pytest.approx(ripple_from_off, rel=1e-12)
        assert pt.il_ripple_a == pytest.approx(ripple_from_off, rel=1e-12)


def test_default_reference_inductance_hits_nominal_target_ripple():
    spec = BuckDesignSpec()
    summary = solve_operating_points(spec)

    assert summary.inductance_source == "nominal_target_reference"
    expected_l_ref = 5.0 * (1.0 - 5.0 / 12.0) / (200_000.0 * (0.30 * 3.0))
    assert summary.inductance_h == pytest.approx(expected_l_ref, rel=1e-12)
    assert summary.nominal_point.il_ripple_ratio == pytest.approx(0.30, rel=1e-12)
    assert summary.nominal_point.duty_loss == pytest.approx(
        summary.nominal_point.duty_ideal, rel=1e-12
    )


def test_ccm_bcm_and_dcm_or_fccm_boundary_classification():
    # Default iout_min_a = 0.3 A at 16 V with L = 16 uH: I_crit ~ 0.54 A > 0.3 A
    spec_fccm = BuckDesignSpec(
        iout_min_a=0.3,
        assumptions=BuckModelAssumptions(synchronous_forced_pwm=True),
    )
    summary_fccm = solve_operating_points(spec_fccm, inductance_h=16e-6)
    p16_fccm = summary_fccm.max_il_ripple_point

    assert p16_fccm.i_crit_ccm_a == pytest.approx(0.537109375, rel=1e-6)
    assert p16_fccm.full_load_mode == "CCM"
    assert p16_fccm.min_load_mode == "DCM_OR_FCCM_REVERSAL"
    assert "FCCM" in p16_fccm.conduction_regime_note
    assert len(summary_fccm.model_assumptions) >= 4
    assert any("FCCM" in note for note in summary_fccm.model_assumptions)

    # Non-synchronous / diode emulation mode distinction
    spec_dem = BuckDesignSpec(
        iout_min_a=0.3,
        assumptions=BuckModelAssumptions(synchronous_forced_pwm=False),
    )
    summary_dem = solve_operating_points(spec_dem, inductance_h=16e-6)
    p16_dem = summary_dem.max_il_ripple_point
    assert p16_dem.min_load_mode == "DCM_OR_FCCM_REVERSAL"
    assert "true DCM" in p16_dem.conduction_regime_note
    assert any("diode emulation" in note for note in summary_dem.model_assumptions)

    # Exact BCM at min load (iout_min_a == i_crit_ccm_a at 16 V)
    spec_bcm_min = BuckDesignSpec(iout_min_a=p16_fccm.i_crit_ccm_a)
    summary_bcm_min = solve_operating_points(spec_bcm_min, inductance_h=16e-6)
    assert summary_bcm_min.max_il_ripple_point.min_load_mode == "BCM"
    assert summary_bcm_min.max_il_ripple_point.l_crit_min_load_h == pytest.approx(16e-6, rel=1e-9)

    # Exact BCM at full load (L == l_crit_full_load_h at 16 V)
    l_crit_16 = p16_fccm.l_crit_full_load_h
    summary_bcm_full = solve_operating_points(spec_fccm, inductance_h=l_crit_16)
    assert summary_bcm_full.max_il_ripple_point.full_load_mode == "BCM"
    assert summary_bcm_full.max_il_ripple_point.il_valley_a == pytest.approx(0.0, abs=1e-12)

    # Full-load reversal / DCM when L < l_crit_full_load_h
    summary_small_l = solve_operating_points(spec_fccm, inductance_h=0.5 * l_crit_16)
    assert summary_small_l.max_il_ripple_point.full_load_mode == "DCM_OR_FCCM_REVERSAL"
    assert summary_small_l.max_il_ripple_point.il_valley_a < 0.0

    # Zero min load leaves l_crit_min_load_h as None
    spec_zero_min = BuckDesignSpec(iout_min_a=0.0)
    summary_zero_min = solve_operating_points(spec_zero_min, inductance_h=16e-6)
    assert summary_zero_min.nominal_point.l_crit_min_load_h is None
    assert summary_zero_min.nominal_point.min_load_mode == "DCM_OR_FCCM_REVERSAL"


def test_low_vin_headroom_exhaustion_and_bad_inductance_raise_value_error():
    spec = BuckDesignSpec()

    # At Vin_min=9 V, Vout=5 V, Iout=3 A: R_dcr + R_hs >= 4/3 = 1.333... ohm forces duty_loss >= 1
    heavy_drop = ParasiticDrops(r_dcr_ohm=1.0, r_ds_on_hs_ohm=0.5, r_ds_on_ls_ohm=0.01)
    with pytest.raises(ValueError, match="Insufficient low-Vin headroom"):
        solve_operating_points(spec, inductance_h=16e-6, parasitics=heavy_drop)

    # Extreme asymmetric R_hs forces denominator <= 0 at Vin_min=9 V
    huge_hs = ParasiticDrops(r_dcr_ohm=0.01, r_ds_on_hs_ohm=3.5, r_ds_on_ls_ohm=0.01)
    with pytest.raises(ValueError, match="volt-second denominator"):
        solve_operating_points(spec, inductance_h=16e-6, parasitics=huge_hs)

    # Invalid inductance_h arguments
    for bad_l in (0.0, -16e-6, math.nan, math.inf, True):
        with pytest.raises(ValueError, match="inductance_h"):
            solve_operating_points(spec, inductance_h=bad_l)
