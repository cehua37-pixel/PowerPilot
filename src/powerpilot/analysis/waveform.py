"""Read a single real SPICE transient and measure complete PWM periods."""

import math
import re
import warnings
from itertools import pairwise
from pathlib import Path
from typing import TypedDict

import numpy as np
from pydantic import BaseModel, ConfigDict, Field
from scipy.integrate import trapezoid


class RawMetadata(TypedDict):
    simulator_format: str
    plotname: str
    flags: list[str]
    variables: list[str]
    n_points: int
    offset_s: float


def _marker(raw: bytes):
    wide = raw.startswith((b"\xff\xfe", b"T\x00i\x00"))
    if wide:
        markers = [s.encode("utf-16le") for s in ("\nBinary:", "\nValues:")]
        pattern = b"(?:" + b"|".join(markers) + rb")(?:\r\x00)?\n\x00"
    else:
        pattern = rb"^(Values|Binary):\r?\n"
    return re.search(pattern, raw, re.MULTILINE), wide


def _header(raw: bytes) -> tuple[RawMetadata, int, bool]:
    marker, wide = _marker(raw)
    if not marker:
        raise ValueError("Missing RAW data marker")
    encoding = "utf-16le" if wide else "utf-8-sig"
    text = raw[: marker.start()].decode(encoding, errors="replace").removeprefix("\ufeff")
    binary = "Binary" in marker[0].decode(encoding)
    try:
        header, variables = text.replace("\r\n", "\n").split("Variables:\n")
        fields = dict(line.split(":", 1) for line in header.splitlines() if line.strip())
        flags = fields["Flags"].lower().split()
        plot = fields["Plotname"].strip()
        n, width = int(fields["No. Points"]), int(fields["No. Variables"])
        columns = [line.split() for line in variables.splitlines() if line.strip()]
        names = [col[1].lower() for col in columns]
        offset = float(fields.get("Offset", "0"))
    except (ValueError, KeyError, IndexError) as exc:
        raise ValueError("Invalid RAW header or variable table") from exc
    lt = wide or "ltspice" in fields.get("Command", "").lower() or "forward" in flags
    allowed = {"real", "forward", "nocompression", "double"} if lt else {"real"}
    if "real" not in flags or set(flags) - allowed or plot != "Transient Analysis":
        raise ValueError("Expected one real transient with sample-major data")
    if (
        n < 2
        or width < 1
        or len(names) != width
        or len(set(names)) != width
        or names[0] != "time"
        or any(len(col) < 3 or int(col[0]) != i for i, col in enumerate(columns))
    ):
        raise ValueError("Invalid RAW point count or variable table")
    if not math.isfinite(offset):
        raise ValueError("Non-finite RAW time offset")
    fmt = ("ltspice" if lt else "ngspice") + ("_binary" if binary else "_ascii")
    return (
        RawMetadata(
            simulator_format=fmt,
            plotname=plot,
            flags=flags,
            variables=names,
            n_points=n,
            offset_s=offset,
        ),
        marker.end(),
        wide,
    )


def read_raw_metadata(path: Path) -> RawMetadata:
    """Read just the header. Time, voltage and current traces use s, V and A."""
    with Path(path).open("rb") as stream:
        prefix = b""
        while block := stream.read(8192):
            prefix += block
            if _marker(prefix)[0]:
                return _header(prefix)[0]
    raise ValueError(f"{path}: missing RAW data marker")


def _check_time(t: np.ndarray) -> None:
    if t.ndim != 1 or len(t) < 2 or not np.isfinite(t).all():
        raise ValueError("Expected at least two finite time samples")
    bad = np.flatnonzero(np.diff(t) <= 0)
    if len(bad):
        raise ValueError(f"Duplicate or decreasing RAW time at sample {bad[0] + 1}")


