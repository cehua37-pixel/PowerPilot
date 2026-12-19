"""Open-loop event measurements on the original nonuniform SPICE time axis."""

import math
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict

from powerpilot.analysis.waveform import _check_time, _timing, extract_steady_window


class _Transient(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, frozen=True)

    control_mode: Literal["open_loop"] = "open_loop"


class LoadStepResult(_Transient):
    direction: Literal["step_up", "step_down"]
    i_start_a: float
    i_end_a: float
    step_start_s: float
    edge_s: float
    edge_midpoint_s: float
    edge_measured_s: float
    edge_midpoint_measured_s: float
    hold_cycles: int
    hold_duration_s: float
    v_target_v: float
    tolerance_ratio: float
    excursion_limit_ratio: float
    recovery_max_s: float
    pre_steady_converged: bool
    post_steady_converged: bool
    v_pre_avg_v: float
    v_post_avg_v: float | None
    v_min_v: float
    v_max_v: float
    undershoot_v: float
    overshoot_v: float
    excursion_spec_pass: bool
    recovered: bool
    t_enter_s: float | None
    first_reexit_s: float | None = None
    recovery_time_s: float | None
    recovery_spec_pass: bool
    settling_to_post_dc_time_s: float | None


class StartupResult(_Transient):
    mode: Literal["soft_start", "hard_start"]
    initial_vout_v: float
    initial_il_a: float
    vout_target_v: float
    rise_reference: Literal["vout_target_v"] = "vout_target_v"
    t10_s: float | None
    t90_s: float | None
    rise_time_10_90_s: float | None
    vout_startup_peak_v: float
    vout_startup_overshoot_v: float
    vout_startup_overshoot_pct: float
    il_inrush_peak_a: float
    i_sat_a: float
    inrush_isat_utilization_ratio: float
    dead_time_hl_measured_s: float | None
    dead_time_lh_measured_s: float | None
    shoot_through_detected: bool | None


def _signals(wave, *names):
    t = np.asarray(wave["time"], dtype=float)
    _check_time(t)
    traces = [np.asarray(wave[name], dtype=float) for name in names]
    if any(y.shape != t.shape or not np.isfinite(y).all() for y in traces):
        raise ValueError("Invalid transient signals")
    return t, *traces


def _positive(*values):
    if not all(math.isfinite(x) and x > 0 for x in values):
        raise ValueError("Expected finite, positive event parameters")


def _held_entry(t, v, target, tol, hold):
    """First qualifying absolute entry time, with t already clipped at the midpoint.

    Split each linear segment at its band crossings. A jump from below to
    above (or vice versa) contributes both an entry and an exit, even when
    neither endpoint was sampled in band. Exact boundary values are inside.
    """
    lo, hi = target * (1 - tol), target * (1 + tol)
    side = (v > hi).astype(np.int8) - (v < lo).astype(np.int8)
    changes = np.flatnonzero(np.diff(side))

    def crossings(offset):
        idx = changes[side[changes + offset] != 0]
        limit = np.where(side[idx + offset] < 0, lo, hi)
        return t[idx] + (t[idx + 1] - t[idx]) * (limit - v[idx]) / (v[idx + 1] - v[idx])

    entries, exits = crossings(0), crossings(1)
    if side[0] == 0:
        entries = np.r_[t[0], entries]
    if side[-1] == 0:
        exits = np.r_[exits, t[-1]]
    good = np.flatnonzero(exits - entries >= hold - 8 * np.spacing(t[-1]))
    if not len(good):
        return None, None
    index = good[0]
    # A clipped interval ending in band gives no evidence of a later exit.
    reexit = None if side[-1] == 0 and index == len(exits) - 1 else float(exits[index])
    return float(entries[index]), reexit


def _first_rise(t, signal, level):
    hits = np.flatnonzero(signal >= level)
    if not len(hits):
        return None
    i = hits[0]
    if not i:
        return float(t[0])
    return float(np.interp(level, signal[i - 1 : i + 1], t[i - 1 : i + 1]))


def _measure_edge(t, current, start, edge, a, b):
    """Extrapolate the 10–90% span of the sensed linear ramp to full width."""
    section = slice(max(0, t.searchsorted(start - edge) - 1), t.searchsorted(start + 2 * edge) + 1)
    normalized = (current[section] - a) / (b - a)
    t10, mid, t90 = (_first_rise(t[section], normalized, x) for x in (0.1, 0.5, 0.9))
    if t10 is None or mid is None or t90 is None:
        raise ValueError("Missing sensed load edge")
    width = (t90 - t10) / 0.8
    if (
        abs(width - edge) > 0.01 * edge
        or abs(mid - start - edge / 2) > 0.01 * edge
        or abs(normalized[0]) > 0.01
        or abs(normalized[-1] - 1) > 0.01
    ):
        raise ValueError("Sensed load step differs from commanded edge or levels")
    return width, mid


