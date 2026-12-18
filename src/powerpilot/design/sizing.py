"""Analytical sizing and catalog selection for synchronous Buck power-stage components."""

from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from powerpilot.design.catalog import (
    CapacitorSpec,
    ComponentCatalog,
    DielectricType,
    InductorSpec,
    MosfetSpec,
    nearest_e24,
    next_e24_up,
)
from powerpilot.design.operating_point import (
    MultiPointOperatingSummary,
    ParasiticDrops,
    solve_operating_points,
)
from powerpilot.design.schema import BuckDesignSpec

SelectionSource = Literal["catalog_auto", "catalog_fallback", "override"]
MosfetRole = Literal["high_side", "low_side"]

_ZERO_TOL = 1e-12
_MAX_AUTO_PARALLEL = 6
_DIELECTRIC_RANK: dict[DielectricType, int] = {
    "MLCC_X7R": 0,
    "MLCC_X5R": 1,
    "POLYMER": 2,
    "AL_ELEC": 3,
}


def _excess(value: float, limit: float) -> float:
    diff = value - limit
    return 0.0 if diff <= _ZERO_TOL else float(diff)


def _exact_piecewise_rc_ripple_v(
    il_ripple_a: float,
    duty: float,
    fsw_hz: float,
    c_eff_f: float,
    esr_ohm: float,
) -> float:
    """Exact steady-state CCM peak-to-peak Vout ripple for triangular i_C into ideal C + ESR.

    Integrates i_C(t) piecewise over t_on = D * T_s and t_off = (1 - D) * T_s and finds exact
    extrema of v_out,ac(t) = v_C(t) + R_esr * i_C(t). Accounts for phase shift between capacitive
    and resistive terms, yielding max(V_cap, V_esr) <= V_exact <= V_cap + V_esr.
    """
    period_s = 1.0 / fsw_hz
    t_on_s = duty * period_s
    t_off_s = (1.0 - duty) * period_s
    tau_s = esr_ohm * c_eff_f

    if tau_s <= 0.5 * t_on_s:
        v_min = -il_ripple_a * (t_on_s**2 + 4.0 * tau_s**2) / (8.0 * c_eff_f * t_on_s)
    else:
        v_min = -0.5 * esr_ohm * il_ripple_a

    if tau_s <= 0.5 * t_off_s:
        v_max = il_ripple_a * (t_off_s**2 + 4.0 * tau_s**2) / (8.0 * c_eff_f * t_off_s)
    else:
        v_max = 0.5 * esr_ohm * il_ripple_a

    return float(v_max - v_min)


class ComponentSelectionOverride(BaseModel):
    """Optional explicit component overrides for sensitivity studies or legacy BOM checks."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    inductor_part_id: str | None = None
    cout_part_id: str | None = None
    cout_parallel: int | None = Field(default=None, ge=1, le=20)
    cin_part_id: str | None = None
    cin_parallel: int | None = Field(default=None, ge=1, le=20)
    mosfet_hs_part_id: str | None = None
    mosfet_ls_part_id: str | None = None


class InductorSizingResult(BaseModel):
    """Analytical inductor targets, catalog selection, and multi-Vin worst-case stress."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    l_target_nom_h: float
    l_min_for_ripple_max_h: float
    l_max_for_ripple_min_h: float
    e24_nearest_h: float
    e24_next_up_h: float
    selected: InductorSpec
    selection_source: SelectionSource
    meets_all_constraints: bool
    selection_notes: list[str]
    il_ripple_nom_a: float
    il_ripple_nom_ratio: float
    il_ripple_worst_a: float
    il_ripple_worst_vin_v: float
    il_peak_worst_nom_l_a: float
    il_peak_worst_tol_a: float
    il_rms_worst_a: float
    i_sat_utilization_ratio: float
    i_rms_utilization_ratio: float
    operating_summary: MultiPointOperatingSummary


class OutputCapSizingResult(BaseModel):
    """Output capacitor ripple budget breakdown, dynamic reference, and catalog selection."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    v_ripple_esr_budget_v: float
    v_ripple_cap_budget_v: float
    esr_max_ohm: float
    c_min_ripple_f: float
    c_dyn_energy_ref_f: float
    c_dyn_energy_ref_note: str
    i_cout_rms_worst_a: float
    selected: CapacitorSpec
    n_parallel: int
    selection_source: SelectionSource
    meets_all_constraints: bool
    selection_notes: list[str]
    dc_bias_factor: float
    c_eff_unit_f: float
    c_eff_total_f: float
    esr_eff_total_ohm: float
    i_rms_rated_total_a: float
    v_ripple_cap_actual_v: float
    v_ripple_esr_actual_v: float
    v_ripple_sum_upper_v: float
    v_ripple_exact_rc_v: float
    v_ripple_exact_rc_vin_v: float
    ripple_phase_note: str
    voltage_utilization_ratio: float
    ripple_current_utilization_ratio: float


class InputCapPointStress(BaseModel):
    """Input capacitor RMS ripple current at one discrete Vin operating point."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    vin_v: float
    duty_loss: float
    il_ripple_a: float
    i_cin_rms_a: float


class InputCapSizingResult(BaseModel):
    """Input capacitor sizing including wide-Vin D=0.5 worst-case ripple current check."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    vin_ripple_max_v: float
    v_in_ripple_esr_budget_v: float
    v_in_ripple_cap_budget_v: float
    per_point_stresses: list[InputCapPointStress]
    worst_case_includes_d05: bool
    vin_d05_v: float | None
    i_cin_rms_d05_a: float | None
    d_worst_for_cin: float
    i_cin_rms_worst_a: float
    i_cin_rms_worst_vin_v: float
    c_in_min_f: float
    esr_in_max_ohm: float
    il_peak_ref_a: float
    selected: CapacitorSpec
    n_parallel: int
    selection_source: SelectionSource
    meets_all_constraints: bool
    selection_notes: list[str]
    dc_bias_factor_at_vin_max: float
    c_eff_unit_at_vin_max_f: float
    c_eff_total_at_vin_max_f: float
    esr_eff_total_ohm: float
    i_rms_rated_total_a: float
    v_in_ripple_cap_actual_v: float
    v_in_ripple_esr_actual_v: float
    v_in_ripple_sum_upper_v: float
    voltage_utilization_ratio: float
    ripple_current_utilization_ratio: float


class MosfetPointStress(BaseModel):
    """High-side and low-side MOSFET RMS and peak currents at one discrete Vin point."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    vin_v: float
    duty_loss: float
    i_hs_rms_a: float
    i_ls_rms_a: float
    i_d_peak_nom_l_a: float


