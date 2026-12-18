"""Unit tests for multi-Vin loss breakdown, efficiency model, and tiered margin audit."""

from __future__ import annotations

import json
import math

import pytest

from powerpilot.design import (
    BuckDesignSpec,
    BuckModelAssumptions,
    CapacitorSpec,
    ComponentCatalog,
    ComponentSelectionOverride,
    InductorSpec,
    MosfetSpec,
    analyze_losses,
    audit_design_margins,
    load_default_catalog,
    size_inductor,
    size_input_capacitor,
    size_mosfets,
    size_output_capacitor,
)


def _make_verified_analytical_catalog() -> ComponentCatalog:
    """Create a deterministic verified-datasheet test catalog with clean hand-math values."""
    return ComponentCatalog(
        inductors=[
            InductorSpec(
                part_id="VER-IND-16U",
                name="Verified Test 16uH 20mOhm Inductor",
                manufacturer="TestLab",
                mpn="TL-16U-20M",
                lcsc=None,
                footprint="SMD-1040",
                data_origin="verified_datasheet",
                source_note="Analytical unit test fixture",
                estimated_fields=[],
                inductance_h=16e-6,
                tolerance_ratio=0.10,
                dcr_ohm=0.020,
                i_sat_a=10.0,
                i_rms_a=8.0,
                core_type="molded_metal_alloy",
            )
        ],
        capacitors=[
            CapacitorSpec(
                part_id="VER-CAP-100U-35V",
                name="Verified Test 100uF 35V 10mOhm Polymer",
                manufacturer="TestLab",
                mpn="TL-100U-35V",
                lcsc=None,
                footprint="SMD-8x10.5mm",
                data_origin="verified_datasheet",
                source_note="Analytical unit test fixture",
                estimated_fields=[],
                capacitance_f=100e-6,
                tolerance_ratio=0.20,
                voltage_rated_v=35.0,
                esr_ohm=0.010,
                i_rms_rated_a=4.0,
                dielectric_type="POLYMER",
                dc_bias_table=None,
            )
        ],
        mosfets=[
            MosfetSpec(
                part_id="VER-MOS-30V-10M",
                name="Verified Test 30V 10mOhm MOSFET",
                manufacturer="TestLab",
                mpn="TL-30V-10M",
                lcsc=None,
                footprint="PDFN3x3",
                data_origin="verified_datasheet",
                source_note="Analytical unit test fixture",
                estimated_fields=[],
                v_ds_max_v=30.0,
                i_d_cont_a=25.0,
                r_ds_on_ohm=0.010,
                r_ds_on_vgs_v=4.5,
                q_g_c=15e-9,
                v_gs_max_v=20.0,
                v_f_diode_v=0.70,
                t_r_s=15e-9,
                t_f_s=15e-9,
                p_d_max_w=3.0,
            )
        ],
    )


