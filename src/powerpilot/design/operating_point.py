"""Multi-Vin steady-state duty-cycle and CCM/DCM operating-point solver for synchronous Buck."""

from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from powerpilot.design.schema import BuckDesignSpec

ConductionMode = Literal["CCM", "BCM", "DCM_OR_FCCM_REVERSAL"]
InductanceSource = Literal["specified", "nominal_target_reference"]

_BCM_REL_TOL = 1e-9
_BCM_ABS_TOL = 1e-12
_VIN_MATCH_REL_TOL = 1e-9
_VIN_MATCH_ABS_TOL = 1e-12


class ParasiticDrops(BaseModel):
    """Lumped resistive parasitic drops included in steady-state volt-second balance."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    r_dcr_ohm: float = Field(default=0.0, ge=0.0)
    r_ds_on_hs_ohm: float = Field(default=0.0, ge=0.0)
    r_ds_on_ls_ohm: float = Field(default=0.0, ge=0.0)


class OperatingPointResult(BaseModel):
    """Steady-state Buck operating point evaluated at one discrete input voltage."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    vin_v: float
    is_nominal: bool
    duty_ideal: float
    duty_loss: float
    inductance_h: float
    il_ripple_a: float
    il_ripple_ratio: float
    il_peak_a: float
    il_valley_a: float
    il_rms_a: float
    i_crit_ccm_a: float
    l_crit_full_load_h: float
    l_crit_min_load_h: float | None
    full_load_mode: ConductionMode
    min_load_mode: ConductionMode
    conduction_regime_note: str