class MosfetRoleSelection(BaseModel):
    """Selected MOSFET and derating utilization for either high-side or low-side switch."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    role: MosfetRole
    selected: MosfetSpec
    selection_source: SelectionSource
    meets_all_constraints: bool
    selection_notes: list[str]
    i_rms_worst_a: float
    i_rms_worst_vin_v: float
    v_ds_utilization_ratio: float
    i_d_rms_utilization_ratio: float
    v_gs_utilization_ratio: float
    loss_proxy_nom_w: float


class MosfetSizingResult(BaseModel):
    """High-side and low-side MOSFET stress analysis and catalog selection."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    v_ds_ideal_max_v: float
    v_ds_with_ringing_v: float
    i_hs_rms_worst_a: float
    i_hs_rms_worst_vin_v: float
    i_ls_rms_worst_a: float
    i_ls_rms_worst_vin_v: float
    i_d_peak_worst_nom_l_a: float
    i_d_peak_worst_a: float
    per_point_stresses: list[MosfetPointStress]
    high_side: MosfetRoleSelection
    low_side: MosfetRoleSelection


def _evaluate_inductor_candidate(
    spec: BuckDesignSpec,
    ind: InductorSpec,
    base_parasitics: ParasiticDrops,
) -> dict:
    cand_parasitics = ParasiticDrops(
        r_dcr_ohm=ind.dcr_ohm,
        r_ds_on_hs_ohm=base_parasitics.r_ds_on_hs_ohm,
        r_ds_on_ls_ohm=base_parasitics.r_ds_on_ls_ohm,
    )
    op_summary = solve_operating_points(
        spec, inductance_h=ind.inductance_h, parasitics=cand_parasitics
    )
    nom_pt = op_summary.nominal_point
    worst_ripple_pt = op_summary.max_il_ripple_point

    il_ripple_worst_a = worst_ripple_pt.il_ripple_a
    il_peak_worst_nom_l_a = op_summary.max_il_peak_point.il_peak_a
    # Negative inductance tolerance L_min = L * (1 - tol) scales delta_iL by 1 / (1 - tol).
    il_ripple_worst_tol_a = il_ripple_worst_a / (1.0 - ind.tolerance_ratio)
    il_peak_worst_tol_a = float(spec.iout_max_a + 0.5 * il_ripple_worst_tol_a)
    il_rms_worst_a = float(max(pt.il_rms_a for pt in op_summary.points))

    isat_util = float(il_peak_worst_tol_a / ind.i_sat_a)
    irms_util = float(il_rms_worst_a / ind.i_rms_a)

    isat_excess = _excess(isat_util, spec.derating.inductor_isat_fail_ratio)
    irms_excess = _excess(irms_util, spec.derating.inductor_irms_fail_ratio)
    isat_warn_excess = _excess(isat_util, spec.derating.inductor_isat_warn_ratio)
    irms_warn_excess = _excess(irms_util, spec.derating.inductor_irms_warn_ratio)
    ripple_low_excess = _excess(spec.inductor_ripple_ratio_min, nom_pt.il_ripple_ratio)
    ripple_high_excess = _excess(nom_pt.il_ripple_ratio, spec.inductor_ripple_ratio_max)
    ripple_excess = max(ripple_low_excess, ripple_high_excess)

    safety_violation = isat_excess + irms_excess
    meets_all = safety_violation == 0.0 and ripple_excess == 0.0

    notes: list[str] = []
    if isat_excess > 0.0:
        notes.append(
            f"Isat derating exceeded: worst tol peak {il_peak_worst_tol_a:.3f} A / "
            f"{ind.i_sat_a:.3f} A = {isat_util:.3f} > fail limit "
            f"{spec.derating.inductor_isat_fail_ratio:.2f}."
        )
    elif isat_warn_excess > 0.0:
        notes.append(
            f"Isat utilization {isat_util:.3f} exceeds warn threshold "
            f"{spec.derating.inductor_isat_warn_ratio:.2f} (within fail limit)."
        )
    if irms_excess > 0.0:
        notes.append(
            f"Irms derating exceeded: worst RMS {il_rms_worst_a:.3f} A / "
            f"{ind.i_rms_a:.3f} A = {irms_util:.3f} > fail limit "
            f"{spec.derating.inductor_irms_fail_ratio:.2f}."
        )
    elif irms_warn_excess > 0.0:
        notes.append(
            f"Irms utilization {irms_util:.3f} exceeds warn threshold "
            f"{spec.derating.inductor_irms_warn_ratio:.2f} (within fail limit)."
        )
    if ripple_low_excess > 0.0:
        notes.append(
            f"Nominal ripple ratio {nom_pt.il_ripple_ratio:.4f} is below "
            f"inductor_ripple_ratio_min {spec.inductor_ripple_ratio_min:.4f}."
        )
    elif ripple_high_excess > 0.0:
        notes.append(
            f"Nominal ripple ratio {nom_pt.il_ripple_ratio:.4f} exceeds "
            f"inductor_ripple_ratio_max {spec.inductor_ripple_ratio_max:.4f}."
        )

    return {
        "ind": ind,
        "op_summary": op_summary,
        "nom_pt": nom_pt,
        "worst_ripple_pt": worst_ripple_pt,
        "il_peak_worst_nom_l_a": float(il_peak_worst_nom_l_a),
        "il_peak_worst_tol_a": il_peak_worst_tol_a,
        "il_rms_worst_a": il_rms_worst_a,
        "isat_util": isat_util,
        "irms_util": irms_util,
        "safety_violation": safety_violation,
        "warn_violation": isat_warn_excess + irms_warn_excess,
        "ripple_excess": ripple_excess,
        "meets_all": meets_all,
        "notes": notes,
    }


