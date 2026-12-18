"""Unit tests for analytical L, Cout, Cin, and MOSFET sizing and catalog selection."""

from __future__ import annotations

import json
import math

import pytest

from powerpilot.design import (
    BuckDesignSpec,
    ComponentCatalog,
    ComponentSelectionOverride,
    load_default_catalog,
    size_inductor,
    size_input_capacitor,
    size_mosfets,
    size_output_capacitor,
)
from powerpilot.design.sizing import _exact_piecewise_rc_ripple_v


def test_nominal_buck_analytical_sizing_matches_hand_calculations():
    spec = BuckDesignSpec()  # 9/12/16 V (nom 12 V) -> 5 V / 3 A @ 200 kHz
    catalog = load_default_catalog()

    # 1. Inductor sizing
    ind_res = size_inductor(spec, catalog)
    expected_l_target = 5.0 * (1.0 - 5.0 / 12.0) / (200_000.0 * (0.30 * 3.0))
    expected_l_min = 5.0 * (1.0 - 5.0 / 12.0) / (200_000.0 * (0.35 * 3.0))
    expected_l_max = 5.0 * (1.0 - 5.0 / 12.0) / (200_000.0 * (0.25 * 3.0))

    assert ind_res.l_target_nom_h == pytest.approx(expected_l_target, rel=1e-9)
    assert ind_res.l_min_for_ripple_max_h == pytest.approx(expected_l_min, rel=1e-9)
    assert ind_res.l_max_for_ripple_min_h == pytest.approx(expected_l_max, rel=1e-9)
    assert ind_res.e24_nearest_h == pytest.approx(16e-6)
    assert ind_res.e24_next_up_h == pytest.approx(18e-6)
    assert ind_res.selection_source == "catalog_auto"
    assert ind_res.meets_all_constraints is True
    assert ind_res.selected.inductance_h == pytest.approx(16e-6)
    assert 0.25 <= ind_res.il_ripple_nom_ratio <= 0.35
    assert ind_res.il_ripple_worst_vin_v == pytest.approx(16.0)
    assert ind_res.il_peak_worst_tol_a > ind_res.il_peak_worst_nom_l_a
    assert ind_res.il_peak_worst_tol_a / ind_res.selected.i_sat_a <= (
        spec.derating.inductor_isat_fail_ratio
    )
    assert ind_res.il_rms_worst_a / ind_res.selected.i_rms_a <= (
        spec.derating.inductor_irms_fail_ratio
    )

    # 2. Output capacitor sizing
    cout_res = size_output_capacitor(spec, ind_res, catalog)
    assert cout_res.v_ripple_esr_budget_v == pytest.approx(0.025)
    assert cout_res.v_ripple_cap_budget_v == pytest.approx(0.025)
    assert cout_res.esr_max_ohm == pytest.approx(0.025 / ind_res.il_ripple_worst_a, rel=1e-12)
    assert cout_res.c_min_ripple_f == pytest.approx(
        ind_res.il_ripple_worst_a / (8.0 * spec.fsw_hz * 0.025), rel=1e-12
    )
    expected_c_dyn = (ind_res.selected.inductance_h * (3.0**2 - 1.0**2)) / (
        2.0 * 5.0 * (5.0 * 0.05)
    )
    assert cout_res.c_dyn_energy_ref_f == pytest.approx(expected_c_dyn, rel=1e-12)
    assert cout_res.i_cout_rms_worst_a == pytest.approx(
        ind_res.il_ripple_worst_a / math.sqrt(12.0), rel=1e-12
    )
    assert cout_res.meets_all_constraints is True
    assert 0.0 < cout_res.dc_bias_factor <= 1.0
    assert cout_res.c_eff_total_f == pytest.approx(
        cout_res.n_parallel * cout_res.c_eff_unit_f, rel=1e-12
    )
    assert max(cout_res.v_ripple_cap_actual_v, cout_res.v_ripple_esr_actual_v) <= (
        cout_res.v_ripple_exact_rc_v + 1e-12
    )
    assert cout_res.v_ripple_exact_rc_v <= cout_res.v_ripple_sum_upper_v <= 0.05

    # 3. Input capacitor sizing & wide-Vin D=0.5 worst-case point
    cin_res = size_input_capacitor(spec, ind_res, catalog)
    assert cin_res.worst_case_includes_d05 is True
    assert cin_res.vin_d05_v is not None and 9.0 < cin_res.vin_d05_v < 12.0
    assert cin_res.i_cin_rms_d05_a is not None and cin_res.i_cin_rms_d05_a >= 1.5
    assert cin_res.d_worst_for_cin == pytest.approx(0.5)
    assert cin_res.i_cin_rms_worst_a >= 1.5
    discrete_9v = next(pt for pt in cin_res.per_point_stresses if pt.vin_v == 9.0)
    assert cin_res.i_cin_rms_worst_a > discrete_9v.i_cin_rms_a
    assert cin_res.c_in_min_f == pytest.approx(
        (3.0 * 0.25) / (spec.fsw_hz * (0.24 * 0.7)), rel=1e-12
    )
    assert cin_res.esr_in_max_ohm == pytest.approx(
        (0.24 * 0.3) / ind_res.il_peak_worst_tol_a, rel=1e-12
    )
    assert cin_res.meets_all_constraints is True
    assert cin_res.v_in_ripple_sum_upper_v <= cin_res.vin_ripple_max_v

    # 4. MOSFET sizing & per-point RMS hand verification
    mos_res = size_mosfets(spec, ind_res, catalog)
    assert mos_res.v_ds_ideal_max_v == pytest.approx(16.0)
    assert mos_res.v_ds_with_ringing_v == pytest.approx(16.0 * 1.25)
    assert mos_res.i_hs_rms_worst_vin_v == pytest.approx(9.0)
    assert mos_res.i_ls_rms_worst_vin_v == pytest.approx(16.0)
    assert mos_res.i_d_peak_worst_a == pytest.approx(ind_res.il_peak_worst_tol_a, rel=1e-12)
    assert mos_res.i_d_peak_worst_nom_l_a == pytest.approx(ind_res.il_peak_worst_nom_l_a, rel=1e-12)

    p9 = ind_res.operating_summary.points[0]
    p16 = ind_res.operating_summary.points[-1]
    assert mos_res.i_hs_rms_worst_a == pytest.approx(
        math.sqrt(p9.duty_loss * (3.0**2 + p9.il_ripple_a**2 / 12.0)), rel=1e-12
    )
    assert mos_res.i_ls_rms_worst_a == pytest.approx(
        math.sqrt((1.0 - p16.duty_loss) * (3.0**2 + p16.il_ripple_a**2 / 12.0)), rel=1e-12
    )
    assert mos_res.high_side.meets_all_constraints is True
    assert mos_res.low_side.meets_all_constraints is True

    # Strict JSON output without NaN/Inf for all four result objects
    for obj in (ind_res, cout_res, cin_res, mos_res):
        raw_json = json.dumps(obj.model_dump(mode="json"), allow_nan=False)
        assert isinstance(json.loads(raw_json), dict)