def test_analytical_loss_breakdown_matches_hand_calculations():
    spec = BuckDesignSpec(
        iout_min_a=1.0,  # Remains strictly CCM even at light load
        assumptions=BuckModelAssumptions(
            rds_on_temp_factor=1.0,
            dead_time_hl_s=50e-9,
            dead_time_lh_s=50e-9,
            vdrive_v=5.0,
            inductor_core_loss_ratio_of_copper=0.35,
        ),
    )
    catalog = _make_verified_analytical_catalog()
    override = ComponentSelectionOverride(
        inductor_part_id="VER-IND-16U",
        cout_part_id="VER-CAP-100U-35V",
        cout_parallel=1,
        cin_part_id="VER-CAP-100U-35V",
        cin_parallel=1,
        mosfet_hs_part_id="VER-MOS-30V-10M",
        mosfet_ls_part_id="VER-MOS-30V-10M",
    )

    ind_res = size_inductor(spec, catalog, override=override)
    cout_res = size_output_capacitor(spec, ind_res, catalog, override=override)
    cin_res = size_input_capacitor(spec, ind_res, catalog, override=override)
    mos_res = size_mosfets(spec, ind_res, catalog, override=override)
    loss_res = analyze_losses(spec, ind_res, cout_res, cin_res, mos_res)

    # Verify nominal 12 V operating point hand formulas (D = 5.09 / 12, identical to Phase 1 demo)
    p12 = loss_res.nominal_point
    assert p12.vin_v == pytest.approx(12.0)
    d12 = 5.09 / 12.0
    dil12 = 5.09 * (1.0 - d12) / (200_000.0 * 16e-6)
    il_pk12 = 3.0 + 0.5 * dil12
    il_val12 = 3.0 - 0.5 * dil12
    il_rms_sq12 = 3.0**2 + (dil12**2) / 12.0
    i_hs_rms_sq12 = d12 * il_rms_sq12
    i_ls_rms_sq12 = (1.0 - d12) * il_rms_sq12
    i_cout_rms_sq12 = (dil12**2) / 12.0
    i_cin_rms_sq12 = d12 * (1.0 - d12) * (3.0**2) + (d12 * (dil12**2)) / 12.0

    exp_hs_cond = i_hs_rms_sq12 * 0.010
    exp_ls_cond = i_ls_rms_sq12 * 0.010
    exp_hs_sw = 0.5 * 12.0 * il_val12 * 15e-9 * 200_000.0 + 0.5 * 12.0 * il_pk12 * 15e-9 * 200_000.0
    # In CCM with td_hl == td_lh == 50 ns, dead-time loss simplifies strictly to 2 * Vf * Iout * td * fsw
    exp_dt = 2.0 * 0.70 * 3.0 * 50e-9 * 200_000.0
    exp_ind_cu = il_rms_sq12 * 0.020
    exp_ind_core = 0.35 * exp_ind_cu
    exp_cout_esr = i_cout_rms_sq12 * 0.010
    exp_cin_esr = i_cin_rms_sq12 * 0.010
    exp_total = (
        exp_hs_cond
        + exp_ls_cond
        + exp_hs_sw
        + exp_dt
        + exp_ind_cu
        + exp_ind_core
        + exp_cout_esr
        + exp_cin_esr
    )
    exp_eff = 15.0 / (15.0 + exp_total)

    assert p12.p_mosfet_hs_cond_w == pytest.approx(exp_hs_cond, rel=1e-6)
    assert p12.p_mosfet_ls_cond_w == pytest.approx(exp_ls_cond, rel=1e-6)
    assert p12.p_mosfet_hs_sw_w == pytest.approx(exp_hs_sw, rel=1e-6)
    assert p12.p_mosfet_ls_sw_w == 0.0
    assert p12.p_dead_time_ls_w == pytest.approx(exp_dt, rel=1e-6)
    assert p12.p_inductor_copper_w == pytest.approx(exp_ind_cu, rel=1e-6)
    assert p12.p_inductor_core_approx_w == pytest.approx(exp_ind_core, rel=1e-6)
    assert p12.p_cout_esr_w == pytest.approx(exp_cout_esr, rel=1e-6)
    assert p12.p_cin_esr_w == pytest.approx(exp_cin_esr, rel=1e-6)
    assert p12.p_loss_modeled_total_w == pytest.approx(exp_total, rel=1e-6)
    assert p12.efficiency_modeled == pytest.approx(exp_eff, rel=1e-6)

    # Verify core loss scales as (dIL / dIL_nom)^2 across Vin points (16 V > 12 V > 9 V)
    p9, _, p16 = loss_res.points
    assert p16.p_inductor_core_approx_w == pytest.approx(
        exp_ind_core * ((p16.il_ripple_a / p12.il_ripple_a) ** 2), rel=1e-6
    )
    assert p9.p_inductor_core_approx_w < p12.p_inductor_core_approx_w < p16.p_inductor_core_approx_w

    # Gate drive reference loss is positive, accurate, and NOT counted in p_loss_modeled_total_w
    exp_gate_ref = (15e-9 + 15e-9) * 5.0 * 200_000.0
    assert loss_res.p_gate_drive_ref_w == pytest.approx(exp_gate_ref, rel=1e-9)
    assert loss_res.p_gate_drive_ref_w > 0.0
    assert p12.p_loss_modeled_total_w == pytest.approx(exp_total, rel=1e-12)
    assert "Steinmetz" in loss_res.core_loss_model_note

    # Unmodeled boundary disclosure check
    boundaries_joined = " ".join(loss_res.unmodeled_loss_boundaries).lower()
    assert "gate drive" in boundaries_joined
    assert "quiescent" in boundaries_joined
    assert "qrr" in boundaries_joined and "coss" in boundaries_joined
    assert "skin" in boundaries_joined
    assert "pcb" in boundaries_joined

    # All-verified + CCM-at-light-load audit should be pure PASS
    audit = audit_design_margins(spec, ind_res, cout_res, cin_res, mos_res, loss_res)
    assert audit.overall_electrical_status == "PASS"
    assert audit.overall_status == "PASS"
    assert audit.fail_count == 0
    assert audit.warn_count == 0