def size_inductor(
    spec: BuckDesignSpec,
    catalog: ComponentCatalog,
    parasitics: ParasiticDrops | None = None,
    override: ComponentSelectionOverride | None = None,
) -> InductorSizingResult:
    """Compute analytical nominal inductance bounds and select a power inductor from catalog."""
    base_parasitics = parasitics if parasitics is not None else ParasiticDrops()
    ref_summary = solve_operating_points(spec, inductance_h=None, parasitics=base_parasitics)
    ref_nom = ref_summary.nominal_point
    v_eff_off_nom = spec.vout_v + spec.iout_max_a * (
        base_parasitics.r_dcr_ohm + base_parasitics.r_ds_on_ls_ohm
    )
    volt_sec_nom = v_eff_off_nom * (1.0 - ref_nom.duty_loss)

    l_target_nom_h = float(
        volt_sec_nom / (spec.fsw_hz * spec.inductor_ripple_ratio_target * spec.iout_max_a)
    )
    l_min_for_ripple_max_h = float(
        volt_sec_nom / (spec.fsw_hz * spec.inductor_ripple_ratio_max * spec.iout_max_a)
    )
    l_max_for_ripple_min_h = float(
        volt_sec_nom / (spec.fsw_hz * spec.inductor_ripple_ratio_min * spec.iout_max_a)
    )
    e24_nearest_h = nearest_e24(l_target_nom_h)
    e24_next_up_h = next_e24_up(l_target_nom_h)

    if override is not None and override.inductor_part_id is not None:
        ind = catalog.get_inductor(override.inductor_part_id)
        chosen = _evaluate_inductor_candidate(spec, ind, base_parasitics)
        source: SelectionSource = "override"
        notes = [f"Selected via explicit override part_id={ind.part_id!r}.", *chosen["notes"]]
    else:
        if not catalog.inductors:
            raise ValueError("ComponentCatalog contains no inductors")
        evaluations: list[dict] = []
        skipped_headroom = 0
        for ind in catalog.inductors:
            try:
                evaluations.append(_evaluate_inductor_candidate(spec, ind, base_parasitics))
            except ValueError:
                skipped_headroom += 1
        if not evaluations:
            raise ValueError("No catalog inductor maintains feasible duty cycle across Vin range")

        passing = [ev for ev in evaluations if ev["meets_all"]]
        if passing:
            chosen = min(
                passing,
                key=lambda ev: (
                    0 if ev["warn_violation"] == 0.0 else 1,
                    abs(math.log(ev["ind"].inductance_h / l_target_nom_h)),
                    ev["ind"].dcr_ohm,
                    ev["ind"].part_id,
                ),
            )
            source = "catalog_auto"
            notes = [
                (
                    f"Auto-selected {chosen['ind'].part_id} ({chosen['ind'].inductance_h * 1e6:.3g} uH, "
                    f"DCR {chosen['ind'].dcr_ohm * 1e3:.1f} mOhm) meeting nominal ripple window "
                    f"[{spec.inductor_ripple_ratio_min:.0%}, {spec.inductor_ripple_ratio_max:.0%}] "
                    "and saturation/RMS derating limits."
                ),
                *chosen["notes"],
            ]
        else:
            chosen = min(
                evaluations,
                key=lambda ev: (
                    ev["safety_violation"],
                    ev["ripple_excess"],
                    abs(math.log(ev["ind"].inductance_h / l_target_nom_h)),
                    ev["ind"].dcr_ohm,
                    ev["ind"].part_id,
                ),
            )
            source = "catalog_fallback"
            notes = [
                (
                    f"Fallback selection {chosen['ind'].part_id}: no catalog inductor satisfied all "
                    "ripple-band and current-derating constraints simultaneously; picked minimum-"
                    "violation candidate."
                ),
                *chosen["notes"],
            ]
        if skipped_headroom > 0:
            notes.append(
                f"Skipped {skipped_headroom} catalog inductor(s) whose DCR exhausted low-Vin headroom."
            )

    return InductorSizingResult(
        l_target_nom_h=l_target_nom_h,
        l_min_for_ripple_max_h=l_min_for_ripple_max_h,
        l_max_for_ripple_min_h=l_max_for_ripple_min_h,
        e24_nearest_h=e24_nearest_h,
        e24_next_up_h=e24_next_up_h,
        selected=chosen["ind"],
        selection_source=source,
        meets_all_constraints=chosen["meets_all"],
        selection_notes=notes,
        il_ripple_nom_a=float(chosen["nom_pt"].il_ripple_a),
        il_ripple_nom_ratio=float(chosen["nom_pt"].il_ripple_ratio),
        il_ripple_worst_a=float(chosen["worst_ripple_pt"].il_ripple_a),
        il_ripple_worst_vin_v=float(chosen["worst_ripple_pt"].vin_v),
        il_peak_worst_nom_l_a=chosen["il_peak_worst_nom_l_a"],
        il_peak_worst_tol_a=chosen["il_peak_worst_tol_a"],
        il_rms_worst_a=chosen["il_rms_worst_a"],
        i_sat_utilization_ratio=chosen["isat_util"],
        i_rms_utilization_ratio=chosen["irms_util"],
        operating_summary=chosen["op_summary"],
    )


def _evaluate_output_cap_candidate(
    spec: BuckDesignSpec,
    inductor_result: InductorSizingResult,
    cap: CapacitorSpec,
    n_parallel: int,
    i_cout_rms_worst_a: float,
    v_ripple_cap_budget_v: float,
    v_ripple_esr_budget_v: float,
) -> dict:
    il_ripple_worst_a = inductor_result.il_ripple_worst_a
    c_eff_unit_f, dc_bias_factor = cap.effective_capacitance_f(spec.vout_v)
    c_eff_total_f = float(n_parallel * c_eff_unit_f)
    esr_eff_total_ohm = float(cap.esr_ohm / n_parallel)
    i_rms_rated_total_a = float(n_parallel * cap.i_rms_rated_a)

    v_ripple_cap_actual_v = float(il_ripple_worst_a / (8.0 * spec.fsw_hz * c_eff_total_f))
    v_ripple_esr_actual_v = float(il_ripple_worst_a * esr_eff_total_ohm)
    v_ripple_sum_upper_v = float(v_ripple_cap_actual_v + v_ripple_esr_actual_v)

    exact_by_vin = [
        (
            pt.vin_v,
            _exact_piecewise_rc_ripple_v(
                pt.il_ripple_a, pt.duty_loss, spec.fsw_hz, c_eff_total_f, esr_eff_total_ohm
            ),
        )
        for pt in inductor_result.operating_summary.points
    ]
    worst_exact_vin_v, v_ripple_exact_rc_v = max(exact_by_vin, key=lambda item: item[1])

    v_util = float(spec.vout_v / cap.voltage_rated_v)
    irms_util = float(i_cout_rms_worst_a / i_rms_rated_total_a)

    v_excess = _excess(v_util, spec.derating.cap_voltage_fail_ratio)
    irms_excess = _excess(irms_util, spec.derating.cap_ripple_fail_ratio)
    ripple_excess = _excess(v_ripple_sum_upper_v, spec.vout_ripple_max_v)

    v_warn_excess = _excess(v_util, spec.derating.cap_voltage_warn_ratio)
    irms_warn_excess = _excess(irms_util, spec.derating.cap_ripple_warn_ratio)
    split_cap_excess = _excess(v_ripple_cap_actual_v, v_ripple_cap_budget_v)
    split_esr_excess = _excess(v_ripple_esr_actual_v, v_ripple_esr_budget_v)

    safety_violation = v_excess + irms_excess
    meets_all = safety_violation == 0.0 and ripple_excess == 0.0

    notes: list[str] = []
    if v_excess > 0.0:
        notes.append(
            f"Voltage derating exceeded: Vout {spec.vout_v:.3g} V / "
            f"{cap.voltage_rated_v:.3g} V = {v_util:.3f} > fail limit "
            f"{spec.derating.cap_voltage_fail_ratio:.2f}."
        )
    elif v_warn_excess > 0.0:
        notes.append(
            f"Voltage utilization {v_util:.3f} exceeds warn threshold "
            f"{spec.derating.cap_voltage_warn_ratio:.2f}."
        )
    if irms_excess > 0.0:
        notes.append(
            f"Ripple current derating exceeded: {i_cout_rms_worst_a:.3f} A / "
            f"{i_rms_rated_total_a:.3f} A = {irms_util:.3f} > fail limit "
            f"{spec.derating.cap_ripple_fail_ratio:.2f}."
        )
    elif irms_warn_excess > 0.0:
        notes.append(
            f"Ripple current utilization {irms_util:.3f} exceeds warn threshold "
            f"{spec.derating.cap_ripple_warn_ratio:.2f}."
        )
    if ripple_excess > 0.0:
        notes.append(
            f"Conservative Vout ripple upper bound {v_ripple_sum_upper_v * 1e3:.2f} mV pp "
            f"exceeds limit {spec.vout_ripple_max_v * 1e3:.2f} mV pp."
        )
    notes.append(
        f"DC bias at Vout={spec.vout_v:.3g} V ({cap.dielectric_type}): factor={dc_bias_factor:.3f}, "
        f"C_eff={n_parallel}x{c_eff_unit_f * 1e6:.2f} uF = {c_eff_total_f * 1e6:.2f} uF."
    )

    return {
        "cap": cap,
        "n_parallel": n_parallel,
        "dc_bias_factor": float(dc_bias_factor),
        "c_eff_unit_f": float(c_eff_unit_f),
        "c_eff_total_f": c_eff_total_f,
        "esr_eff_total_ohm": esr_eff_total_ohm,
        "i_rms_rated_total_a": i_rms_rated_total_a,
        "v_ripple_cap_actual_v": v_ripple_cap_actual_v,
        "v_ripple_esr_actual_v": v_ripple_esr_actual_v,
        "v_ripple_sum_upper_v": v_ripple_sum_upper_v,
        "v_ripple_exact_rc_v": float(v_ripple_exact_rc_v),
        "v_ripple_exact_rc_vin_v": float(worst_exact_vin_v),
        "v_util": v_util,
        "irms_util": irms_util,
        "safety_violation": safety_violation,
        "ripple_excess": ripple_excess,
        "warn_violation": v_warn_excess + irms_warn_excess,
        "split_violation": split_cap_excess + split_esr_excess,
        "meets_all": meets_all,
        "notes": notes,
    }