def test_exact_piecewise_rc_ripple_limiting_cases_and_demo_buck_match():
    fsw = 200_000.0
    il_pp = 0.9159348958333333
    duty = 5.09 / 12.0
    c_f = 47e-6

    # Zero ESR collapses strictly to pure capacitive ripple dIL / (8 * fsw * C)
    v_cap_only = il_pp / (8.0 * fsw * c_f)
    assert _exact_piecewise_rc_ripple_v(il_pp, duty, fsw, c_f, 0.0) == pytest.approx(
        v_cap_only, rel=1e-12
    )

    # Large ESR (tau > max(ton, toff)/2) collapses strictly to ESR-dominated ripple dIL * ESR
    esr_huge = 0.200  # tau = 9.4 us >> 1.44 us
    assert _exact_piecewise_rc_ripple_v(il_pp, duty, fsw, c_f, esr_huge) == pytest.approx(
        il_pp * esr_huge, rel=1e-12
    )

    # Phase 1 demo-buck intermediate regime (47 uF, 12 mOhm): ~14.73 mV (vs 23.17 mV linear upper)
    v_demo_exact = _exact_piecewise_rc_ripple_v(il_pp, duty, fsw, c_f, 0.012)
    assert v_demo_exact == pytest.approx(0.014731, rel=1e-3)
    assert v_demo_exact < v_cap_only + il_pp * 0.012


def test_input_capacitor_excludes_d05_when_duty_range_does_not_span_half():
    spec_high_vin = BuckDesignSpec(vin_min_v=14.0, vin_nom_v=16.0, vin_max_v=20.0, vout_v=5.0)
    catalog = load_default_catalog()

    ind_res = size_inductor(spec_high_vin, catalog)
    cin_res = size_input_capacitor(spec_high_vin, ind_res, catalog)

    assert cin_res.worst_case_includes_d05 is False
    assert cin_res.vin_d05_v is None
    assert cin_res.i_cin_rms_d05_a is None
    assert cin_res.i_cin_rms_worst_vin_v == pytest.approx(14.0)
    assert cin_res.d_worst_for_cin < 0.5


def test_high_vin_sensitivity_upgrades_inductance_cin_and_mosfet_voltage():
    catalog = load_default_catalog()
    nom_spec = BuckDesignSpec()
    nom_ind = size_inductor(nom_spec, catalog)
    nom_cin = size_input_capacitor(nom_spec, nom_ind, catalog)
    nom_mos = size_mosfets(nom_spec, nom_ind, catalog)

    high_vin_spec = BuckDesignSpec(vin_min_v=24.0, vin_nom_v=30.0, vin_max_v=36.0, vout_v=5.0)
    hv_ind = size_inductor(high_vin_spec, catalog)
    hv_cin = size_input_capacitor(high_vin_spec, hv_ind, catalog)
    hv_mos = size_mosfets(high_vin_spec, hv_ind, catalog)

    assert hv_ind.meets_all_constraints is True
    assert hv_ind.selected.inductance_h > nom_ind.selected.inductance_h
    assert hv_cin.meets_all_constraints is True
    assert hv_cin.selected.voltage_rated_v >= 50.0
    assert hv_cin.selected.voltage_rated_v > nom_cin.selected.voltage_rated_v
    assert hv_mos.high_side.meets_all_constraints is True
    assert hv_mos.low_side.meets_all_constraints is True
    assert hv_mos.high_side.selected.v_ds_max_v >= 60.0
    assert hv_mos.low_side.selected.v_ds_max_v >= 60.0
    assert hv_mos.high_side.selected.v_ds_max_v > nom_mos.high_side.selected.v_ds_max_v