def test_asymmetric_dead_time_distinguishes_peak_and_valley_currents():
    spec = BuckDesignSpec(
        assumptions=BuckModelAssumptions(
            rds_on_temp_factor=1.0,
            dead_time_hl_s=80e-9,
            dead_time_lh_s=20e-9,
        )
    )
    catalog = _make_verified_analytical_catalog()
    ind_res = size_inductor(spec, catalog)
    cout_res = size_output_capacitor(spec, ind_res, catalog)
    cin_res = size_input_capacitor(spec, ind_res, catalog)
    mos_res = size_mosfets(spec, ind_res, catalog)
    loss_res = analyze_losses(spec, ind_res, cout_res, cin_res, mos_res)

    p12 = loss_res.nominal_point
    expected_dt = 0.70 * (p12.il_peak_a * 80e-9 + p12.il_valley_a * 20e-9) * 200_000.0
    symmetric_dt = 2.0 * 0.70 * 3.0 * 50e-9 * 200_000.0
    assert p12.p_dead_time_ls_w == pytest.approx(expected_dt, rel=1e-9)
    assert p12.p_dead_time_ls_w > symmetric_dt  # Longer HL edge carries higher peak current


def test_nominal_auto_selection_passes_all_electrical_checks_without_fail():
    spec = BuckDesignSpec()
    catalog = load_default_catalog()

    ind_res = size_inductor(spec, catalog)
    cout_res = size_output_capacitor(spec, ind_res, catalog)
    cin_res = size_input_capacitor(spec, ind_res, catalog)
    mos_res = size_mosfets(spec, ind_res, catalog)
    loss_res = analyze_losses(spec, ind_res, cout_res, cin_res, mos_res)
    audit = audit_design_margins(spec, ind_res, cout_res, cin_res, mos_res, loss_res)

    assert loss_res.worst_efficiency_modeled >= spec.target_efficiency_min
    assert audit.fail_count == 0
    assert audit.failed_check_ids == []
    assert audit.get_check("efficiency_target").severity == "PASS"
    assert audit.get_check("full_load_ccm").severity == "PASS"
    assert audit.get_check("inductor_isat_derating").severity == "PASS"
    assert audit.get_check("inductor_irms_derating").severity == "PASS"
    assert audit.get_check("vout_ripple_budget").severity == "PASS"
    assert audit.get_check("cin_ripple_current_derating").severity == "PASS"
    assert "D=0.5" in audit.get_check("cin_ripple_current_derating").message
    assert audit.get_check("mosfet_hs_vds_derating").severity == "PASS"
    assert audit.get_check("mosfet_ls_vds_derating").severity == "PASS"
    assert audit.get_check("light_load_mode").severity == "WARN"
    assert audit.get_check("catalog_provenance_notice").severity == "WARN"
    assert audit.overall_status == "WARN"

    # Strict JSON serializability without NaN/Inf
    for obj in (loss_res, audit):
        dumped = json.dumps(obj.model_dump(mode="json"), allow_nan=False)
        assert isinstance(json.loads(dumped), dict)