def size_output_capacitor(
    spec: BuckDesignSpec,
    inductor_result: InductorSizingResult,
    catalog: ComponentCatalog,
    override: ComponentSelectionOverride | None = None,
) -> OutputCapSizingResult:
    """Compute output capacitor ripple/dynamic requirements and select parallel Cout from catalog."""
    il_ripple_worst_a = inductor_result.il_ripple_worst_a
    v_ripple_esr_budget_v = float(spec.vout_ripple_max_v * spec.esr_ripple_share_ratio)
    v_ripple_cap_budget_v = float(spec.vout_ripple_max_v * (1.0 - spec.esr_ripple_share_ratio))
    esr_max_ohm = float(v_ripple_esr_budget_v / il_ripple_worst_a)
    c_min_ripple_f = float(il_ripple_worst_a / (8.0 * spec.fsw_hz * v_ripple_cap_budget_v))

    delta_v_step_v = spec.vout_v * spec.vout_step_overshoot_max_ratio
    c_dyn_energy_ref_f = float(
        (
            inductor_result.selected.inductance_h
            * (spec.iout_step_high_a**2 - spec.iout_step_low_a**2)
        )
        / (2.0 * spec.vout_v * delta_v_step_v)
    )
    i_cout_rms_worst_a = float(il_ripple_worst_a / math.sqrt(12.0))

    override_id = override.cout_part_id if override is not None else None
    override_n = override.cout_parallel if override is not None else None
    n_candidates = (
        [override_n] if override_n is not None else list(range(1, _MAX_AUTO_PARALLEL + 1))
    )

    if override_id is not None:
        cap_list = [catalog.get_capacitor(override_id)]
        is_override = True
    else:
        if not catalog.capacitors:
            raise ValueError("ComponentCatalog contains no capacitors")
        cap_list = list(catalog.capacitors)
        is_override = False

    evaluations = [
        _evaluate_output_cap_candidate(
            spec=spec,
            inductor_result=inductor_result,
            cap=cap,
            n_parallel=n_par,
            i_cout_rms_worst_a=i_cout_rms_worst_a,
            v_ripple_cap_budget_v=v_ripple_cap_budget_v,
            v_ripple_esr_budget_v=v_ripple_esr_budget_v,
        )
        for cap in cap_list
        for n_par in n_candidates
    ]

    passing = [ev for ev in evaluations if ev["meets_all"]]
    if is_override:
        chosen = (
            min(
                passing,
                key=lambda ev: (
                    0 if ev["warn_violation"] == 0.0 else 1,
                    0 if ev["split_violation"] == 0.0 else 1,
                    ev["n_parallel"],
                    ev["v_ripple_sum_upper_v"],
                ),
            )
            if passing
            else min(
                evaluations,
                key=lambda ev: (
                    ev["safety_violation"],
                    ev["ripple_excess"],
                    ev["n_parallel"],
                ),
            )
        )
        source: SelectionSource = "override"
        notes = [
            f"Selected via explicit override part_id={chosen['cap'].part_id!r} (x{chosen['n_parallel']}).",
            *chosen["notes"],
        ]
    elif passing:
        chosen = min(
            passing,
            key=lambda ev: (
                0 if ev["warn_violation"] == 0.0 else 1,
                0 if ev["split_violation"] == 0.0 else 1,
                _DIELECTRIC_RANK[ev["cap"].dielectric_type],
                ev["n_parallel"],
                ev["v_ripple_sum_upper_v"],
                ev["cap"].part_id,
            ),
        )
        source = "catalog_auto"
        notes = [
            (
                f"Auto-selected {chosen['n_parallel']}x {chosen['cap'].part_id} "
                f"({chosen['cap'].dielectric_type}) meeting Vout ripple upper bound "
                f"({chosen['v_ripple_sum_upper_v'] * 1e3:.2f} mV <= "
                f"{spec.vout_ripple_max_v * 1e3:.2f} mV) and derating limits."
            ),
            *chosen["notes"],
        ]
    else:
        chosen = min(
            evaluations,
            key=lambda ev: (
                ev["safety_violation"],
                ev["ripple_excess"],
                _DIELECTRIC_RANK[ev["cap"].dielectric_type],
                ev["n_parallel"],
                ev["cap"].part_id,
            ),
        )
        source = "catalog_fallback"
        notes = [
            (
                f"Fallback selection {chosen['n_parallel']}x {chosen['cap'].part_id}: no catalog "
                "combination satisfied all Vout ripple and derating constraints; picked minimum-"
                "violation candidate."
            ),
            *chosen["notes"],
        ]

    c_dyn_note = (
        "Open-loop inductor energy transfer upper-bound reference for load unload "
        f"{spec.iout_step_high_a:.3g} A -> {spec.iout_step_low_a:.3g} A within "
        f"{spec.vout_step_overshoot_max_ratio * 100.0:.1f}% overshoot; closed-loop bandwidth and "
        "compensator speed govern actual transient response (verified in Phase 5)."
    )
    ripple_phase_note = (
        "Capacitive ripple lags ESR ripple in phase over a triangular current cycle; therefore "
        "exact piecewise RC peak-to-peak ripple satisfies max(V_cap, V_esr) <= V_exact <= "
        "V_cap + V_esr (linear sum used as conservative design margin upper bound)."
    )

    return OutputCapSizingResult(
        v_ripple_esr_budget_v=v_ripple_esr_budget_v,
        v_ripple_cap_budget_v=v_ripple_cap_budget_v,
        esr_max_ohm=esr_max_ohm,
        c_min_ripple_f=c_min_ripple_f,
        c_dyn_energy_ref_f=c_dyn_energy_ref_f,
        c_dyn_energy_ref_note=c_dyn_note,
        i_cout_rms_worst_a=i_cout_rms_worst_a,
        selected=chosen["cap"],
        n_parallel=chosen["n_parallel"],
        selection_source=source,
        meets_all_constraints=chosen["meets_all"],
        selection_notes=notes,
        dc_bias_factor=chosen["dc_bias_factor"],
        c_eff_unit_f=chosen["c_eff_unit_f"],
        c_eff_total_f=chosen["c_eff_total_f"],
        esr_eff_total_ohm=chosen["esr_eff_total_ohm"],
        i_rms_rated_total_a=chosen["i_rms_rated_total_a"],
        v_ripple_cap_actual_v=chosen["v_ripple_cap_actual_v"],
        v_ripple_esr_actual_v=chosen["v_ripple_esr_actual_v"],
        v_ripple_sum_upper_v=chosen["v_ripple_sum_upper_v"],
        v_ripple_exact_rc_v=chosen["v_ripple_exact_rc_v"],
        v_ripple_exact_rc_vin_v=chosen["v_ripple_exact_rc_vin_v"],
        ripple_phase_note=ripple_phase_note,
        voltage_utilization_ratio=chosen["v_util"],
        ripple_current_utilization_ratio=chosen["irms_util"],
    )


