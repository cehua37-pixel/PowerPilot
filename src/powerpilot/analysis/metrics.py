"""Measured open-loop power, component derating and operating limits."""

from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict

from powerpilot.analysis.attribution import (
    ConductionResult,
    RippleAttribution,
    SwitchNodeResult,
    analyze_ripple,
    analyze_switch_node,
    classify_conduction,
)
from powerpilot.analysis.waveform import SteadyStats, SteadyWindow, extract_steady_window
from powerpilot.design import BuckDesignResult, Severity
from powerpilot.design.margins import _aggregate_status, _upper_ratio_severity
from powerpilot.simulation.netlist_builder import Fidelity, SimNetlistBundle


class _Result(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class PowerMetrics(_Result):
    model_fidelity: Fidelity
    included_losses: list[str]
    excluded_losses: list[str]
    p_in_avg_w: float
    p_out_avg_w: float
    p_loss_sim_w: float
    efficiency_sim: float | None
    can_claim_hardware_efficiency_pass: Literal[False] = False
    efficiency_spec_status: Literal[
        "NOT_APPLICABLE_IDEAL_MODEL",
        "PASS_MODELED_POWER_STAGE_ONLY",
        "FAIL",
        "EVIDENCE_INSUFFICIENT",
    ]
    efficiency_note: str


def compute_efficiency(
    window: SteadyWindow, bundle: SimNetlistBundle, target_efficiency_min: float
) -> PowerMetrics:
    """Use the source side of Rfeed, with positive current entering the stage."""
    if not 0 < target_efficiency_min <= 1:
        raise ValueError("Expected an efficiency target in (0, 1]")
    w = window.wave
    pin = window.mean(w["v(vin)"] * w["i(vsense_in)"])
    pout = window.mean(w["v(out)"] * w["i(vsense_load)"])
    eta = pout / pin if pin > 0 else None
    if bundle.model_fidelity == "ideal":
        status = "NOT_APPLICABLE_IDEAL_MODEL"
    elif (
        not window.steady_converged
        or window.shoot_through_detected is not False
        or window.fsw_measured_hz is None
        or eta is None
        or not 0 <= eta <= 1
    ):
        status = "EVIDENCE_INSUFFICIENT"
    elif eta < target_efficiency_min:
        status = "FAIL"
    else:
        status = "PASS_MODELED_POWER_STAGE_ONLY"
    return PowerMetrics(
        model_fidelity=bundle.model_fidelity,
        included_losses=bundle.included_losses,
        excluded_losses=[
            *bundle.excluded_losses,
            "unmodeled board losses and controller quiescent current",
        ],
        p_in_avg_w=pin,
        p_out_avg_w=pout,
        p_loss_sim_w=pin - pout,
        efficiency_sim=eta,
        efficiency_spec_status=status,
        efficiency_note="从输入端到负载端的功率级仿真，包含馈线电阻。未完整覆盖板级损耗、外部栅极驱动及控制器静态功耗，不能证明实板效率达标。",
    )


class MosfetStress(_Result):
    part_id: str
    vds_peak_v: float
    id_peak_a: float
    id_rms_a: float


class CapacitorStress(_Result):
    part_id: str
    v_peak_v: float
    i_rms_a: float


class StressMetrics(_Result):
    inductor_part_id: str
    il_peak_a: float
    il_rms_a: float
    high_side: MosfetStress
    low_side: MosfetStress
    cin: CapacitorStress
    cout: CapacitorStress
    vout_dc_error_v: float
    vout_dc_error_ratio: float
    il_ripple_ratio: float
    stress_flags: dict[str, Severity]
    fail_limits: dict[str, float]
    overlimit_components: list[str]
    overall_status: Severity


def analyze_stress(
    window: SteadyWindow, design: BuckDesignResult, bundle: SimNetlistBundle
) -> StressMetrics:
    """Peak current uses absolute magnitude. Compare continuous MOSFET ratings with RMS.

    Capacitor ratings are bank totals. No pulsed drain rating is supplied in the
    catalog, so ID peak is reported independently of the continuous-current check.
    """
    w = window.wave
    spec = design.spec
    der = spec.derating
    ind = design.inductor.selected
    hs, ls = design.mosfets.high_side.selected, design.mosfets.low_side.selected
    cin, cout = design.input_capacitor, design.output_capacitor
    sw, bus = w["v(sw)"], w["v(vin_bus)"]

    def peak(y):
        return float(np.max(np.abs(y)))

    def rms(y):
        return float(np.sqrt(window.mean(y * y)))

    il = w["i(vsense_l)"]
    ih, ilow = w["i(vsense_hs)"], w["i(vsense_ls)"]
    high = MosfetStress(
        part_id=hs.part_id, vds_peak_v=np.max(bus - sw), id_peak_a=peak(ih), id_rms_a=rms(ih)
    )
    low = MosfetStress(
        part_id=ls.part_id, vds_peak_v=np.max(sw), id_peak_a=peak(ilow), id_rms_a=rms(ilow)
    )
    input_bank = CapacitorStress(
        part_id=cin.selected.part_id, v_peak_v=np.max(bus), i_rms_a=rms(w["i(vsense_in)"] - ih)
    )
    output_bank = CapacitorStress(
        part_id=cout.selected.part_id,
        v_peak_v=np.max(w["v(out)"]),
        i_rms_a=rms(w["i(vsense_cout)"] if "i(vsense_cout)" in w else il - w["i(vsense_load)"]),
    )
    flags: dict[str, Severity] = {}
    limits: dict[str, float] = {}
    over = []

    def check(name, part, value, rating, warn, fail):
        flags[name] = _upper_ratio_severity(value / rating, warn, fail)
        limits[name] = rating * fail
        if flags[name] == "FAIL" and part not in over:
            over.append(part)

    il_peak, il_rms = peak(il), rms(il)
    check(
        "inductor_isat_a",
        ind.part_id,
        il_peak,
        ind.i_sat_a,
        der.inductor_isat_warn_ratio,
        der.inductor_isat_fail_ratio,
    )
    check(
        "inductor_irms_a",
        ind.part_id,
        il_rms,
        ind.i_rms_a,
        der.inductor_irms_warn_ratio,
        der.inductor_irms_fail_ratio,
    )
    for role, stress, part in (("hs", high, hs), ("ls", low, ls)):
        check(
            f"{role}_vds_v",
            part.part_id,
            stress.vds_peak_v,
            part.v_ds_max_v,
            der.mosfet_vds_warn_ratio,
            der.mosfet_vds_fail_ratio,
        )
        check(
            f"{role}_id_rms_a",
            part.part_id,
            stress.id_rms_a,
            part.i_d_cont_a,
            der.mosfet_id_rms_warn_ratio,
            der.mosfet_id_rms_fail_ratio,
        )
    for role, stress, bank in (("cin", input_bank, cin), ("cout", output_bank, cout)):
        check(
            f"{role}_voltage_v",
            stress.part_id,
            stress.v_peak_v,
            bank.selected.voltage_rated_v,
            der.cap_voltage_warn_ratio,
            der.cap_voltage_fail_ratio,
        )
        check(
            f"{role}_ripple_a",
            stress.part_id,
            stress.i_rms_a,
            bank.i_rms_rated_total_a,
            der.cap_ripple_warn_ratio,
            der.cap_ripple_fail_ratio,
        )

    dc = window.vout_avg_v - spec.vout_v
    ratio = window.il_ripple_pp_a / spec.iout_max_a
    limits["vout_ripple_v"] = spec.vout_ripple_max_v
    limits["vout_dc_error_v"] = spec.vout_v * spec.vout_dc_tolerance_ratio
    flags["vout_ripple_v"] = "FAIL" if window.vout_ripple_pp_v > spec.vout_ripple_max_v else "PASS"
    flags["vout_dc_error_v"] = "FAIL" if abs(dc) > limits["vout_dc_error_v"] else "PASS"
    if np.isclose(bundle.params_snapshot.iout_a, spec.iout_max_a, rtol=1e-9, atol=0):
        limits["il_ripple_ratio_min"] = spec.inductor_ripple_ratio_min
        limits["il_ripple_ratio_max"] = spec.inductor_ripple_ratio_max
        flags["il_ripple_ratio"] = (
            "PASS"
            if spec.inductor_ripple_ratio_min <= ratio <= spec.inductor_ripple_ratio_max
            else "FAIL"
        )
    # A sizing assumption is a warning threshold. A derated device limit is a failure.
    flags["sw_overshoot"] = flags["ls_vds_v"]
    if (
        low.vds_peak_v > bundle.params_snapshot.vin_v * spec.assumptions.sw_ringing_factor
        and flags["sw_overshoot"] == "PASS"
    ):
        flags["sw_overshoot"] = "WARN"
    if window.shoot_through_detected is not None:
        flags["shoot_through"] = "FAIL" if window.shoot_through_detected else "PASS"
    flags["steady_window"] = "PASS" if window.steady_converged else "WARN"
    return StressMetrics(
        inductor_part_id=ind.part_id,
        il_peak_a=il_peak,
        il_rms_a=il_rms,
        high_side=high,
        low_side=low,
        cin=input_bank,
        cout=output_bank,
        vout_dc_error_v=dc,
        vout_dc_error_ratio=dc / spec.vout_v,
        il_ripple_ratio=ratio,
        stress_flags=flags,
        fail_limits=limits,
        overlimit_components=over,
        overall_status=_aggregate_status(list(flags.values())),
    )


class BuckMetrics(_Result):
    control_mode: Literal["open_loop"]
    steady: SteadyStats
    ripple: RippleAttribution
    conduction: ConductionResult
    switch_node: SwitchNodeResult
    power: PowerMetrics
    stress: StressMetrics


def analyze_buck(
    wave: dict[str, np.ndarray],
    design: BuckDesignResult,
    bundle: SimNetlistBundle,
    cycles: int = 20,
) -> BuckMetrics:
    """All results share a single aligned time window, including power and RMS integrals."""
    p = bundle.params_snapshot
    window = extract_steady_window(wave, p.fsw_hz, cycles, vin_v=p.vin_v, vdrive_v=p.vdrive_v)
    return BuckMetrics(
        control_mode=bundle.control_mode,
        steady=window,
        ripple=analyze_ripple(window),
        conduction=classify_conduction(window, p.synchronous_forced_pwm),
        switch_node=analyze_switch_node(window, p.vin_v),
        power=compute_efficiency(window, bundle, design.spec.target_efficiency_min),
        stress=analyze_stress(window, design, bundle),
    )