class MultiPointOperatingSummary(BaseModel):
    """Aggregated operating-point summary across all discrete Vin points."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    points: list[OperatingPointResult]
    inductance_h: float
    inductance_source: InductanceSource
    parasitics: ParasiticDrops
    nominal_point_index: int
    nominal_vin_v: float
    max_duty_point_index: int
    max_duty_vin_v: float
    max_il_ripple_point_index: int
    max_il_ripple_vin_v: float
    max_il_peak_point_index: int
    max_il_peak_vin_v: float
    synchronous_forced_pwm: bool
    model_assumptions: list[str]

    @property
    def nominal_point(self) -> OperatingPointResult:
        return self.points[self.nominal_point_index]

    @property
    def max_duty_point(self) -> OperatingPointResult:
        return self.points[self.max_duty_point_index]

    @property
    def max_il_ripple_point(self) -> OperatingPointResult:
        return self.points[self.max_il_ripple_point_index]

    @property
    def max_il_peak_point(self) -> OperatingPointResult:
        return self.points[self.max_il_peak_point_index]


def _compute_lossy_duty(
    vin_v: float,
    vout_v: float,
    iout_a: float,
    parasitics: ParasiticDrops,
) -> tuple[float, float]:
    """Compute steady-state synchronous Buck duty cycle including DCR and MOSFET Rds(on).

    Volt-second balance under small-ripple approximation:
        D * [Vin - Iout * (R_hs + R_dcr) - Vout]
      + (1 - D) * [-Vout - Iout * (R_dcr + R_ls)] = 0
    yielding:
        D_loss = (Vout + Iout * (R_dcr + R_ls)) / (Vin - Iout * (R_hs - R_ls)).
    """
    v_eff_off = vout_v + iout_a * (parasitics.r_dcr_ohm + parasitics.r_ds_on_ls_ohm)
    denom = vin_v - iout_a * (parasitics.r_ds_on_hs_ohm - parasitics.r_ds_on_ls_ohm)
    if denom <= 0.0:
        raise ValueError(
            f"Insufficient low-Vin headroom at Vin={vin_v:.6g} V: "
            f"volt-second denominator is {denom:.6g} V (<= 0)"
        )
    duty_loss = v_eff_off / denom
    if not math.isfinite(duty_loss) or duty_loss <= 0.0 or duty_loss >= 1.0:
        raise ValueError(
            f"Insufficient low-Vin headroom at Vin={vin_v:.6g} V: "
            f"required duty_loss={duty_loss:.6f} is outside (0, 1)"
        )
    return float(duty_loss), float(v_eff_off)


def _classify_conduction_mode(iout_a: float, i_crit_ccm_a: float) -> ConductionMode:
    if math.isclose(iout_a, i_crit_ccm_a, rel_tol=_BCM_REL_TOL, abs_tol=_BCM_ABS_TOL):
        return "BCM"
    if iout_a > i_crit_ccm_a:
        return "CCM"
    return "DCM_OR_FCCM_REVERSAL"


def _build_conduction_regime_note(
    full_load_mode: ConductionMode,
    min_load_mode: ConductionMode,
    iout_min_a: float,
    i_crit_ccm_a: float,
    synchronous_forced_pwm: bool,
) -> str:
    if full_load_mode == "CCM" and min_load_mode == "CCM":
        return "Remains in CCM from min load through full load."
    if synchronous_forced_pwm:
        min_load_valley_a = iout_min_a - i_crit_ccm_a
        return (
            "Synchronous forced PWM (FCCM): below I_crit the low-side MOSFET stays on, "
            f"allowing reverse inductor current (min-load valley {min_load_valley_a:.4f} A) "
            "while keeping CCM volt-second duty cycle."
        )
    return (
        "Non-synchronous / diode emulation: below I_crit inductor current clamps at 0 A "
        "and converter enters true DCM with reduced duty cycle."
    )


def solve_operating_points(
    spec: BuckDesignSpec,
    inductance_h: float | None = None,
    parasitics: ParasiticDrops | None = None,
) -> MultiPointOperatingSummary:
    """Solve steady-state duty cycle, inductor ripple, and CCM/DCM modes across all Vin points."""
    eff_parasitics = parasitics if parasitics is not None else ParasiticDrops()

    if inductance_h is not None:
        if (
            isinstance(inductance_h, bool)
            or not isinstance(inductance_h, (int, float))
            or not math.isfinite(inductance_h)
            or inductance_h <= 0.0
        ):
            raise ValueError(f"inductance_h must be a positive finite number, got {inductance_h!r}")
        resolved_l_h = float(inductance_h)
        inductance_source: InductanceSource = "specified"
    else:
        duty_nom_loss, v_eff_off_nom = _compute_lossy_duty(
            spec.vin_nom_v, spec.vout_v, spec.iout_max_a, eff_parasitics
        )
        delta_il_target_a = spec.inductor_ripple_ratio_target * spec.iout_max_a
        resolved_l_h = float(
            v_eff_off_nom * (1.0 - duty_nom_loss) / (spec.fsw_hz * delta_il_target_a)
        )
        inductance_source = "nominal_target_reference"

    vin_points = spec.resolved_vin_points()
    results: list[OperatingPointResult] = []
    nominal_idx: int | None = None

    for idx, vin_v in enumerate(vin_points):
        is_nom = math.isclose(
            vin_v, spec.vin_nom_v, rel_tol=_VIN_MATCH_REL_TOL, abs_tol=_VIN_MATCH_ABS_TOL
        )
        if is_nom:
            nominal_idx = idx

        duty_ideal = float(spec.vout_v / vin_v)
        duty_loss, v_eff_off = _compute_lossy_duty(
            vin_v, spec.vout_v, spec.iout_max_a, eff_parasitics
        )
        il_ripple_a = float(v_eff_off * (1.0 - duty_loss) / (spec.fsw_hz * resolved_l_h))
        il_ripple_ratio = float(il_ripple_a / spec.iout_max_a)
        half_ripple_a = 0.5 * il_ripple_a
        il_peak_a = float(spec.iout_max_a + half_ripple_a)
        il_valley_a = float(spec.iout_max_a - half_ripple_a)
        il_rms_a = float(math.sqrt(spec.iout_max_a**2 + (il_ripple_a**2) / 12.0))

        i_crit_ccm_a = float(half_ripple_a)
        l_crit_full_load_h = float(
            v_eff_off * (1.0 - duty_loss) / (2.0 * spec.fsw_hz * spec.iout_max_a)
        )
        l_crit_min_load_h = (
            float(v_eff_off * (1.0 - duty_loss) / (2.0 * spec.fsw_hz * spec.iout_min_a))
            if spec.iout_min_a > 0.0
            else None
        )
        full_load_mode = _classify_conduction_mode(spec.iout_max_a, i_crit_ccm_a)
        min_load_mode = _classify_conduction_mode(spec.iout_min_a, i_crit_ccm_a)
        regime_note = _build_conduction_regime_note(
            full_load_mode=full_load_mode,
            min_load_mode=min_load_mode,
            iout_min_a=spec.iout_min_a,
            i_crit_ccm_a=i_crit_ccm_a,
            synchronous_forced_pwm=spec.assumptions.synchronous_forced_pwm,
        )

        results.append(
            OperatingPointResult(
                vin_v=float(vin_v),
                is_nominal=is_nom,
                duty_ideal=duty_ideal,
                duty_loss=duty_loss,
                inductance_h=resolved_l_h,
                il_ripple_a=il_ripple_a,
                il_ripple_ratio=il_ripple_ratio,
                il_peak_a=il_peak_a,
                il_valley_a=il_valley_a,
                il_rms_a=il_rms_a,
                i_crit_ccm_a=i_crit_ccm_a,
                l_crit_full_load_h=l_crit_full_load_h,
                l_crit_min_load_h=l_crit_min_load_h,
                full_load_mode=full_load_mode,
                min_load_mode=min_load_mode,
                conduction_regime_note=regime_note,
            )
        )

    assert nominal_idx is not None  # Guaranteed by BuckDesignSpec validation.
    max_duty_idx = max(range(len(results)), key=lambda i: results[i].duty_loss)
    max_ripple_idx = max(range(len(results)), key=lambda i: results[i].il_ripple_a)
    max_peak_idx = max(range(len(results)), key=lambda i: results[i].il_peak_a)

    mode_policy_assumption = (
        "Synchronous forced PWM (synchronous_forced_pwm=True): operating below I_crit enters "
        "FCCM with reverse inductor current while preserving CCM volt-second duty cycle."
        if spec.assumptions.synchronous_forced_pwm
        else "Non-synchronous / diode emulation (synchronous_forced_pwm=False): operating below "
        "I_crit clamps inductor current at 0 A and enters true DCM (CCM duty-cycle equations no "
        "longer describe light-load waveforms)."
    )
    inductance_assumption = (
        f"Inductance fixed to caller-specified L={resolved_l_h * 1e6:.4g} uH across all Vin points."
        if inductance_source == "specified"
        else f"Inductance set to nominal reference L_ref={resolved_l_h * 1e6:.4g} uH targeting "
        f"{spec.inductor_ripple_ratio_target * 100.0:.2f}% ripple at Vin_nom={spec.vin_nom_v} V."
    )
    model_assumptions = [
        (
            f"Periodic steady state at fixed switching frequency fsw={spec.fsw_hz:.6g} Hz "
            "(startup and load-step transients excluded)."
        ),
        (
            "Small-ripple approximation for average resistive voltage drop using lumped "
            f"R_DCR={eff_parasitics.r_dcr_ohm:.6g} ohm, "
            f"R_ds_on_hs={eff_parasitics.r_ds_on_hs_ohm:.6g} ohm, "
            f"R_ds_on_ls={eff_parasitics.r_ds_on_ls_ohm:.6g} ohm."
        ),
        (
            "Dead-time body-diode drop, finite switching transition times, and magnetic core "
            "saturation are excluded from steady-state duty-cycle volt-second balance."
        ),
        (
            "Light-load CCM boundary (i_crit_ccm_a = delta_il / 2 and l_crit_min_load_h) uses "
            "full-load volt-second ripple (weak parasitic drop dependence on load ignored)."
        ),
        mode_policy_assumption,
        inductance_assumption,
    ]

    return MultiPointOperatingSummary(
        points=results,
        inductance_h=resolved_l_h,
        inductance_source=inductance_source,
        parasitics=eff_parasitics,
        nominal_point_index=nominal_idx,
        nominal_vin_v=results[nominal_idx].vin_v,
        max_duty_point_index=max_duty_idx,
        max_duty_vin_v=results[max_duty_idx].vin_v,
        max_il_ripple_point_index=max_ripple_idx,
        max_il_ripple_vin_v=results[max_ripple_idx].vin_v,
        max_il_peak_point_index=max_peak_idx,
        max_il_peak_vin_v=results[max_peak_idx].vin_v,
        synchronous_forced_pwm=spec.assumptions.synchronous_forced_pwm,
        model_assumptions=model_assumptions,
    )