def _cin_rms_current_a(iout_a: float, duty: float, il_ripple_a: float) -> float:
    return float(math.sqrt(duty * (1.0 - duty) * (iout_a**2) + (duty * (il_ripple_a**2)) / 12.0))


def _evaluate_input_cap_candidate(
    spec: BuckDesignSpec,
    cap: CapacitorSpec,
    n_parallel: int,
    i_cin_rms_worst_a: float,
    d_worst_for_cin: float,
    il_peak_ref_a: float,
    vin_ripple_max_v: float,
    v_in_ripple_cap_budget_v: float,
    v_in_ripple_esr_budget_v: float,
) -> dict:
    c_eff_unit_f, dc_bias_factor = cap.effective_capacitance_f(spec.vin_max_v)
    c_eff_total_f = float(n_parallel * c_eff_unit_f)
    esr_eff_total_ohm = float(cap.esr_ohm / n_parallel)
    i_rms_rated_total_a = float(n_parallel * cap.i_rms_rated_a)

    v_in_ripple_cap_actual_v = float(
        (spec.iout_max_a * d_worst_for_cin * (1.0 - d_worst_for_cin))
        / (spec.fsw_hz * c_eff_total_f)
    )
    v_in_ripple_esr_actual_v = float(il_peak_ref_a * esr_eff_total_ohm)
    v_in_ripple_sum_upper_v = float(v_in_ripple_cap_actual_v + v_in_ripple_esr_actual_v)

    v_util = float(spec.vin_max_v / cap.voltage_rated_v)
    irms_util = float(i_cin_rms_worst_a / i_rms_rated_total_a)

    v_excess = _excess(v_util, spec.derating.cap_voltage_fail_ratio)
    irms_excess = _excess(irms_util, spec.derating.cap_ripple_fail_ratio)
    ripple_excess = _excess(v_in_ripple_sum_upper_v, vin_ripple_max_v)

    v_warn_excess = _excess(v_util, spec.derating.cap_voltage_warn_ratio)
    irms_warn_excess = _excess(irms_util, spec.derating.cap_ripple_warn_ratio)
    split_cap_excess = _excess(v_in_ripple_cap_actual_v, v_in_ripple_cap_budget_v)
    split_esr_excess = _excess(v_in_ripple_esr_actual_v, v_in_ripple_esr_budget_v)

    safety_violation = v_excess + irms_excess
    meets_all = safety_violation == 0.0 and ripple_excess == 0.0

    notes: list[str] = []
    if v_excess > 0.0:
        notes.append(
            f"Voltage derating exceeded: Vin_max {spec.vin_max_v:.3g} V / "
            f"{cap.voltage_rated_v:.3g} V = {v_util:.3f} > fail limit "
            f"{spec.derating.cap_voltage_fail_ratio:.2f}."
        )
    elif v_warn_excess > 0.0:
        notes.append(
            f"Voltage utilization {v_util:.3f} exceeds warn threshold "
            f"{spec.derating.cap_voltage_warn_ratio:.2f} (within fail limit)."
        )
    if irms_excess > 0.0:
        notes.append(
            f"Input RMS ripple current derating exceeded: {i_cin_rms_worst_a:.3f} A / "
            f"{i_rms_rated_total_a:.3f} A = {irms_util:.3f} > fail limit "
            f"{spec.derating.cap_ripple_fail_ratio:.2f}."
        )
    elif irms_warn_excess > 0.0:
        notes.append(
            f"Input RMS ripple utilization {irms_util:.3f} exceeds warn threshold "
            f"{spec.derating.cap_ripple_warn_ratio:.2f}."
        )
    if ripple_excess > 0.0:
        notes.append(
            f"Input voltage ripple upper bound {v_in_ripple_sum_upper_v * 1e3:.2f} mV pp "
            f"exceeds limit {vin_ripple_max_v * 1e3:.2f} mV pp."
        )
    notes.append(
        f"DC bias at Vin_max={spec.vin_max_v:.3g} V ({cap.dielectric_type}): "
        f"factor={dc_bias_factor:.3f}, C_eff={n_parallel}x{c_eff_unit_f * 1e6:.2f} uF = "
        f"{c_eff_total_f * 1e6:.2f} uF."
    )

    return {
        "cap": cap,
        "n_parallel": n_parallel,
        "dc_bias_factor": float(dc_bias_factor),
        "c_eff_unit_f": float(c_eff_unit_f),
        "c_eff_total_f": c_eff_total_f,
        "esr_eff_total_ohm": esr_eff_total_ohm,
        "i_rms_rated_total_a": i_rms_rated_total_a,
        "v_in_ripple_cap_actual_v": v_in_ripple_cap_actual_v,
        "v_in_ripple_esr_actual_v": v_in_ripple_esr_actual_v,
        "v_in_ripple_sum_upper_v": v_in_ripple_sum_upper_v,
        "v_util": v_util,
        "irms_util": irms_util,
        "safety_violation": safety_violation,
        "ripple_excess": ripple_excess,
        "warn_violation": v_warn_excess + irms_warn_excess,
        "split_violation": split_cap_excess + split_esr_excess,
        "meets_all": meets_all,
        "notes": notes,
    }