def read_raw(path: Path) -> dict[str, np.ndarray]:
    """Return lower-case trace names and float64 SI values, including absolute time."""
    raw = Path(path).read_bytes()
    meta, start, wide = _header(raw)
    n, names = meta["n_points"], meta["variables"]
    width = len(names)
    if meta["simulator_format"].endswith("_ascii"):
        body = raw[start:]
        if wide and b"\x00" in body[:32]:
            body = body.decode("utf-16le").encode("ascii")
        if not body.endswith(b"\n"):
            raise ValueError(f"{path}: incomplete ASCII RAW record")
        # Avoid making a Python bytes object per number in long transients.
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            try:
                rows = np.fromstring(body, sep=" ", dtype=np.float64).reshape(n, width + 1)
            except DeprecationWarning as exc:
                raise ValueError(f"{path}: invalid ASCII RAW data") from exc
        if not np.array_equal(rows[:, 0], np.arange(n)):
            raise ValueError(f"{path}: invalid ASCII sample indices")
        values = rows[:, 1:]
    elif meta["simulator_format"] == "ltspice_binary" and "double" not in meta["flags"]:
        dtype = np.dtype([("time", "<f8"), ("traces", "<f4", (width - 1,))])
        rows = np.frombuffer(raw, dtype=dtype, offset=start).reshape(n)
        values = np.column_stack((rows["time"], rows["traces"]))
    else:
        values = np.frombuffer(raw, dtype="<f8", offset=start).reshape(n, width)
    if not np.isfinite(values).all():
        raise ValueError(f"{path}: non-finite RAW data")
    wave = dict(zip(names, values.T, strict=True))
    if meta["offset_s"]:
        wave["time"] = wave["time"] + meta["offset_s"]
    _check_time(wave["time"])
    return wave


class SteadyStats(BaseModel):
    """Time-weighted measurements for the final whole switching periods."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    window_start_s: float
    window_end_s: float
    window_cycles: int
    fsw_hz: float
    dt_max_s: float
    undersampled: bool
    vout_avg_v: float
    il_avg_a: float
    vout_ripple_pp_v: float
    il_ripple_pp_a: float
    vout_ripple_cycle_worst_v: float
    il_ripple_cycle_worst_a: float
    vout_cycle_means_v: list[float]
    il_cycle_means_a: list[float]
    vout_cycle_drift_v: list[float]
    il_cycle_drift_a: list[float]
    vout_half_drift_v: float
    il_half_drift_a: float
    steady_converged: bool
    convergence_note: str
    fsw_measured_hz: float | None
    fsw_error_pct: float | None
    duty_effective: float | None
    dead_time_hl_measured_s: float | None
    dead_time_lh_measured_s: float | None
    shoot_through_detected: bool | None


class SteadyWindow(SteadyStats):
    """Stats plus clipped, aligned arrays. Arrays stay out of JSON reports."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, arbitrary_types_allowed=True)
    wave: dict[str, np.ndarray] = Field(exclude=True)
    boundaries: np.ndarray = Field(exclude=True)

    def mean(self, y: np.ndarray) -> float:
        return float(trapezoid(y, self.wave["time"]) / (self.window_end_s - self.window_start_s))


def _clip(wave, fsw_hz, cycles):
    t = np.asarray(wave["time"], dtype=np.float64)
    _check_time(t)
    if not math.isfinite(fsw_hz) or fsw_hz <= 0 or not isinstance(cycles, int) or cycles <= 0:
        raise ValueError("Expected positive frequency and integer cycle count")
    start = float(t[-1]) - cycles / fsw_hz
    tol = 8 * np.spacing(abs(t[-1]))
    if start < t[0] - tol:
        raise ValueError(f"Transient too short for {cycles} complete periods")
    start = max(start, t[0])
    first = np.searchsorted(t, start, side="right")
    clipped = {"time": np.r_[start, t[first:]]}
    for name, signal in wave.items():
        if name == "time":
            continue
        signal = np.asarray(signal, dtype=np.float64)
        if signal.shape != t.shape or not np.isfinite(signal).all():
            raise ValueError(f"Invalid waveform: {name}")
        clipped[name] = np.r_[np.interp(start, t, signal), signal[first:]]
    return clipped