def analyze_load_step(
    wave,
    *,
    step_start_s: float,
    i_start_a: float,
    i_end_a: float,
    fsw_hz: float = 200e3,
    v_target_v: float = 5.0,
    edge_s: float = 5e-6,
    tol: float = 0.01,
    hold_cycles: int = 10,
    recovery_max_s: float = 200e-6,
    excursion_limit_ratio: float = 0.05,
) -> LoadStepResult:
    """Measure one independently settled step, from its leading corner to RAW end."""
    _positive(step_start_s, fsw_hz, v_target_v, edge_s, recovery_max_s)
    if not 0 < tol < 1 or not 0 < excursion_limit_ratio < 1:
        raise ValueError("Invalid voltage band")
    if type(hold_cycles) is not int or hold_cycles < 1:
        raise ValueError("Expected a positive integer hold_cycles")
    if i_start_a == i_end_a or not all(math.isfinite(i) and i >= 0 for i in (i_start_a, i_end_a)):
        raise ValueError("Expected distinct, finite, nonnegative load currents")
    t, v, il, load = _signals(wave, "v(out)", "i(vsense_l)", "i(vsense_load)")
    start = step_start_s
    mid = start + edge_s / 2
    hold = hold_cycles / fsw_hz
    if t[0] >= start or t[-1] < start + edge_s:
        raise ValueError("Incomplete step window")
    # Interpolate the pre-event endpoint, never mixing post-step samples into its means.
    j = t.searchsorted(start)
    pre = extract_steady_window(
        {
            "time": np.r_[t[:j], start],
            "v(out)": np.r_[v[:j], np.interp(start, t, v)],
            "i(vsense_l)": np.r_[il[:j], np.interp(start, t, il)],
        },
        fsw_hz,
    )
    if not pre.steady_converged:
        raise ValueError(f"Unsettled pre-step window: {pre.convergence_note}")
    measured, measured_mid = _measure_edge(t, load, start, edge_s, i_start_a, i_end_a)
    post_v = None
    if t[-1] - start - edge_s >= 20 / fsw_hz:
        post = extract_steady_window({"time": t, "v(out)": v, "i(vsense_l)": il}, fsw_hz)
        if post.steady_converged:
            post_v = post.vout_avg_v

    corner = np.interp(start, t, v)
    low, high = float(min(corner, v[j:].min())), float(max(corner, v[j:].max()))
    k = t.searchsorted(mid, side="right")
    clock, voltage = np.r_[mid, t[k:]], np.r_[np.interp(mid, t, v), v[k:]]
    entered, reexit = _held_entry(clock, voltage, v_target_v, tol, hold)
    elapsed = None if entered is None else entered - mid
    settled = None if post_v is None else _held_entry(clock, voltage, post_v, tol, hold)[0]
    return LoadStepResult(
        direction="step_up" if i_end_a > i_start_a else "step_down",
        i_start_a=i_start_a,
        i_end_a=i_end_a,
        step_start_s=start,
        edge_s=edge_s,
        edge_midpoint_s=mid,
        edge_measured_s=measured,
        edge_midpoint_measured_s=measured_mid,
        hold_cycles=hold_cycles,
        hold_duration_s=hold,
        v_target_v=v_target_v,
        tolerance_ratio=tol,
        excursion_limit_ratio=excursion_limit_ratio,
        recovery_max_s=recovery_max_s,
        pre_steady_converged=pre.steady_converged,
        post_steady_converged=post_v is not None,
        v_pre_avg_v=pre.vout_avg_v,
        v_post_avg_v=post_v,
        v_min_v=low,
        v_max_v=high,
        undershoot_v=max(0, v_target_v - low),
        overshoot_v=max(0, high - v_target_v),
        excursion_spec_pass=low >= v_target_v * (1 - excursion_limit_ratio)
        and high <= v_target_v * (1 + excursion_limit_ratio),
        recovered=entered is not None,
        t_enter_s=entered,
        first_reexit_s=reexit,
        recovery_time_s=elapsed,
        recovery_spec_pass=elapsed is not None and elapsed <= recovery_max_s + 8 * math.ulp(t[-1]),
        settling_to_post_dc_time_s=None if settled is None else settled - mid,
    )


def analyze_soft_start(
    wave,
    *,
    i_sat_a: float,
    vout_target_v: float = 5.0,
    fsw_hz: float = 200e3,
    vdrive_v: float = 5.0,
    mode: Literal["soft_start", "hard_start"] = "soft_start",
) -> StartupResult:
    """First rising crossings relative to the target. Check initial state before measuring."""
    _positive(i_sat_a, vout_target_v, fsw_hz, vdrive_v)
    t, v, il = _signals(wave, "v(out)", "i(vsense_l)")
    if t[0] != 0 or abs(v[0]) > 1e-9 or abs(il[0]) > 1e-9:
        raise ValueError("Startup requires zero initial Vout and IL at t=0")
    t10, t90 = (_first_rise(t, v, x * vout_target_v) for x in (0.1, 0.9))
    peak = float(v.max())
    over = max(0, peak - vout_target_v)
    inrush = float(np.max(abs(il)))
    # Check every switching edge including the ramp, independently of the final window.
    gates = {"time": t}
    if "v(gate_hs)" in wave and "v(gate_ls)" in wave:
        _, gates["v(gate_hs)"], gates["v(gate_ls)"] = _signals(wave, "v(gate_hs)", "v(gate_ls)")
    timing = _timing(gates, fsw_hz, None, vdrive_v)
    return StartupResult(
        mode=mode,
        initial_vout_v=v[0],
        initial_il_a=il[0],
        vout_target_v=vout_target_v,
        t10_s=t10,
        t90_s=t90,
        rise_time_10_90_s=None if t10 is None or t90 is None else t90 - t10,
        vout_startup_peak_v=peak,
        vout_startup_overshoot_v=over,
        vout_startup_overshoot_pct=100 * over / vout_target_v,
        il_inrush_peak_a=inrush,
        i_sat_a=i_sat_a,
        inrush_isat_utilization_ratio=inrush / i_sat_a,
        dead_time_hl_measured_s=timing["dead_time_hl_measured_s"],
        dead_time_lh_measured_s=timing["dead_time_lh_measured_s"],
        shoot_through_detected=timing["shoot_through_detected"],
    )