def size_input_capacitor(
    spec: BuckDesignSpec,
    inductor_result: InductorSizingResult,
    catalog: ComponentCatalog,
    override: ComponentSelectionOverride | None = None,
) -> InputCapSizingResult:
    """Compute input capacitor RMS ripple (including D=0.5 worst point) and select Cin."""
    op_summary = inductor_result.operating_summary
    per_point = [
        InputCapPointStress(
            vin_v=pt.vin_v,
            duty_loss=pt.duty_loss,
            il_ripple_a=pt.il_ripple_a,
            i_cin_rms_a=_cin_rms_current_a(spec.iout_max_a, pt.duty_loss, pt.il_ripple_a),
        )
        for pt in op_summary.points
    ]

    d_min = min(pt.duty_loss for pt in op_summary.points)
    d_max = max(pt.duty_loss for pt in op_summary.points)
    worst_case_includes_d05 = (d_min <= 0.5 + _ZERO_TOL) and (0.5 - _ZERO_TOL <= d_max)

    vin_d05_v: float | None = None
    i_cin_rms_d05_a: float | None = None
    if worst_case_includes_d05:
        p = op_summary.parasitics
        v_eff_off = spec.vout_v + spec.iout_max_a * (p.r_dcr_ohm + p.r_ds_on_ls_ohm)
        vin_d05_v = float(2.0 * v_eff_off + spec.iout_max_a * (p.r_ds_on_hs_ohm - p.r_ds_on_ls_ohm))
        il_ripple_d05_a = float(
            v_eff_off * 0.5 / (spec.fsw_hz * inductor_result.selected.inductance_h)
        )
        i_cin_rms_d05_a = _cin_rms_current_a(spec.iout_max_a, 0.5, il_ripple_d05_a)

    best_discrete = max(per_point, key=lambda item: item.i_cin_rms_a)
    if (
        i_cin_rms_d05_a is not None
        and vin_d05_v is not None
        and (i_cin_rms_d05_a >= best_discrete.i_cin_rms_a)
    ):
        i_cin_rms_worst_a = i_cin_rms_d05_a
        i_cin_rms_worst_vin_v = vin_d05_v
    else:
        i_cin_rms_worst_a = best_discrete.i_cin_rms_a
        i_cin_rms_worst_vin_v = best_discrete.vin_v

    if worst_case_includes_d05:
        d_worst_for_cin = 0.5
    else:
        d_worst_for_cin = float(
            max(op_summary.points, key=lambda pt: pt.duty_loss * (1.0 - pt.duty_loss)).duty_loss
        )

    vin_ripple_max_v = spec.resolved_vin_ripple_max_v()
    v_in_ripple_esr_budget_v = float(vin_ripple_max_v * spec.vin_esr_ripple_share_ratio)
    v_in_ripple_cap_budget_v = float(vin_ripple_max_v * (1.0 - spec.vin_esr_ripple_share_ratio))
    il_peak_ref_a = inductor_result.il_peak_worst_tol_a

    c_in_min_f = float(
        (spec.iout_max_a * d_worst_for_cin * (1.0 - d_worst_for_cin))
        / (spec.fsw_hz * v_in_ripple_cap_budget_v)
    )
    esr_in_max_ohm = float(v_in_ripple_esr_budget_v / il_peak_ref_a)

    override_id = override.cin_part_id if override is not None else None
    override_n = override.cin_parallel if override is not None else None
    n_candidates = (
        [override_n] if override_n is not None else list(range(1, _MAX_AUTO_PARALLEL + 1))
    )

    if override_id is not None:
        cap_list = [catalog.get_capacitor(override_id)]
        is_override = True
    else:
        if not catalog.capacitors:
            raise ValueError("ComponentCatalog contains no capacitors")
        cap_list = list(catalog.capacitors)
        is_override = False

    evaluations = [
        _evaluate_input_cap_candidate(
            spec=spec,
            cap=cap,
            n_parallel=n_par,
            i_cin_rms_worst_a=i_cin_rms_worst_a,
            d_worst_for_cin=d_worst_for_cin,
            il_peak_ref_a=il_peak_ref_a,
            vin_ripple_max_v=vin_ripple_max_v,
            v_in_ripple_cap_budget_v=v_in_ripple_cap_budget_v,
            v_in_ripple_esr_budget_v=v_in_ripple_esr_budget_v,
        )
        for cap in cap_list
        for n_par in n_candidates
    ]

    passing = [ev for ev in evaluations if ev["meets_all"]]
    if is_override:
        chosen = (
            min(
                passing,
                key=lambda ev: (
                    0 if ev["warn_violation"] == 0.0 else 1,
                    0 if ev["split_violation"] == 0.0 else 1,
                    ev["n_parallel"],
                    ev["v_in_ripple_sum_upper_v"],
                ),
            )
            if passing
            else min(
                evaluations,
                key=lambda ev: (
                    ev["safety_violation"],
                    ev["ripple_excess"],
                    ev["n_parallel"],
                ),
            )
        )
        source: SelectionSource = "override"
        notes = [
            f"Selected via explicit override part_id={chosen['cap'].part_id!r} (x{chosen['n_parallel']}).",
            *chosen["notes"],
        ]
    elif passing:
        chosen = min(
            passing,
            key=lambda ev: (
                0 if ev["warn_violation"] == 0.0 else 1,
                0 if ev["split_violation"] == 0.0 else 1,
                _DIELECTRIC_RANK[ev["cap"].dielectric_type],
                ev["n_parallel"],
                ev["v_in_ripple_sum_upper_v"],
                ev["cap"].part_id,
            ),
        )
        source = "catalog_auto"
        notes = [
            (
                f"Auto-selected {chosen['n_parallel']}x {chosen['cap'].part_id} "
                f"({chosen['cap'].voltage_rated_v:.3g} V {chosen['cap'].dielectric_type}) "
                f"meeting Vin_max={spec.vin_max_v:.3g} V derating and worst-case RMS "
                f"{i_cin_rms_worst_a:.3f} A."
            ),
            *chosen["notes"],
        ]
    else:
        chosen = min(
            evaluations,
            key=lambda ev: (
                ev["safety_violation"],
                ev["ripple_excess"],
                _DIELECTRIC_RANK[ev["cap"].dielectric_type],
                ev["n_parallel"],
                ev["cap"].part_id,
            ),
        )
        source = "catalog_fallback"
        notes = [
            (
                f"Fallback selection {chosen['n_parallel']}x {chosen['cap'].part_id}: no catalog "
                "combination satisfied all input voltage/ripple/RMS derating limits; picked "
                "minimum-violation candidate."
            ),
            *chosen["notes"],
        ]

    if worst_case_includes_d05 and vin_d05_v is not None and i_cin_rms_d05_a is not None:
        notes.append(
            f"Wide-Vin D=0.5 point included at Vin={vin_d05_v:.3f} V "
            f"(I_cin_rms={i_cin_rms_d05_a:.3f} A)."
        )

    return InputCapSizingResult(
        vin_ripple_max_v=vin_ripple_max_v,
        v_in_ripple_esr_budget_v=v_in_ripple_esr_budget_v,
        v_in_ripple_cap_budget_v=v_in_ripple_cap_budget_v,
        per_point_stresses=per_point,
        worst_case_includes_d05=worst_case_includes_d05,
        vin_d05_v=vin_d05_v,
        i_cin_rms_d05_a=i_cin_rms_d05_a,
        d_worst_for_cin=d_worst_for_cin,
        i_cin_rms_worst_a=float(i_cin_rms_worst_a),
        i_cin_rms_worst_vin_v=float(i_cin_rms_worst_vin_v),
        c_in_min_f=c_in_min_f,
        esr_in_max_ohm=esr_in_max_ohm,
        il_peak_ref_a=float(il_peak_ref_a),
        selected=chosen["cap"],
        n_parallel=chosen["n_parallel"],
        selection_source=source,
        meets_all_constraints=chosen["meets_all"],
        selection_notes=notes,
        dc_bias_factor_at_vin_max=chosen["dc_bias_factor"],
        c_eff_unit_at_vin_max_f=chosen["c_eff_unit_f"],
        c_eff_total_at_vin_max_f=chosen["c_eff_total_f"],
        esr_eff_total_ohm=chosen["esr_eff_total_ohm"],
        i_rms_rated_total_a=chosen["i_rms_rated_total_a"],
        v_in_ripple_cap_actual_v=chosen["v_in_ripple_cap_actual_v"],
        v_in_ripple_esr_actual_v=chosen["v_in_ripple_esr_actual_v"],
        v_in_ripple_sum_upper_v=chosen["v_in_ripple_sum_upper_v"],
        voltage_utilization_ratio=chosen["v_util"],
        ripple_current_utilization_ratio=chosen["irms_util"],
    )