def _edges(t, y, level):
    high = y > level
    i = np.flatnonzero(np.diff(high))
    times = t[i] + (t[i + 1] - t[i]) * (level - y[i]) / (y[i + 1] - y[i])
    return times[~high[i]], times[high[i]]


def _dead_time(falls, rises, period):
    if not len(falls) or not len(rises):
        return None, False
    # Pair the nearest opposite edges, retaining negative gaps for overlap.
    i = np.searchsorted(falls, rises)
    prev = rises - falls[np.maximum(i - 1, 0)]
    after = rises - falls[np.minimum(i, len(falls) - 1)]
    gaps = np.where(np.abs(prev) < np.abs(after), prev, after)
    gaps = gaps[np.abs(gaps) < period / 2]
    if not len(gaps):
        return None, False
    return float(np.median(gaps)), bool(np.any(gaps < -period * 1e-9))


def _timing(w, fsw, vin, vdrive):
    t = w["time"]
    freq = duty = hl = lh = overlap = None
    if "v(sw)" in w:
        sw = w["v(sw)"]
        if vin is None:
            vin = float(np.median(w["v(vin)"])) if "v(vin)" in w else float(np.max(sw))
        rises, falls = _edges(t, sw, vin / 2)
        # Integrate the exact threshold intervals, including partial edge cycles.
        starts = np.r_[t[0], rises] if sw[0] > vin / 2 else rises
        stops = np.r_[falls, t[-1]] if sw[-1] > vin / 2 else falls
        # During diode freewheeling the undriven node may cross half Vin again.
        # Qualify ambiguous pulses using HS timing, but measure SW crossings.
        if "v(gate_hs)" in w:
            gate = w["v(gate_hs)"]
            commands, _ = _edges(t, gate, (vdrive or gate.max()) / 2)
            if len(commands) and len(rises) > len(commands):
                idx = np.searchsorted(rises, commands)
                before = np.maximum(idx - 1, 0)
                after = np.minimum(idx, len(rises) - 1)
                closest = np.where(
                    abs(rises[before] - commands) < abs(rises[after] - commands), before, after
                )
                selected = np.unique(closest)
                rises = rises[selected]
                selected = selected + int(sw[0] > vin / 2)
                if sw[0] > vin / 2:
                    selected = np.r_[0, selected]
                starts, stops = starts[selected], stops[selected]
        duty = float(np.sum(stops - starts) / (t[-1] - t[0]))
        periods = np.diff(rises)
        if len(periods) and np.median(periods) > 0:
            freq = 1 / float(np.median(periods))
    if "v(gate_hs)" in w and "v(gate_ls)" in w:
        high, low = w["v(gate_hs)"], w["v(gate_ls)"]
        level = (vdrive if vdrive is not None else max(high.max(), low.max())) / 2
        hr, hf = _edges(t, high, level)
        lr, lf = _edges(t, low, level)
        hl, cross_hl = _dead_time(hf, lr, 1 / fsw)
        lh, cross_lh = _dead_time(lf, hr, 1 / fsw)
        overlap = bool(np.any((high > level) & (low > level)) or cross_hl or cross_lh)
    return {
        "fsw_measured_hz": freq,
        "fsw_error_pct": None if freq is None else 100 * (freq / fsw - 1),
        "duty_effective": duty,
        "dead_time_hl_measured_s": hl,
        "dead_time_lh_measured_s": lh,
        "shoot_through_detected": overlap,
    }