def test_sample_test_override_triggers_expected_inductor_failures_and_recommendations():
    spec = BuckDesignSpec()
    catalog = load_default_catalog()
    override = ComponentSelectionOverride(
        inductor_part_id="LCSC-C168076",
        cout_part_id="LCSC-C45783",
        cout_parallel=2,
        cin_part_id="LCSC-C45783",
        cin_parallel=3,
        mosfet_hs_part_id="LCSC-C700953",
        mosfet_ls_part_id="LCSC-C700953",
    )

    ind_res = size_inductor(spec, catalog, override=override)
    cout_res = size_output_capacitor(spec, ind_res, catalog, override=override)
    cin_res = size_input_capacitor(spec, ind_res, catalog, override=override)
    mos_res = size_mosfets(spec, ind_res, catalog, override=override)
    loss_res = analyze_losses(spec, ind_res, cout_res, cin_res, mos_res)
    audit = audit_design_margins(spec, ind_res, cout_res, cin_res, mos_res, loss_res)

    assert audit.overall_status == "FAIL"
    assert audit.overall_electrical_status == "FAIL"

    isat_chk = audit.get_check("inductor_isat_derating")
    assert isat_chk.severity == "FAIL"
    assert isat_chk.actual_value > 1.0  # Tol peak ~4.08 A > Isat 3.5 A
    assert "SATURATION" in isat_chk.message.upper()
    assert isat_chk.recommendation is not None

    irms_chk = audit.get_check("inductor_irms_derating")
    assert irms_chk.severity == "FAIL"
    assert irms_chk.actual_value > 1.0  # RMS ~3.04 A > Irms 2.7 A
    assert irms_chk.recommendation is not None

    rip_chk = audit.get_check("inductor_ripple_ratio_nom")
    assert rip_chk.severity == "FAIL"  # 10 uH yields ~49% nominal ripple >> 35%
    assert rip_chk.recommendation is not None