def _evaluate_mosfet_candidate(
    spec: BuckDesignSpec,
    role: MosfetRole,
    mos: MosfetSpec,
    v_ds_with_ringing_v: float,
    i_rms_worst_a: float,
    i_rms_nom_a: float,
) -> dict:
    v_ds_util = float(v_ds_with_ringing_v / mos.v_ds_max_v)
    i_d_rms_util = float(i_rms_worst_a / mos.i_d_cont_a)
    v_gs_util = float(spec.assumptions.vdrive_v / mos.v_gs_max_v)

    vds_excess = _excess(v_ds_util, spec.derating.mosfet_vds_fail_ratio)
    id_excess = _excess(i_d_rms_util, spec.derating.mosfet_id_rms_fail_ratio)
    vgs_excess = _excess(spec.assumptions.vdrive_v, mos.v_gs_max_v)
    overdrive_deficit = _excess(mos.r_ds_on_vgs_v, spec.assumptions.vdrive_v)

    vds_warn_excess = _excess(v_ds_util, spec.derating.mosfet_vds_warn_ratio)
    id_warn_excess = _excess(i_d_rms_util, spec.derating.mosfet_id_rms_warn_ratio)

    r_hot = mos.r_ds_on_ohm * spec.assumptions.rds_on_temp_factor
    p_cond_nom = (i_rms_nom_a**2) * r_hot
    p_gate_nom = mos.q_g_c * spec.assumptions.vdrive_v * spec.fsw_hz
    if role == "high_side":
        p_sw_nom = 0.5 * spec.vin_nom_v * spec.iout_max_a * (mos.t_r_s + mos.t_f_s) * spec.fsw_hz
        loss_proxy_nom_w = float(p_cond_nom + p_sw_nom + p_gate_nom)
    else:
        t_dead_total_s = spec.assumptions.dead_time_hl_s + spec.assumptions.dead_time_lh_s
        p_dead_nom = mos.v_f_diode_v * spec.iout_max_a * t_dead_total_s * spec.fsw_hz
        loss_proxy_nom_w = float(p_cond_nom + p_gate_nom + p_dead_nom)

    hard_violation = vds_excess + id_excess + vgs_excess
    meets_all = hard_violation == 0.0 and overdrive_deficit == 0.0

    notes: list[str] = []
    if vds_excess > 0.0:
        notes.append(
            f"Vds derating exceeded: {v_ds_with_ringing_v:.2f} V / {mos.v_ds_max_v:.3g} V = "
            f"{v_ds_util:.3f} > fail limit {spec.derating.mosfet_vds_fail_ratio:.2f}."
        )
    elif vds_warn_excess > 0.0:
        notes.append(
            f"Vds utilization {v_ds_util:.3f} exceeds warn threshold "
            f"{spec.derating.mosfet_vds_warn_ratio:.2f} (within fail limit)."
        )
    if id_excess > 0.0:
        notes.append(
            f"Id RMS derating exceeded: {i_rms_worst_a:.3f} A / {mos.i_d_cont_a:.3g} A = "
            f"{i_d_rms_util:.3f} > fail limit {spec.derating.mosfet_id_rms_fail_ratio:.2f}."
        )
    elif id_warn_excess > 0.0:
        notes.append(
            f"Id RMS utilization {i_d_rms_util:.3f} exceeds warn threshold "
            f"{spec.derating.mosfet_id_rms_warn_ratio:.2f}."
        )
    if vgs_excess > 0.0:
        notes.append(
            f"Gate drive {spec.assumptions.vdrive_v:.3g} V exceeds Vgs_max {mos.v_gs_max_v:.3g} V."
        )
    if overdrive_deficit > 0.0:
        notes.append(
            f"Gate drive {spec.assumptions.vdrive_v:.3g} V is below Rds_on test Vgs "
            f"{mos.r_ds_on_vgs_v:.3g} V."
        )
    if mos.estimated_fields:
        notes.append(
            f"Provenance ({mos.data_origin}): estimated fields = {', '.join(mos.estimated_fields)}."
        )

    return {
        "mos": mos,
        "v_ds_util": v_ds_util,
        "i_d_rms_util": i_d_rms_util,
        "v_gs_util": v_gs_util,
        "loss_proxy_nom_w": loss_proxy_nom_w,
        "hard_violation": hard_violation,
        "overdrive_deficit": overdrive_deficit,
        "warn_violation": vds_warn_excess + id_warn_excess,
        "meets_all": meets_all,
        "notes": notes,
    }