def extract_steady_window(
    wave,
    fsw_hz: float,
    cycles: int = 20,
    *,
    vin_v: float | None = None,
    vdrive_v: float | None = None,
) -> SteadyWindow:
    """Align whole cycles. Compare half-window means and guard against oscillatory drift.

    Voltage drift limit is 0.1%, current drift limit 0.5% (1 mV/mA floors).
    Peak-to-peak spread of cycle means must also stay within twice these limits.
    """
    clipped = _clip(wave, fsw_hz, cycles)
    original = clipped["time"]
    dt = float(np.diff(original).max())
    undersampled = dt > (1 + 1e-10) / (20 * fsw_hz)
    edges = np.linspace(original[0], original[-1], cycles + 1)
    t = np.union1d(original, edges)
    bounds = np.searchsorted(t, edges)
    w = {key: np.interp(t, original, y) for key, y in clipped.items()}
    w["time"] = t
    if "i(vsense_l)" not in w:
        w["i(vsense_l)"] = w["i(l1)"]
    v, il = w["v(out)"], w["i(vsense_l)"]

    def stats(y):
        means = []
        peaks = []
        for a, b in pairwise(bounds):
            means.append(float(trapezoid(y[a : b + 1], t[a : b + 1]) / (t[b] - t[a])))
            peaks.append(float(np.ptp(y[a : b + 1])))
        half = cycles // 2
        drift = float(np.mean(means[-half:]) - np.mean(means[:half])) if half else 0.0
        return means, max(peaks), drift

    vm, vpp, dv = stats(v)
    im, ipp, di = stats(il)
    reasons = []
    if undersampled:
        reasons.append("欠采样，最大步长超过周期的 1/20")
    if cycles < 2:
        reasons.append("至少需要两个周期判断收敛")
    for name, means, drift, rel in (("输出电压", vm, dv, 0.001), ("电感电流", im, di, 0.005)):
        limit = max(0.001, abs(np.mean(means)) * rel)
        if abs(drift) > limit or np.ptp(means) > 2 * limit:
            reasons.append(f"{name}周期均值仍在漂移")
    return SteadyWindow(
        wave=w,
        boundaries=bounds,
        window_start_s=t[0],
        window_end_s=t[-1],
        window_cycles=cycles,
        fsw_hz=fsw_hz,
        dt_max_s=dt,
        undersampled=undersampled,
        vout_avg_v=np.mean(vm),
        il_avg_a=np.mean(im),
        vout_ripple_pp_v=np.ptp(v),
        il_ripple_pp_a=np.ptp(il),
        vout_ripple_cycle_worst_v=vpp,
        il_ripple_cycle_worst_a=ipp,
        vout_cycle_means_v=vm,
        il_cycle_means_a=im,
        vout_cycle_drift_v=np.diff(vm).tolist(),
        il_cycle_drift_a=np.diff(im).tolist(),
        vout_half_drift_v=dv,
        il_half_drift_a=di,
        steady_converged=not reasons,
        convergence_note="，".join(reasons) or "前后半窗及逐周期均值稳定",
        **_timing(w, fsw_hz, vin_v, vdrive_v),
    )


def steady_metrics(wave, fsw_hz: float, cycles: int = 20) -> dict:
    """Phase-1 interface, retaining the original sample count and mV ripple."""
    w = _clip(wave, fsw_hz, cycles)
    times = w["time"]
    if np.diff(times).max() > (1 + 1e-10) / (20 * fsw_hz):
        raise ValueError("Undersampled waveform: sample gap exceeds 1/20 period")
    voltage = w["v(out)"]
    current = w["i(l1)"] if "i(l1)" in w else w["i(vsense_l)"]
    start, end = float(times[0]), float(times[-1])
    return {
        "window_start_s": start,
        "window_end_s": end,
        "window_cycles": cycles,
        "window_points": len(times),
        "vout_avg_v": float(trapezoid(voltage, times) / (end - start)),
        "vout_ripple_mv": float(np.ptp(voltage) * 1000),
        "il_avg_a": float(trapezoid(current, times) / (end - start)),
        "il_ripple_a": float(np.ptp(current)),
        "is_ccm": bool(current.min() > 0),
    }
