"""Multi-Vin power-stage loss breakdown and modeled efficiency estimation for synchronous Buck."""

from __future__ import annotations

import math

from pydantic import BaseModel, ConfigDict

from powerpilot.design.operating_point import (
    MultiPointOperatingSummary,
    ParasiticDrops,
    solve_operating_points,
)
from powerpilot.design.schema import BuckDesignSpec
from powerpilot.design.sizing import (
    InductorSizingResult,
    InputCapSizingResult,
    MosfetSizingResult,
    OutputCapSizingResult,
)


class PointLossBreakdown(BaseModel):
    """Per-Vin-point full-load loss breakdown and modeled power-stage efficiency upper bound."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    vin_v: float
    is_nominal: bool
    duty_loss: float
    il_ripple_a: float
    il_peak_a: float
    il_valley_a: float
    il_rms_a: float
    i_hs_rms_a: float
    i_ls_rms_a: float
    i_cout_rms_a: float
    i_cin_rms_a: float

    # Modeled power-stage loss components (included in p_loss_modeled_total_w)
    p_mosfet_hs_cond_w: float
    p_mosfet_ls_cond_w: float
    p_mosfet_hs_sw_w: float
    p_mosfet_ls_sw_w: float
    p_dead_time_ls_w: float
    p_inductor_copper_w: float
    p_inductor_core_approx_w: float
    p_cout_esr_w: float
    p_cin_esr_w: float

    # Totals and modeled upper-bound efficiency
    p_out_w: float
    p_loss_modeled_total_w: float
    p_in_modeled_w: float
    efficiency_modeled: float

    # Separate reference loss (explicitly excluded from p_loss_modeled_total_w)
    p_gate_drive_ref_w: float


class LossAnalysisResult(BaseModel):
    """Multi-Vin loss breakdown summary with explicit unmodeled loss boundary disclosure."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    points: list[PointLossBreakdown]
    p_out_w: float
    r_ds_on_hs_hot_ohm: float
    r_ds_on_ls_hot_ohm: float
    p_gate_drive_ref_w: float
    nominal_efficiency_modeled: float
    worst_efficiency_modeled: float
    worst_efficiency_vin_v: float
    nominal_loss_total_w: float
    worst_loss_total_w: float
    worst_loss_vin_v: float
    core_loss_model_note: str
    model_assumptions: list[str]
    unmodeled_loss_boundaries: list[str]
    operating_summary: MultiPointOperatingSummary

    @property
    def nominal_point(self) -> PointLossBreakdown:
        return self.points[self.operating_summary.nominal_point_index]

    @property
    def worst_efficiency_point(self) -> PointLossBreakdown:
        return min(self.points, key=lambda pt: pt.efficiency_modeled)