def _select_mosfet_for_role(
    spec: BuckDesignSpec,
    catalog: ComponentCatalog,
    role: MosfetRole,
    v_ds_with_ringing_v: float,
    i_rms_worst_a: float,
    i_rms_worst_vin_v: float,
    i_rms_nom_a: float,
    override_part_id: str | None,
) -> MosfetRoleSelection:
    if override_part_id is not None:
        mos = catalog.get_mosfet(override_part_id)
        chosen = _evaluate_mosfet_candidate(
            spec, role, mos, v_ds_with_ringing_v, i_rms_worst_a, i_rms_nom_a
        )
        source: SelectionSource = "override"
        notes = [
            f"Selected {role} via explicit override part_id={mos.part_id!r}.",
            *chosen["notes"],
        ]
    else:
        if not catalog.mosfets:
            raise ValueError("ComponentCatalog contains no MOSFETs")
        evaluations = [
            _evaluate_mosfet_candidate(
                spec, role, mos, v_ds_with_ringing_v, i_rms_worst_a, i_rms_nom_a
            )
            for mos in catalog.mosfets
        ]
        passing = [ev for ev in evaluations if ev["meets_all"]]
        if passing:
            chosen = min(
                passing,
                key=lambda ev: (
                    0 if ev["warn_violation"] == 0.0 else 1,
                    ev["loss_proxy_nom_w"],
                    ev["mos"].r_ds_on_ohm,
                    ev["mos"].q_g_c,
                    ev["mos"].part_id,
                ),
            )
            source = "catalog_auto"
            notes = [
                (
                    f"Auto-selected {role} MOSFET {chosen['mos'].part_id} "
                    f"({chosen['mos'].v_ds_max_v:.3g} V, "
                    f"{chosen['mos'].r_ds_on_ohm * 1e3:.1f} mOhm, "
                    f"Qg={chosen['mos'].q_g_c * 1e9:.1f} nC) minimizing nominal loss proxy "
                    f"({chosen['loss_proxy_nom_w']:.3f} W)."
                ),
                *chosen["notes"],
            ]
        else:
            chosen = min(
                evaluations,
                key=lambda ev: (
                    ev["hard_violation"],
                    ev["overdrive_deficit"],
                    ev["loss_proxy_nom_w"],
                    ev["mos"].part_id,
                ),
            )
            source = "catalog_fallback"
            notes = [
                (
                    f"Fallback {role} MOSFET {chosen['mos'].part_id}: no catalog MOSFET met all "
                    "voltage/current/gate constraints; picked minimum-violation candidate."
                ),
                *chosen["notes"],
            ]

    return MosfetRoleSelection(
        role=role,
        selected=chosen["mos"],
        selection_source=source,
        meets_all_constraints=chosen["meets_all"],
        selection_notes=notes,
        i_rms_worst_a=float(i_rms_worst_a),
        i_rms_worst_vin_v=float(i_rms_worst_vin_v),
        v_ds_utilization_ratio=chosen["v_ds_util"],
        i_d_rms_utilization_ratio=chosen["i_d_rms_util"],
        v_gs_utilization_ratio=chosen["v_gs_util"],
        loss_proxy_nom_w=chosen["loss_proxy_nom_w"],
    )


def size_mosfets(
    spec: BuckDesignSpec,
    inductor_result: InductorSizingResult,
    catalog: ComponentCatalog,
    override: ComponentSelectionOverride | None = None,
) -> MosfetSizingResult:
    """Compute high-side and low-side MOSFET stresses across Vin points and select from catalog."""
    op_summary = inductor_result.operating_summary
    v_ds_ideal_max_v = float(spec.vin_max_v)
    v_ds_with_ringing_v = float(spec.vin_max_v * spec.assumptions.sw_ringing_factor)

    per_point: list[MosfetPointStress] = []
    for pt in op_summary.points:
        il_rms_sq = pt.il_rms_a**2
        per_point.append(
            MosfetPointStress(
                vin_v=pt.vin_v,
                duty_loss=pt.duty_loss,
                i_hs_rms_a=float(math.sqrt(pt.duty_loss * il_rms_sq)),
                i_ls_rms_a=float(math.sqrt((1.0 - pt.duty_loss) * il_rms_sq)),
                i_d_peak_nom_l_a=pt.il_peak_a,
            )
        )

    worst_hs = max(per_point, key=lambda item: item.i_hs_rms_a)
    worst_ls = max(per_point, key=lambda item: item.i_ls_rms_a)
    nom_stress = per_point[op_summary.nominal_point_index]

    hs_override = override.mosfet_hs_part_id if override is not None else None
    ls_override = override.mosfet_ls_part_id if override is not None else None

    high_side = _select_mosfet_for_role(
        spec=spec,
        catalog=catalog,
        role="high_side",
        v_ds_with_ringing_v=v_ds_with_ringing_v,
        i_rms_worst_a=worst_hs.i_hs_rms_a,
        i_rms_worst_vin_v=worst_hs.vin_v,
        i_rms_nom_a=nom_stress.i_hs_rms_a,
        override_part_id=hs_override,
    )
    low_side = _select_mosfet_for_role(
        spec=spec,
        catalog=catalog,
        role="low_side",
        v_ds_with_ringing_v=v_ds_with_ringing_v,
        i_rms_worst_a=worst_ls.i_ls_rms_a,
        i_rms_worst_vin_v=worst_ls.vin_v,
        i_rms_nom_a=nom_stress.i_ls_rms_a,
        override_part_id=ls_override,
    )

    return MosfetSizingResult(
        v_ds_ideal_max_v=v_ds_ideal_max_v,
        v_ds_with_ringing_v=v_ds_with_ringing_v,
        i_hs_rms_worst_a=worst_hs.i_hs_rms_a,
        i_hs_rms_worst_vin_v=worst_hs.vin_v,
        i_ls_rms_worst_a=worst_ls.i_ls_rms_a,
        i_ls_rms_worst_vin_v=worst_ls.vin_v,
        i_d_peak_worst_nom_l_a=inductor_result.il_peak_worst_nom_l_a,
        i_d_peak_worst_a=inductor_result.il_peak_worst_tol_a,
        per_point_stresses=per_point,
        high_side=high_side,
        low_side=low_side,
    )