def test_high_load_sensitivity_5a_and_6a_upgrade_current_tiers():
    catalog = load_default_catalog()
    nom_spec = BuckDesignSpec()
    nom_ind = size_inductor(nom_spec, catalog)
    nom_cout = size_output_capacitor(nom_spec, nom_ind, catalog)
    nom_cin = size_input_capacitor(nom_spec, nom_ind, catalog)
    nom_mos = size_mosfets(nom_spec, nom_ind, catalog)

    # 5 V / 5 A: 10 uH high-current tier strictly hits [25%, 35%] ripple window
    spec_5a = BuckDesignSpec(iout_max_a=5.0, iout_step_low_a=1.0, iout_step_high_a=5.0)
    ind_5a = size_inductor(spec_5a, catalog)
    assert ind_5a.meets_all_constraints is True
    assert ind_5a.selected.part_id == "IND-E24-10U-10A"
    assert 0.25 <= ind_5a.il_ripple_nom_ratio <= 0.35

    # 5 V / 6 A: switches to high-current inductor (transparent fallback without 8.2 uH template),
    # higher Cin/Cout ripple capability, and lower-Rds_on high-side MOSFET
    spec_6a = BuckDesignSpec(iout_max_a=6.0, iout_step_low_a=1.0, iout_step_high_a=6.0)
    ind_6a = size_inductor(spec_6a, catalog)
    cout_6a = size_output_capacitor(spec_6a, ind_6a, catalog)
    cin_6a = size_input_capacitor(spec_6a, ind_6a, catalog)
    mos_6a = size_mosfets(spec_6a, ind_6a, catalog)

    assert ind_6a.selected.part_id in ("IND-E24-10U-10A", "IND-E24-6U8-8A")
    assert ind_6a.selected.i_sat_a > nom_ind.selected.i_sat_a
    assert ind_6a.selected.i_rms_a > nom_ind.selected.i_rms_a
    assert ind_6a.selection_source == "catalog_fallback"
    assert any("ripple ratio" in note.lower() for note in ind_6a.selection_notes)

    assert cout_6a.meets_all_constraints is True
    assert cout_6a.i_rms_rated_total_a > nom_cout.i_rms_rated_total_a
    assert cin_6a.meets_all_constraints is True
    assert cin_6a.i_rms_rated_total_a > nom_cin.i_rms_rated_total_a
    assert cin_6a.n_parallel > nom_cin.n_parallel

    assert mos_6a.high_side.meets_all_constraints is True
    assert mos_6a.low_side.meets_all_constraints is True
    assert mos_6a.high_side.selected.r_ds_on_ohm < nom_mos.high_side.selected.r_ds_on_ohm


def test_verified_sample_test_override_injection_preserves_provenance_and_flags_limits():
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

    # Provenance preserved end-to-end
    assert ind_res.selection_source == "override"
    assert ind_res.selected.lcsc == "C168076"
    assert ind_res.selected.data_origin == "verified_eprj3"
    assert ind_res.selected.estimated_fields == []
    # C168076 (Isat=3.5 A, Irms=2.7 A) is undersized for 3 A load and must be transparently flagged
    assert ind_res.meets_all_constraints is False
    assert ind_res.il_peak_worst_tol_a > ind_res.selected.i_sat_a
    assert any("Isat" in note for note in ind_res.selection_notes)

    assert cout_res.selection_source == "override"
    assert cout_res.n_parallel == 2
    assert cout_res.selected.lcsc == "C45783"
    assert cout_res.selected.data_origin == "verified_eprj3"

    assert cin_res.selection_source == "override"
    assert cin_res.n_parallel == 3
    assert cin_res.selected.lcsc == "C45783"
    assert cin_res.selected.data_origin == "verified_eprj3"

    assert mos_res.high_side.selection_source == "override"
    assert mos_res.low_side.selection_source == "override"
    assert mos_res.high_side.selected.lcsc == "C700953"
    assert mos_res.low_side.selected.lcsc == "C700953"
    assert mos_res.high_side.selected.data_origin == "verified_eprj3"
    assert {"v_f_diode_v", "t_r_s", "t_f_s"} <= set(mos_res.high_side.selected.estimated_fields)


def test_empty_catalog_raises_clear_value_error():
    spec = BuckDesignSpec()
    empty = ComponentCatalog()
    with pytest.raises(ValueError, match="no inductors"):
        size_inductor(spec, empty)
