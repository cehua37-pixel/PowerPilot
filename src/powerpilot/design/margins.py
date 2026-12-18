"""Tiered component derating, ripple, efficiency, mode, and provenance margin audit."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from powerpilot.design.losses import LossAnalysisResult
from powerpilot.design.schema import BuckDesignSpec
from powerpilot.design.sizing import (
    InductorSizingResult,
    InputCapSizingResult,
    MosfetRoleSelection,
    MosfetSizingResult,
    OutputCapSizingResult,
)

Severity = Literal["PASS", "WARN", "FAIL"]
AuditCategory = Literal[
    "inductor",
    "output_capacitor",
    "input_capacitor",
    "mosfet",
    "efficiency",
    "conduction_mode",
    "provenance",
]

_TOL = 1e-12
_EFFICIENCY_WARN_BUFFER = 0.02
_VGS_WARN_RATIO = 0.85


class MarginCheck(BaseModel):
    """Single structured design margin or derating check result."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    check_id: str
    category: AuditCategory
    severity: Severity
    actual_value: float
    limit_value: float
    unit: str
    margin_ratio: float | None = None
    worst_vin_v: float | None = None
    message: str
    recommendation: str | None = None


class MarginAuditResult(BaseModel):
    """Aggregated tiered audit across all electrical, thermal, mode, and provenance checks."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    checks: list[MarginCheck]
    overall_status: Severity
    overall_electrical_status: Severity
    pass_count: int
    warn_count: int
    fail_count: int
    failed_check_ids: list[str]
    warned_check_ids: list[str]
    status_aggregation_rule: str

    def get_check(self, check_id: str) -> MarginCheck:
        for chk in self.checks:
            if chk.check_id == check_id:
                return chk
        raise KeyError(f"MarginCheck not found: {check_id!r}")


def _aggregate_status(severities: list[Severity]) -> Severity:
    if any(sev == "FAIL" for sev in severities):
        return "FAIL"
    if any(sev == "WARN" for sev in severities):
        return "WARN"
    return "PASS"


def _upper_ratio_severity(actual: float, warn_limit: float, fail_limit: float) -> Severity:
    if actual > fail_limit + _TOL:
        return "FAIL"
    if actual > warn_limit + _TOL:
        return "WARN"
    return "PASS"


def _headroom_ratio_upper(actual: float, limit: float) -> float:
    return float((limit - actual) / limit)


def _headroom_ratio_lower(actual: float, limit: float) -> float:
    return float((actual - limit) / limit)


def _audit_mosfet_vds(
    check_id: str,
    role_label: str,
    role_sel: MosfetRoleSelection,
    spec: BuckDesignSpec,
    v_ds_with_ringing_v: float,
) -> MarginCheck:
    mos = role_sel.selected
    ideal_ratio = float(spec.vin_max_v / mos.v_ds_max_v)
    ring_ratio = role_sel.v_ds_utilization_ratio
    warn_lim = spec.derating.mosfet_vds_warn_ratio
    fail_lim = spec.derating.mosfet_vds_fail_ratio
    sev = _upper_ratio_severity(ring_ratio, warn_lim, fail_lim)
    msg = (
        f"{role_label} MOSFET {mos.part_id} Vds stress: ideal {spec.vin_max_v:.3g} V / "
        f"{mos.v_ds_max_v:.3g} V = {ideal_ratio:.3f}, with ringing factor "
        f"{spec.assumptions.sw_ringing_factor:.2f}x -> {v_ds_with_ringing_v:.2f} V / "
        f"{mos.v_ds_max_v:.3g} V = {ring_ratio:.3f} (warn {warn_lim:.2f}, fail {fail_lim:.2f})."
    )
    rec = (
        f"Select a higher-Vds {role_label.lower()} MOSFET (e.g. >= "
        f"{v_ds_with_ringing_v / warn_lim:.0f} V rating) or damp switch-node ringing."
        if sev != "PASS"
        else None
    )
    return MarginCheck(
        check_id=check_id,
        category="mosfet",
        severity=sev,
        actual_value=ring_ratio,
        limit_value=fail_lim,
        unit="ratio",
        margin_ratio=_headroom_ratio_upper(ring_ratio, fail_lim),
        worst_vin_v=spec.vin_max_v,
        message=msg,
        recommendation=rec,
    )


def _audit_mosfet_id(
    check_id: str,
    role_label: str,
    role_sel: MosfetRoleSelection,
    spec: BuckDesignSpec,
) -> MarginCheck:
    mos = role_sel.selected
    util = role_sel.i_d_rms_utilization_ratio
    warn_lim = spec.derating.mosfet_id_rms_warn_ratio
    fail_lim = spec.derating.mosfet_id_rms_fail_ratio
    sev = _upper_ratio_severity(util, warn_lim, fail_lim)
    msg = (
        f"{role_label} MOSFET {mos.part_id} worst RMS current {role_sel.i_rms_worst_a:.3f} A "
        f"(at Vin={role_sel.i_rms_worst_vin_v:.3g} V) / Id_cont {mos.i_d_cont_a:.3g} A = "
        f"{util:.3f} (warn {warn_lim:.2f}, fail {fail_lim:.2f})."
    )
    rec = (
        f"Select a higher-Id / lower-Rds(on) {role_label.lower()} MOSFET with larger thermal pad."
        if sev != "PASS"
        else None
    )
    return MarginCheck(
        check_id=check_id,
        category="mosfet",
        severity=sev,
        actual_value=util,
        limit_value=fail_lim,
        unit="ratio",
        margin_ratio=_headroom_ratio_upper(util, fail_lim),
        worst_vin_v=role_sel.i_rms_worst_vin_v,
        message=msg,
        recommendation=rec,
    )


def audit_design_margins(
    spec: BuckDesignSpec,
    inductor_result: InductorSizingResult,
    cout_result: OutputCapSizingResult,
    cin_result: InputCapSizingResult,
    mosfet_result: MosfetSizingResult,
    loss_result: LossAnalysisResult,
) -> MarginAuditResult:
    """Run all tiered derating, ripple, efficiency, conduction-mode, and provenance checks."""
    checks: list[MarginCheck] = []
    der = spec.derating

    # 1. Inductor saturation current derating (worst-case negative inductance tolerance peak)
    ind = inductor_result.selected
    isat_util = inductor_result.i_sat_utilization_ratio
    isat_sev = _upper_ratio_severity(
        isat_util, der.inductor_isat_warn_ratio, der.inductor_isat_fail_ratio
    )
    sat_flag = " [CORE SATURATION EXCEEDED >= 100%!]" if isat_util >= 1.0 - _TOL else ""
    checks.append(
        MarginCheck(
            check_id="inductor_isat_derating",
            category="inductor",
            severity=isat_sev,
            actual_value=isat_util,
            limit_value=der.inductor_isat_fail_ratio,
            unit="ratio",
            margin_ratio=_headroom_ratio_upper(isat_util, der.inductor_isat_fail_ratio),
            worst_vin_v=inductor_result.il_ripple_worst_vin_v,
            message=(
                f"Inductor {ind.part_id} tolerance-worst peak current "
                f"{inductor_result.il_peak_worst_tol_a:.3f} A (nom-L peak "
                f"{inductor_result.il_peak_worst_nom_l_a:.3f} A) / Isat {ind.i_sat_a:.3g} A = "
                f"{isat_util:.3f} (warn {der.inductor_isat_warn_ratio:.2f}, "
                f"fail {der.inductor_isat_fail_ratio:.2f}).{sat_flag}"
            ),
            recommendation=(
                f"Upgrade inductor to Isat >= "
                f"{inductor_result.il_peak_worst_tol_a / der.inductor_isat_warn_ratio:.2f} A "
                "or increase inductance to reduce peak ripple current."
                if isat_sev != "PASS"
                else None
            ),
        )
    )

    # 2. Inductor RMS thermal current derating
    irms_util = inductor_result.i_rms_utilization_ratio
    irms_sev = _upper_ratio_severity(
        irms_util, der.inductor_irms_warn_ratio, der.inductor_irms_fail_ratio
    )
    checks.append(
        MarginCheck(
            check_id="inductor_irms_derating",
            category="inductor",
            severity=irms_sev,
            actual_value=irms_util,
            limit_value=der.inductor_irms_fail_ratio,
            unit="ratio",
            margin_ratio=_headroom_ratio_upper(irms_util, der.inductor_irms_fail_ratio),
            worst_vin_v=inductor_result.il_ripple_worst_vin_v,
            message=(
                f"Inductor {ind.part_id} worst RMS current {inductor_result.il_rms_worst_a:.3f} A "
                f"/ Irms {ind.i_rms_a:.3g} A = {irms_util:.3f} "
                f"(warn {der.inductor_irms_warn_ratio:.2f}, fail {der.inductor_irms_fail_ratio:.2f})."
            ),
            recommendation=(
                f"Upgrade inductor thermal rating to Irms >= "
                f"{inductor_result.il_rms_worst_a / der.inductor_irms_warn_ratio:.2f} A "
                "with lower DCR."
                if irms_sev != "PASS"
                else None
            ),
        )
    )

    # 3. Nominal inductor current ripple ratio band check
    r_nom = inductor_result.il_ripple_nom_ratio
    r_min = spec.inductor_ripple_ratio_min
    r_max = spec.inductor_ripple_ratio_max
    if r_min - _TOL <= r_nom <= r_max + _TOL:
        r_sev: Severity = "PASS"
        r_limit = r_max if r_nom >= spec.inductor_ripple_ratio_target else r_min
        r_rec = None
    elif (0.8 * r_min - _TOL <= r_nom < r_min) or (r_max < r_nom <= 1.2 * r_max + _TOL):
        r_sev = "WARN"
        r_limit = r_min if r_nom < r_min else r_max
        r_rec = (
            f"Adjust inductance closer to L_target={inductor_result.l_target_nom_h * 1e6:.2f} uH "
            f"(E24 nearest {inductor_result.e24_nearest_h * 1e6:.2g} uH) to stay inside "
            f"[{r_min:.0%}, {r_max:.0%}]."
        )
    else:
        r_sev = "FAIL"
        r_limit = r_min if r_nom < r_min else r_max
        r_rec = (
            f"Replace inductor {ind.part_id} ({ind.inductance_h * 1e6:.3g} uH) with a value in "
            f"[{inductor_result.l_min_for_ripple_max_h * 1e6:.2f}, "
            f"{inductor_result.l_max_for_ripple_min_h * 1e6:.2f}] uH."
        )
    r_margin = float(min(r_nom - r_min, r_max - r_nom) / spec.inductor_ripple_ratio_target)
    checks.append(
        MarginCheck(
            check_id="inductor_ripple_ratio_nom",
            category="inductor",
            severity=r_sev,
            actual_value=r_nom,
            limit_value=r_limit,
            unit="ratio",
            margin_ratio=r_margin,
            worst_vin_v=spec.vin_nom_v,
            message=(
                f"Nominal inductor ripple ratio at Vin_nom={spec.vin_nom_v:.3g} V is "
                f"{r_nom * 100.0:.2f}% ({inductor_result.il_ripple_nom_a:.4f} A pp); "
                f"target band [{r_min * 100.0:.1f}%, {r_max * 100.0:.1f}%]."
            ),
            recommendation=r_rec,
        )
    )

    # 4. Output voltage ripple budget (reports both conservative upper bound and exact RC ripple)
    v_sum = cout_result.v_ripple_sum_upper_v
    v_exact = cout_result.v_ripple_exact_rc_v
    v_lim = spec.vout_ripple_max_v
    if v_exact > v_lim + _TOL:
        vrip_sev: Severity = "FAIL"
        vrip_rec: str | None = (
            "Increase Cout parallel count/effective capacitance or lower ESR to bring both exact "
            "and conservative Vout ripple below target."
        )
    elif v_sum > v_lim + _TOL:
        vrip_sev = "WARN"
        vrip_rec = (
            "Exact piecewise RC ripple meets target, but conservative linear sum exceeds limit; "
            "add Cout margin or verify in transient SPICE simulation."
        )
    else:
        vrip_sev = "PASS"
        vrip_rec = None
    checks.append(
        MarginCheck(
            check_id="vout_ripple_budget",
            category="output_capacitor",
            severity=vrip_sev,
            actual_value=v_sum,
            limit_value=v_lim,
            unit="V",
            margin_ratio=_headroom_ratio_upper(v_sum, v_lim),
            worst_vin_v=cout_result.v_ripple_exact_rc_vin_v,
            message=(
                f"Worst-case Vout ripple: conservative linear upper bound {v_sum * 1e3:.2f} mV pp "
                f"(cap {cout_result.v_ripple_cap_actual_v * 1e3:.2f} mV + ESR "
                f"{cout_result.v_ripple_esr_actual_v * 1e3:.2f} mV), exact piecewise RC "
                f"{v_exact * 1e3:.2f} mV pp vs limit {v_lim * 1e3:.2f} mV pp."
            ),
            recommendation=vrip_rec,
        )
    )

    # 5. Output capacitor voltage derating
    cout_v_util = cout_result.voltage_utilization_ratio
    cout_v_sev = _upper_ratio_severity(
        cout_v_util, der.cap_voltage_warn_ratio, der.cap_voltage_fail_ratio
    )
    checks.append(
        MarginCheck(
            check_id="cout_voltage_derating",
            category="output_capacitor",
            severity=cout_v_sev,
            actual_value=cout_v_util,
            limit_value=der.cap_voltage_fail_ratio,
            unit="ratio",
            margin_ratio=_headroom_ratio_upper(cout_v_util, der.cap_voltage_fail_ratio),
            worst_vin_v=None,
            message=(
                f"Cout {cout_result.selected.part_id} voltage stress: Vout {spec.vout_v:.3g} V / "
                f"Vrated {cout_result.selected.voltage_rated_v:.3g} V = {cout_v_util:.3f} "
                f"(warn {der.cap_voltage_warn_ratio:.2f}, fail {der.cap_voltage_fail_ratio:.2f})."
            ),
            recommendation=(
                f"Select Cout rated >= {spec.vout_v / der.cap_voltage_warn_ratio:.1f} V."
                if cout_v_sev != "PASS"
                else None
            ),
        )
    )

    # 6. Output capacitor RMS ripple current derating
    cout_i_util = cout_result.ripple_current_utilization_ratio
    cout_i_sev = _upper_ratio_severity(
        cout_i_util, der.cap_ripple_warn_ratio, der.cap_ripple_fail_ratio
    )
    checks.append(
        MarginCheck(
            check_id="cout_ripple_current_derating",
            category="output_capacitor",
            severity=cout_i_sev,
            actual_value=cout_i_util,
            limit_value=der.cap_ripple_fail_ratio,
            unit="ratio",
            margin_ratio=_headroom_ratio_upper(cout_i_util, der.cap_ripple_fail_ratio),
            worst_vin_v=inductor_result.il_ripple_worst_vin_v,
            message=(
                f"Cout {cout_result.n_parallel}x {cout_result.selected.part_id} RMS current "
                f"{cout_result.i_cout_rms_worst_a:.3f} A / rated total "
                f"{cout_result.i_rms_rated_total_a:.3f} A = {cout_i_util:.3f} "
                f"(warn {der.cap_ripple_warn_ratio:.2f}, fail {der.cap_ripple_fail_ratio:.2f})."
            ),
            recommendation=(
                "Increase Cout parallel count or use higher ripple-current-rated capacitors."
                if cout_i_sev != "PASS"
                else None
            ),
        )
    )

    # 7. Input capacitor voltage derating (at Vin_max)
    cin_v_util = cin_result.voltage_utilization_ratio
    cin_v_sev = _upper_ratio_severity(
        cin_v_util, der.cap_voltage_warn_ratio, der.cap_voltage_fail_ratio
    )
    checks.append(
        MarginCheck(
            check_id="cin_voltage_derating",
            category="input_capacitor",
            severity=cin_v_sev,
            actual_value=cin_v_util,
            limit_value=der.cap_voltage_fail_ratio,
            unit="ratio",
            margin_ratio=_headroom_ratio_upper(cin_v_util, der.cap_voltage_fail_ratio),
            worst_vin_v=spec.vin_max_v,
            message=(
                f"Cin {cin_result.selected.part_id} voltage stress at Vin_max={spec.vin_max_v:.3g} V: "
                f"{spec.vin_max_v:.3g} V / Vrated {cin_result.selected.voltage_rated_v:.3g} V = "
                f"{cin_v_util:.3f} (warn {der.cap_voltage_warn_ratio:.2f}, "
                f"fail {der.cap_voltage_fail_ratio:.2f})."
            ),
            recommendation=(
                f"Upgrade Cin voltage rating to >= {spec.vin_max_v / der.cap_voltage_warn_ratio:.0f} V."
                if cin_v_sev != "PASS"
                else None
            ),
        )
    )

    # 8. Input capacitor RMS ripple current derating (includes wide-Vin D=0.5 worst point)
    cin_i_util = cin_result.ripple_current_utilization_ratio
    cin_i_sev = _upper_ratio_severity(
        cin_i_util, der.cap_ripple_warn_ratio, der.cap_ripple_fail_ratio
    )
    d05_tag = " (including D=0.5 worst point)" if cin_result.worst_case_includes_d05 else ""
    checks.append(
        MarginCheck(
            check_id="cin_ripple_current_derating",
            category="input_capacitor",
            severity=cin_i_sev,
            actual_value=cin_i_util,
            limit_value=der.cap_ripple_fail_ratio,
            unit="ratio",
            margin_ratio=_headroom_ratio_upper(cin_i_util, der.cap_ripple_fail_ratio),
            worst_vin_v=cin_result.i_cin_rms_worst_vin_v,
            message=(
                f"Cin {cin_result.n_parallel}x {cin_result.selected.part_id} worst RMS current "
                f"{cin_result.i_cin_rms_worst_a:.3f} A at Vin={cin_result.i_cin_rms_worst_vin_v:.2f} V"
                f"{d05_tag} / rated total {cin_result.i_rms_rated_total_a:.3f} A = {cin_i_util:.3f} "
                f"(warn {der.cap_ripple_warn_ratio:.2f}, fail {der.cap_ripple_fail_ratio:.2f})."
            ),
            recommendation=(
                "Add parallel Cin MLCC/polymer capacitors to raise total RMS ripple current rating."
                if cin_i_sev != "PASS"
                else None
            ),
        )
    )

    # 9-12. High-side and low-side MOSFET Vds and Id RMS derating
    checks.append(
        _audit_mosfet_vds(
            "mosfet_hs_vds_derating",
            "High-side",
            mosfet_result.high_side,
            spec,
            mosfet_result.v_ds_with_ringing_v,
        )
    )
    checks.append(
        _audit_mosfet_vds(
            "mosfet_ls_vds_derating",
            "Low-side",
            mosfet_result.low_side,
            spec,
            mosfet_result.v_ds_with_ringing_v,
        )
    )
    checks.append(
        _audit_mosfet_id("mosfet_hs_id_derating", "High-side", mosfet_result.high_side, spec)
    )
    checks.append(
        _audit_mosfet_id("mosfet_ls_id_derating", "Low-side", mosfet_result.low_side, spec)
    )

    # 13. MOSFET Vgs limit and overdrive sanity
    hs_mos = mosfet_result.high_side.selected
    ls_mos = mosfet_result.low_side.selected
    vgs_max_min = min(hs_mos.v_gs_max_v, ls_mos.v_gs_max_v)
    rds_vgs_req = max(hs_mos.r_ds_on_vgs_v, ls_mos.r_ds_on_vgs_v)
    vdrive = spec.assumptions.vdrive_v
    if vdrive > vgs_max_min + _TOL:
        vgs_sev: Severity = "FAIL"
        vgs_rec: str | None = (
            f"Reduce vdrive_v below {vgs_max_min:.3g} V or select MOSFETs with higher Vgs_max."
        )
    elif vdrive > _VGS_WARN_RATIO * vgs_max_min + _TOL or vdrive < rds_vgs_req - _TOL:
        vgs_sev = "WARN"
        vgs_rec = (
            f"Verify gate-drive margin: ensure r_ds_on_vgs ({rds_vgs_req:.3g} V) <= vdrive_v "
            f"({vdrive:.3g} V) <= {_VGS_WARN_RATIO * vgs_max_min:.2f} V."
        )
    else:
        vgs_sev = "PASS"
        vgs_rec = None
    checks.append(
        MarginCheck(
            check_id="mosfet_vgs_limit",
            category="mosfet",
            severity=vgs_sev,
            actual_value=vdrive,
            limit_value=vgs_max_min,
            unit="V",
            margin_ratio=_headroom_ratio_upper(vdrive, vgs_max_min),
            worst_vin_v=None,
            message=(
                f"Gate drive Vdrive={vdrive:.3g} V vs min(Vgs_max)={vgs_max_min:.3g} V "
                f"(HS {hs_mos.v_gs_max_v:.3g} V, LS {ls_mos.v_gs_max_v:.3g} V) and "
                f"max(Rds_on test Vgs)={rds_vgs_req:.3g} V."
            ),
            recommendation=vgs_rec,
        )
    )

    # 14. Modeled efficiency target check
    worst_eff = loss_result.worst_efficiency_modeled
    eff_target = spec.target_efficiency_min
    if worst_eff < eff_target - _TOL:
        eff_sev: Severity = "FAIL"
        eff_msg = (
            f"Worst-case modeled power-stage efficiency {worst_eff * 100.0:.2f}% "
            f"(at Vin={loss_result.worst_efficiency_vin_v:.3g} V) is below target "
            f"{eff_target * 100.0:.1f}% even before unmodeled drive/PCB losses."
        )
        eff_rec: str | None = (
            "Reduce MOSFET Rds(on)/switching times, lower inductor DCR, or optimize dead time."
        )
    elif worst_eff < eff_target + _EFFICIENCY_WARN_BUFFER - _TOL:
        eff_sev = "WARN"
        eff_msg = (
            f"Worst-case modeled efficiency {worst_eff * 100.0:.2f}% "
            f"(at Vin={loss_result.worst_efficiency_vin_v:.3g} V) meets target "
            f"{eff_target * 100.0:.1f}%, but margin is < 2.0% before gate drive "
            f"({loss_result.p_gate_drive_ref_w * 1e3:.1f} mW ref), IC Iq, and PCB parasitics; "
            "hardware efficiency margin is tight."
        )
        eff_rec = "Budget unmodeled gate-drive, IC quiescent, and PCB losses carefully."
    else:
        eff_sev = "PASS"
        eff_msg = (
            f"Worst-case modeled power-stage efficiency {worst_eff * 100.0:.2f}% "
            f"(at Vin={loss_result.worst_efficiency_vin_v:.3g} V, nominal "
            f"{loss_result.nominal_efficiency_modeled * 100.0:.2f}%) exceeds target "
            f"{eff_target * 100.0:.1f}% with >= 2.0% modeled headroom "
            f"(gate drive ref {loss_result.p_gate_drive_ref_w * 1e3:.1f} mW excluded)."
        )
        eff_rec = None
    checks.append(
        MarginCheck(
            check_id="efficiency_target",
            category="efficiency",
            severity=eff_sev,
            actual_value=worst_eff,
            limit_value=eff_target,
            unit="ratio",
            margin_ratio=_headroom_ratio_lower(worst_eff, eff_target),
            worst_vin_v=loss_result.worst_efficiency_vin_v,
            message=eff_msg,
            recommendation=eff_rec,
        )
    )

    # 15. Full-load CCM across all discrete Vin points
    op_points = loss_result.operating_summary.points
    min_valley_pt = min(op_points, key=lambda pt: pt.il_valley_a)
    non_ccm_full = [pt for pt in op_points if pt.full_load_mode != "CCM"]
    if non_ccm_full:
        ccm_sev: Severity = "FAIL"
        vins_str = ", ".join(f"{pt.vin_v:.3g} V ({pt.full_load_mode})" for pt in non_ccm_full)
        ccm_msg = (
            f"Full-load CCM violated at {vins_str}; minimum valley current is "
            f"{min_valley_pt.il_valley_a:.4f} A."
        )
        ccm_rec: str | None = "Increase inductance L to maintain full-load CCM across Vin range."
    else:
        ccm_sev = "PASS"
        ccm_msg = (
            f"Full-load operation remains strictly CCM across all {len(op_points)} Vin points "
            f"(minimum valley current {min_valley_pt.il_valley_a:.4f} A at "
            f"Vin={min_valley_pt.vin_v:.3g} V)."
        )
        ccm_rec = None
    checks.append(
        MarginCheck(
            check_id="full_load_ccm",
            category="conduction_mode",
            severity=ccm_sev,
            actual_value=min_valley_pt.il_valley_a,
            limit_value=0.0,
            unit="A",
            margin_ratio=None,
            worst_vin_v=min_valley_pt.vin_v,
            message=ccm_msg,
            recommendation=ccm_rec,
        )
    )

    # 16. Light-load conduction mode check (informational WARN when below I_crit)
    max_icrit_pt = max(op_points, key=lambda pt: pt.i_crit_ccm_a)
    non_ccm_light = [pt for pt in op_points if pt.min_load_mode != "CCM"]
    if non_ccm_light:
        ll_sev: Severity = "WARN"
        vins_str = ", ".join(f"{pt.vin_v:.3g} V" for pt in non_ccm_light)
        if spec.assumptions.synchronous_forced_pwm:
            ll_msg = (
                f"At light load iout_min={spec.iout_min_a:.3g} A, inductor current crosses zero "
                f"(I_crit_max={max_icrit_pt.i_crit_ccm_a:.3f} A at Vin={max_icrit_pt.vin_v:.3g} V; "
                f"points: {vins_str}); under synchronous forced PWM (FCCM) reverse inductor "
                "current circulates and reduces light-load efficiency."
            )
            ll_rec: str | None = (
                "Acceptable for fixed-frequency FCCM; enable diode emulation (DCM/PFM) or raise "
                "inductance if high light-load efficiency is required."
            )
        else:
            ll_msg = (
                f"At light load iout_min={spec.iout_min_a:.3g} A, converter enters DCM "
                f"(I_crit_max={max_icrit_pt.i_crit_ccm_a:.3f} A at Vin={max_icrit_pt.vin_v:.3g} V; "
                f"points: {vins_str}); loop dynamics and duty ratio shift below CCM model."
            )
            ll_rec = "Account for DCM plant gain shift during compensator verification."
    else:
        ll_sev = "PASS"
        ll_msg = (
            f"Light-load operation at iout_min={spec.iout_min_a:.3g} A remains CCM across all "
            f"Vin points (I_crit_max={max_icrit_pt.i_crit_ccm_a:.3f} A)."
        )
        ll_rec = None
    checks.append(
        MarginCheck(
            check_id="light_load_mode",
            category="conduction_mode",
            severity=ll_sev,
            actual_value=spec.iout_min_a,
            limit_value=max_icrit_pt.i_crit_ccm_a,
            unit="A",
            margin_ratio=None,
            worst_vin_v=max_icrit_pt.vin_v,
            message=ll_msg,
            recommendation=ll_rec,
        )
    )

    # 17. Catalog provenance / estimated-field notice
    selected_roles = (
        ("inductor", inductor_result.selected),
        ("cout", cout_result.selected),
        ("cin", cin_result.selected),
        ("mosfet_hs", mosfet_result.high_side.selected),
        ("mosfet_ls", mosfet_result.low_side.selected),
    )
    flagged_roles = [
        f"{role}:{part.part_id}({part.data_origin}, est={len(part.estimated_fields)})"
        for role, part in selected_roles
        if part.data_origin == "template_estimate" or len(part.estimated_fields) > 0
    ]
    if flagged_roles:
        prov_sev: Severity = "WARN"
        prov_msg = (
            f"{len(flagged_roles)}/5 selected component role(s) rely on template_estimate or "
            f"estimated_fields: {'; '.join(flagged_roles)}."
        )
        prov_rec: str | None = (
            "Replace template or partially estimated entries with locally verified datasheet "
            "parameters via load_catalog_from_json() before BOM freeze or PCB release."
        )
    else:
        prov_sev = "PASS"
        prov_msg = (
            "All 5 selected component roles come from verified sources with zero estimated fields."
        )
        prov_rec = None
    checks.append(
        MarginCheck(
            check_id="catalog_provenance_notice",
            category="provenance",
            severity=prov_sev,
            actual_value=float(len(flagged_roles)),
            limit_value=0.0,
            unit="count",
            margin_ratio=None,
            worst_vin_v=None,
            message=prov_msg,
            recommendation=prov_rec,
        )
    )

    overall_status = _aggregate_status([chk.severity for chk in checks])
    overall_electrical_status = _aggregate_status(
        [chk.severity for chk in checks if chk.category != "provenance"]
    )
    pass_count = sum(1 for chk in checks if chk.severity == "PASS")
    warn_count = sum(1 for chk in checks if chk.severity == "WARN")
    fail_count = sum(1 for chk in checks if chk.severity == "FAIL")
    failed_ids = [chk.check_id for chk in checks if chk.severity == "FAIL"]
    warned_ids = [chk.check_id for chk in checks if chk.severity == "WARN"]

    return MarginAuditResult(
        checks=checks,
        overall_status=overall_status,
        overall_electrical_status=overall_electrical_status,
        pass_count=pass_count,
        warn_count=warn_count,
        fail_count=fail_count,
        failed_check_ids=failed_ids,
        warned_check_ids=warned_ids,
        status_aggregation_rule=(
            "Any FAIL -> FAIL; zero FAIL and at least one WARN -> WARN; all PASS -> PASS. "
            "overall_electrical_status excludes catalog_provenance_notice."
        ),
    )
