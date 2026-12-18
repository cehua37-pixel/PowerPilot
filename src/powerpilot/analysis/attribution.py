"""Time-weighted ripple decomposition, conduction state and switch-node diagnostics."""

from itertools import pairwise
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict
from scipy.integrate import cumulative_trapezoid
from scipy.optimize import nnls
from scipy.signal import find_peaks

from powerpilot.analysis.waveform import SteadyWindow


class RippleAttribution(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    current_source: str
    esr_est_ohm: float
    c_eff_est_f: float | None
    v_ripple_esr_pp_v: float
    v_ripple_cap_pp_v: float
    v_ripple_residual_pp_v: float
    esr_dominance_ratio: float
    esr_energy_ratio: float
    r_squared: float
    ripple_dominant_cause: Literal[
        "esr_dominant", "capacitive_dominant", "mixed_esr_capacitive", "esl_or_switching_spike"
    ]
    diagnosis: str


def analyze_ripple(window: SteadyWindow) -> RippleAttribution:
    """Project AC output onto current and charge using trapezoidal time weights.

    Dominance compares ESR and capacitive amplitudes (and independently their
    mean-square energies). Their peaks occur at different times. Neither sum
    is assumed to equal measured ripple. A nonphysical 1/C is left unidentified.
    """
    w = window.wave
    t = w["time"]
    source = "i(vsense_cout)" if "i(vsense_cout)" in w else "i(vsense_l)"
    current = w[source] - window.mean(w[source])
    ac = w["v(out)"] - window.vout_avg_v
    q = cumulative_trapezoid(current, t, initial=0)
    # Remove the charge imbalance of each cycle, with a continuous baseline
    # interpolated through all boundary charges, then center in time.
    idx = window.boundaries
    q -= np.interp(t, t[idx], q[idx])
    q -= window.mean(q)
    dt = np.diff(t)
    weights = (np.r_[0.0, dt] + np.r_[dt, 0.0]) / (2 * (t[-1] - t[0]))
    root = np.sqrt(weights)
    basis = root[:, None] * np.column_stack((current, q))
    scales = np.linalg.norm(basis, axis=0)
    energy = float(weights @ (ac * ac))
    if energy <= 0 or np.any(scales == 0) or np.linalg.matrix_rank(basis / scales) < 2:
        raise ValueError("Insufficient independent ripple excitation for ESR and C estimation")
    # Normalize the A and C columns before solving. The nonnegative constraint
    # is inactive for physical RC fits and prevents negative C for dominant ESL.
    coefficients, _ = nnls(basis / scales, root * ac)
    r, inv_c = coefficients / scales
    vr, vc = r * current, inv_c * q
    residual = ac - vr - vc
    r2 = 1 - float(weights @ (residual**2)) / energy
    rp, cp, sp = map(float, (np.ptp(vr), np.ptp(vc), np.ptp(residual)))
    ratio = rp / (rp + cp) if rp + cp else 0.0
    er, ec = float(weights @ (vr * vr)), float(weights @ (vc * vc))
    if sp >= 0.5 * window.vout_ripple_pp_v or r2 < 0.85:
        cause = "esl_or_switching_spike"
        note = "RC 拟合残差较大，可能来自电容 ESL、换流耦合或尖峰。请核对边沿采样和回路寄生参数。"
    elif ratio >= 2 / 3:
        cause = "esr_dominant"
        note = "电流同相的 ESR 压降主导纹波，优先检查电容等效串联电阻及并联数量。"
    elif ratio <= 1 / 3:
        cause = "capacitive_dominant"
        note = "电荷积分项主导纹波，优先检查直流偏压下的有效容值和电感纹波。"
    else:
        cause = "mixed_esr_capacitive"
        note = "ESR 与容性分量相近，需同时核对两项。相位不同，峰峰值不能直接相加。"
    if not inv_c:
        note += " 波形无法支持正的有效容值估计。"
    if source != "i(vsense_cout)":
        note += " 缺少电容支路采样，采用电感交流电流近似，假设负载电流恒定。"
    if not window.steady_converged:
        note += " 稳态校验未通过，归因仅供排查。"
    return RippleAttribution(
        current_source=source,
        esr_est_ohm=r,
        c_eff_est_f=1 / inv_c if inv_c else None,
        v_ripple_esr_pp_v=rp,
        v_ripple_cap_pp_v=cp,
        v_ripple_residual_pp_v=sp,
        esr_dominance_ratio=ratio,
        esr_energy_ratio=er / (er + ec) if er + ec else 0.0,
        r_squared=r2,
        ripple_dominant_cause=cause,
        diagnosis=note,
    )


class ConductionResult(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    conduction_mode: Literal["CCM", "FCCM_REVERSE", "DCM", "BCM"]
    zero_crossing_detected: bool
    reverse_current_peak_a: float
    zero_dwell_ratio: float
    zero_tol_a: float
    floating_sw_ratio: float


def _below_fraction(t, y, level):
    """Time below a threshold, with linear interpolation of each crossing."""
    dy = np.diff(y)
    flat = dy == 0
    fraction = np.divide(level - y[:-1], dy, out=np.zeros_like(dy), where=~flat).clip(0, 1)
    below = np.where(flat, y[:-1] <= level, np.where(dy > 0, fraction, 1 - fraction))
    return float(np.diff(t) @ below / (t[-1] - t[0]))


def classify_conduction(
    window: SteadyWindow, synchronous_forced_pwm: bool = True, zero_tol_a: float | None = None
) -> ConductionResult:
    """Separate a brief boundary touch from sustained dwell or forced reverse current."""
    w = window.wave
    t, il = w["time"], w["i(vsense_l)"]
    tol = max(1e-3, 0.01 * window.il_ripple_pp_a) if zero_tol_a is None else zero_tol_a
    if not np.isfinite(tol) or tol <= 0:
        raise ValueError("zero_tol_a must be positive and finite")
    floating = 0.0
    if "v(sw)" in w:
        sw = w["v(sw)"]
        vin = window.mean(w["v(vin)"]) if "v(vin)" in w else float(np.max(sw))
        # With the LS channel disabled, Coss can ring about zero inductor current.
        # Count off-rail voltage only at small currents, excluding switching edges.
        near = np.abs(il) <= max(tol, 0.08 * window.il_ripple_pp_a)
        floating = window.mean((near & (sw > 0.1 * vin) & (sw < 0.9 * vin)).astype(float))
        if not synchronous_forced_pwm and floating > 0.03 and zero_tol_a is None:
            tol = max(tol, 0.08 * window.il_ripple_pp_a)
    dwell = _below_fraction(t, il, tol) - _below_fraction(t, il, -tol)
    minimum = float(il.min())
    if minimum > tol:
        mode = "CCM"
    elif synchronous_forced_pwm and minimum < -tol:
        mode = "FCCM_REVERSE"
    elif dwell >= 0.04 or (not synchronous_forced_pwm and floating > 0.03):
        mode = "DCM"
    else:
        mode = "BCM"
    return ConductionResult(
        conduction_mode=mode,
        zero_crossing_detected=bool(minimum <= 0 <= il.max()),
        reverse_current_peak_a=max(0.0, -minimum),
        zero_dwell_ratio=dwell,
        zero_tol_a=tol,
        floating_sw_ratio=floating,
    )


class SwitchNodeResult(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    v_sw_max_v: float
    v_sw_min_v: float
    sw_overshoot_v: float
    sw_overshoot_pct: float
    sw_undershoot_v: float
    sw_ringing_detected: bool
    sw_ringing_frequency_hz: float | None
    model_note: str


def analyze_switch_node(window: SteadyWindow, vin_v: float | None = None) -> SwitchNodeResult:
    """Estimate ringing from bursts of at least three successive same-polarity peaks."""
    w = window.wave
    t, sw = w["time"], w["v(sw)"]
    vin = window.mean(w["v(vin)"]) if vin_v is None else vin_v
    if not np.isfinite(vin) or vin <= 0:
        raise ValueError("Switch-node analysis requires a positive input voltage")
    low, high = float(sw.min()), float(sw.max())
    excess = max(0.0, high - vin)
    periods = []
    for signal in (sw, -sw):
        # Ignore numerical commutation chatter below 1.5% of the input rail.
        peaks = find_peaks(signal, prominence=0.015 * vin)[0]
        # Exclude PWM spacings and isolated overshoot. Require comparable
        # consecutive spacings so a pair of unrelated spikes is not a burst.
        for a, b in pairwise(np.diff(t[peaks])):
            if max(a, b) < 0.08 / window.fsw_hz and 0.7 < a / b < 1.4:
                periods.append((a + b) / 2)
    return SwitchNodeResult(
        v_sw_max_v=high,
        v_sw_min_v=low,
        sw_overshoot_v=excess,
        sw_overshoot_pct=100 * excess / vin,
        sw_undershoot_v=max(0.0, -low),
        sw_ringing_detected=bool(periods),
        sw_ringing_frequency_hz=1 / np.median(periods) if periods else None,
        model_note="下冲包含体二极管续流负压。pp_mosfet_sw 采用阶跃开关，可能高估 di/dt 和寄生电感过冲，需结合实测复核。",
    )