def test_high_vin_high_ripple_vgs_and_efficiency_tiered_alerts():
    catalog = load_default_catalog()

    # 1. High Vin (24..36 V) with undersized 30 V MOSFET & 25 V Cin + high-ESR Cout
    spec_hv = BuckDesignSpec(vin_min_v=24.0, vin_nom_v=30.0, vin_max_v=36.0, vout_v=5.0)
    override_bad = ComponentSelectionOverride(
        cout_part_id="CAP-ALEC-220U-35V-SMD",
        cout_parallel=1,  # 75 mOhm ESR * ~1 A ripple > 50 mV pp -> FAIL
        cin_part_id="CAP-MLCC-22U-25V-1210-X7R",
        cin_parallel=2,  # 36 V / 25 V = 1.44 -> FAIL
        mosfet_hs_part_id="MOS-N-30V-10M-PDFN3X3",  # 45 V / 30 V = 1.50 -> FAIL
        mosfet_ls_part_id="MOS-N-30V-6M-PDFN5X6",
    )
    ind_hv = size_inductor(spec_hv, catalog)
    cout_hv = size_output_capacitor(spec_hv, ind_hv, catalog, override=override_bad)
    cin_hv = size_input_capacitor(spec_hv, ind_hv, catalog, override=override_bad)
    mos_hv = size_mosfets(spec_hv, ind_hv, catalog, override=override_bad)
    loss_hv = analyze_losses(spec_hv, ind_hv, cout_hv, cin_hv, mos_hv)
    audit_hv = audit_design_margins(spec_hv, ind_hv, cout_hv, cin_hv, mos_hv, loss_hv)

    assert audit_hv.overall_status == "FAIL"
    assert audit_hv.get_check("mosfet_hs_vds_derating").severity == "FAIL"
    assert audit_hv.get_check("mosfet_ls_vds_derating").severity == "FAIL"
    assert audit_hv.get_check("cin_voltage_derating").severity == "FAIL"
    assert audit_hv.get_check("vout_ripple_budget").severity == "FAIL"
    assert "ideal" in audit_hv.get_check("mosfet_hs_vds_derating").message.lower()

    # 2. Marginal Vout ripple (exact RC <= max < linear sum upper bound) -> WARN
    # 1x CAP-POLY-100U-25V-SMD (100 uF, ESR 24 mOhm):
    # v_cap ~6.75 mV, v_esr ~25.9 mV, sum ~32.7 mV > 28 mV, exact ~26.2 mV <= 28 mV.
    spec_mid_ripple = BuckDesignSpec(vout_ripple_max_v=0.028)
    ind_mid = size_inductor(spec_mid_ripple, catalog)
    cout_mid = size_output_capacitor(
        spec_mid_ripple,
        ind_mid,
        catalog,
        override=ComponentSelectionOverride(cout_part_id="CAP-POLY-100U-25V-SMD", cout_parallel=1),
    )
    assert cout_mid.v_ripple_exact_rc_v <= 0.028 < cout_mid.v_ripple_sum_upper_v
    cin_mid = size_input_capacitor(spec_mid_ripple, ind_mid, catalog)
    mos_mid = size_mosfets(spec_mid_ripple, ind_mid, catalog)
    loss_mid = analyze_losses(spec_mid_ripple, ind_mid, cout_mid, cin_mid, mos_mid)
    audit_mid = audit_design_margins(spec_mid_ripple, ind_mid, cout_mid, cin_mid, mos_mid, loss_mid)
    assert audit_mid.get_check("vout_ripple_budget").severity == "WARN"

    # 3. Tight modeled efficiency (within [target, target + 0.02)) -> WARN; below target -> FAIL
    worst_eff = loss_mid.worst_efficiency_modeled
    spec_eff_warn = BuckDesignSpec(target_efficiency_min=round(worst_eff - 0.01, 4))
    audit_eff_warn = audit_design_margins(
        spec_eff_warn, ind_mid, cout_mid, cin_mid, mos_mid, loss_mid
    )
    assert audit_eff_warn.get_check("efficiency_target").severity == "WARN"

    spec_eff_fail = BuckDesignSpec(target_efficiency_min=min(0.995, worst_eff + 0.01))
    audit_eff_fail = audit_design_margins(
        spec_eff_fail, ind_mid, cout_mid, cin_mid, mos_mid, loss_mid
    )
    assert audit_eff_fail.get_check("efficiency_target").severity == "FAIL"

    # 4. Vdrive exceeding MOSFET Vgs_max (15 V > AO3400A 12 V) -> FAIL on mosfet_vgs_limit
    spec_vgs = BuckDesignSpec(assumptions=BuckModelAssumptions(vdrive_v=15.0))
    ind_vgs = size_inductor(spec_vgs, catalog)
    cout_vgs = size_output_capacitor(spec_vgs, ind_vgs, catalog)
    cin_vgs = size_input_capacitor(spec_vgs, ind_vgs, catalog)
    mos_vgs = size_mosfets(
        spec_vgs,
        ind_vgs,
        catalog,
        override=ComponentSelectionOverride(
            mosfet_hs_part_id="LCSC-C700953", mosfet_ls_part_id="LCSC-C700953"
        ),
    )
    loss_vgs = analyze_losses(spec_vgs, ind_vgs, cout_vgs, cin_vgs, mos_vgs)
    audit_vgs = audit_design_margins(spec_vgs, ind_vgs, cout_vgs, cin_vgs, mos_vgs, loss_vgs)
    assert audit_vgs.get_check("mosfet_vgs_limit").severity == "FAIL"
    assert math.isfinite(loss_vgs.worst_efficiency_modeled)