def analyze_losses(
    spec: BuckDesignSpec,
    inductor_result: InductorSizingResult,
    cout_result: OutputCapSizingResult,
    cin_result: InputCapSizingResult,
    mosfet_result: MosfetSizingResult,
    operating_summary: MultiPointOperatingSummary | None = None,
) -> LossAnalysisResult:
    """Compute per-Vin-point full-load loss breakdown and modeled efficiency upper bound.

    Notes on loss accounting scope (Task 17/18):
    - Modeled losses include HS/LS conduction (hot Rds_on), HS switching overlap, LS dead-time
      body-diode conduction, inductor DC copper loss, approximate inductor core loss, and
      Cout/Cin ESR losses.
    - LS switching overlap loss is set to 0.0 W (near-ZVS via dead-time body-diode freewheeling);
      Qrr and Coss losses are explicitly disclosed in ``unmodeled_loss_boundaries``.
    - Gate drive loss ``p_gate_drive_ref_w`` is reported separately as a reference figure and is
      NOT added into ``p_loss_modeled_total_w`` to keep the modeled power-stage boundary clear.
    """
    ind = inductor_result.selected
    hs_mos = mosfet_result.high_side.selected
    ls_mos = mosfet_result.low_side.selected

    temp_factor = spec.assumptions.rds_on_temp_factor
    r_ds_on_hs_hot_ohm = float(hs_mos.r_ds_on_ohm * temp_factor)
    r_ds_on_ls_hot_ohm = float(ls_mos.r_ds_on_ohm * temp_factor)

    if operating_summary is not None:
        op_summary = operating_summary
    else:
        coupled_parasitics = ParasiticDrops(
            r_dcr_ohm=ind.dcr_ohm,
            r_ds_on_hs_ohm=r_ds_on_hs_hot_ohm,
            r_ds_on_ls_ohm=r_ds_on_ls_hot_ohm,
        )
        op_summary = solve_operating_points(
            spec,
            inductance_h=ind.inductance_h,
            parasitics=coupled_parasitics,
        )

    p_out_w = float(spec.vout_v * spec.iout_max_a)
    p_gate_drive_ref_w = float(
        (hs_mos.q_g_c + ls_mos.q_g_c) * spec.assumptions.vdrive_v * spec.fsw_hz
    )

    nom_op = op_summary.nominal_point
    p_ind_cu_nom_w = float((nom_op.il_rms_a**2) * ind.dcr_ohm)
    delta_il_nom_a = nom_op.il_ripple_a
    core_ratio = spec.assumptions.inductor_core_loss_ratio_of_copper

    t_d_hl_s = spec.assumptions.dead_time_hl_s
    t_d_lh_s = spec.assumptions.dead_time_lh_s
    esr_cout_eff_ohm = cout_result.esr_eff_total_ohm
    esr_cin_eff_ohm = cin_result.esr_eff_total_ohm

    breakdowns: list[PointLossBreakdown] = []
    for pt in op_summary.points:
        il_rms_sq = pt.il_rms_a**2
        i_hs_rms_a = float(math.sqrt(pt.duty_loss * il_rms_sq))
        i_ls_rms_a = float(math.sqrt((1.0 - pt.duty_loss) * il_rms_sq))
        i_cout_rms_a = float(pt.il_ripple_a / math.sqrt(12.0))
        i_cin_rms_a = float(
            math.sqrt(
                pt.duty_loss * (1.0 - pt.duty_loss) * (spec.iout_max_a**2)
                + (pt.duty_loss * (pt.il_ripple_a**2)) / 12.0
            )
        )

        # MOSFET losses
        p_mosfet_hs_cond_w = float((i_hs_rms_a**2) * r_ds_on_hs_hot_ohm)
        p_mosfet_ls_cond_w = float((i_ls_rms_a**2) * r_ds_on_ls_hot_ohm)
        i_valley_pos_a = max(pt.il_valley_a, 0.0)
        p_mosfet_hs_sw_w = float(
            0.5 * pt.vin_v * i_valley_pos_a * hs_mos.t_r_s * spec.fsw_hz
            + 0.5 * pt.vin_v * pt.il_peak_a * hs_mos.t_f_s * spec.fsw_hz
        )
        p_mosfet_ls_sw_w = 0.0
        p_dead_time_ls_w = float(
            ls_mos.v_f_diode_v * (pt.il_peak_a * t_d_hl_s + i_valley_pos_a * t_d_lh_s) * spec.fsw_hz
        )

        # Magnetic and capacitor ESR losses
        p_inductor_copper_w = float(il_rms_sq * ind.dcr_ohm)
        ripple_scale_sq = (pt.il_ripple_a / delta_il_nom_a) ** 2
        p_inductor_core_approx_w = float(core_ratio * p_ind_cu_nom_w * ripple_scale_sq)
        p_cout_esr_w = float((i_cout_rms_a**2) * esr_cout_eff_ohm)
        p_cin_esr_w = float((i_cin_rms_a**2) * esr_cin_eff_ohm)

        p_loss_modeled_total_w = float(
            p_mosfet_hs_cond_w
            + p_mosfet_ls_cond_w
            + p_mosfet_hs_sw_w
            + p_mosfet_ls_sw_w
            + p_dead_time_ls_w
            + p_inductor_copper_w
            + p_inductor_core_approx_w
            + p_cout_esr_w
            + p_cin_esr_w
        )
        p_in_modeled_w = float(p_out_w + p_loss_modeled_total_w)
        efficiency_modeled = float(p_out_w / p_in_modeled_w)

        breakdowns.append(
            PointLossBreakdown(
                vin_v=pt.vin_v,
                is_nominal=pt.is_nominal,
                duty_loss=pt.duty_loss,
                il_ripple_a=pt.il_ripple_a,
                il_peak_a=pt.il_peak_a,
                il_valley_a=pt.il_valley_a,
                il_rms_a=pt.il_rms_a,
                i_hs_rms_a=i_hs_rms_a,
                i_ls_rms_a=i_ls_rms_a,
                i_cout_rms_a=i_cout_rms_a,
                i_cin_rms_a=i_cin_rms_a,
                p_mosfet_hs_cond_w=p_mosfet_hs_cond_w,
                p_mosfet_ls_cond_w=p_mosfet_ls_cond_w,
                p_mosfet_hs_sw_w=p_mosfet_hs_sw_w,
                p_mosfet_ls_sw_w=p_mosfet_ls_sw_w,
                p_dead_time_ls_w=p_dead_time_ls_w,
                p_inductor_copper_w=p_inductor_copper_w,
                p_inductor_core_approx_w=p_inductor_core_approx_w,
                p_cout_esr_w=p_cout_esr_w,
                p_cin_esr_w=p_cin_esr_w,
                p_out_w=p_out_w,
                p_loss_modeled_total_w=p_loss_modeled_total_w,
                p_in_modeled_w=p_in_modeled_w,
                efficiency_modeled=efficiency_modeled,
                p_gate_drive_ref_w=p_gate_drive_ref_w,
            )
        )

    nom_bd = breakdowns[op_summary.nominal_point_index]
    worst_eff_bd = min(breakdowns, key=lambda b: b.efficiency_modeled)
    worst_loss_bd = max(breakdowns, key=lambda b: b.p_loss_modeled_total_w)

    core_loss_model_note = (
        "Engineering approximation ONLY (NOT a vendor Steinmetz curve): "
        f"P_core_approx(Vin) = inductor_core_loss_ratio_of_copper ({core_ratio:.3g}) * "
        f"P_inductor_copper_nom ({p_ind_cu_nom_w:.4f} W) * (dIL(Vin) / dIL_nom)^2, "
        "approximating flux-swing core loss scaling with beta=2 around the nominal operating point."
    )
    model_assumptions = [
        (
            f"Hot MOSFET Rds(on) scaling applied with rds_on_temp_factor={temp_factor:.3g} "
            f"(HS={r_ds_on_hs_hot_ohm * 1e3:.2f} mOhm, LS={r_ds_on_ls_hot_ohm * 1e3:.2f} mOhm)."
        ),
        (
            "Low-side MOSFET switching overlap loss set to 0.0 W assuming near-ZVS turn-on/off "
            "via dead-time body-diode freewheeling in synchronous Buck operation."
        ),
        (
            "High-side switching overlap and low-side dead-time conduction separate peak current "
            "I_L_pk and clamped valley current max(I_L_val, 0) on turn-off/turn-on edges."
        ),
        (
            "efficiency_modeled = P_out / (P_out + P_loss_modeled_total) represents an upper-bound "
            "power-stage efficiency estimate excluding unmodeled drive, IC, and PCB losses."
        ),
    ]
    unmodeled_loss_boundaries = [
        (
            f"Gate drive loss (independent reference p_gate_drive_ref_w = "
            f"{p_gate_drive_ref_w * 1e3:.2f} mW = (Qg_hs + Qg_ls) * Vdrive * fsw, excluded from "
            "p_loss_modeled_total_w) and bootstrap diode/capacitor charging losses."
        ),
        "Controller and gate-driver IC quiescent supply power consumption (Iq * Vin/Vcc).",
        (
            "Low-side body-diode reverse-recovery loss (Qrr * Vin * fsw) and MOSFET output "
            "capacitance (Coss) charge/discharge switching losses."
        ),
        (
            "Inductor AC winding skin-effect and proximity-effect losses (and inductor core loss "
            "is only an engineering approximation rather than a manufacturer Steinmetz curve)."
        ),
        (
            "Board-level parasitic losses in PCB copper traces, vias, solder pads, sense "
            "resistors, and input/output connector contact resistance."
        ),
    ]

    return LossAnalysisResult(
        points=breakdowns,
        p_out_w=p_out_w,
        r_ds_on_hs_hot_ohm=r_ds_on_hs_hot_ohm,
        r_ds_on_ls_hot_ohm=r_ds_on_ls_hot_ohm,
        p_gate_drive_ref_w=p_gate_drive_ref_w,
        nominal_efficiency_modeled=nom_bd.efficiency_modeled,
        worst_efficiency_modeled=worst_eff_bd.efficiency_modeled,
        worst_efficiency_vin_v=worst_eff_bd.vin_v,
        nominal_loss_total_w=nom_bd.p_loss_modeled_total_w,
        worst_loss_total_w=worst_loss_bd.p_loss_modeled_total_w,
        worst_loss_vin_v=worst_loss_bd.vin_v,
        core_loss_model_note=core_loss_model_note,
        model_assumptions=model_assumptions,
        unmodeled_loss_boundaries=unmodeled_loss_boundaries,
        operating_summary=op_summary,
    )
