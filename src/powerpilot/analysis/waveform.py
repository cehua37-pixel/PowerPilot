"""Read one real ngspice transient and measure the last complete periods."""

import re
from pathlib import Path

import numpy as np
from scipy.integrate import trapezoid


def read_raw(path: Path) -> dict[str, np.ndarray]:
    raw = path.read_bytes()
    marker = re.search(rb"^(Values|Binary):\r?\n", raw, re.MULTILINE)
    if not marker:
        raise ValueError(f"{path}: missing RAW data marker")
    header, variables = (
        raw[: marker.start()].decode("ascii").replace("\r\n", "\n").split("Variables:\n")
    )
    fields = dict(line.split(":", 1) for line in header.splitlines())
    if fields["Flags"].strip() != "real" or fields["Plotname"].strip() != "Transient Analysis":
        raise ValueError(f"{path}: expected a real transient analysis")
    n, width = int(fields["No. Points"]), int(fields["No. Variables"])
    names = [line.split()[1].lower() for line in variables.splitlines()]
    if n < 2 or len(names) != width or len(set(names)) != width:
        raise ValueError(f"{path}: invalid point or variable count")
    body = raw[marker.end() :]
    if marker[1] == b"Binary":
        values = np.frombuffer(body, dtype="<f8").reshape(n, width)
    else:
        rows = np.asarray(body.split(), dtype=float).reshape(n, width + 1)
        if not np.array_equal(rows[:, 0], np.arange(n)):
            raise ValueError(f"{path}: invalid ASCII sample indices")
        values = rows[:, 1:]
    wave = dict(zip(names, values.T, strict=True))
    if not np.isfinite(values).all() or np.any(np.diff(wave["time"]) <= 0):
        raise ValueError(f"{path}: non-finite values or non-increasing time")
    return wave


def steady_metrics(wave, fsw_hz: float, cycles: int = 20) -> dict:
    t = wave["time"]
    if fsw_hz <= 0 or cycles <= 0 or len(t) < 2:
        raise ValueError("Expected positive frequency, cycle count and at least two samples")
    end = float(t[-1])
    start = end - cycles / fsw_hz
    if start < t[0]:
        raise ValueError(f"Transient too short for {cycles} complete periods")
    first = np.searchsorted(t, start, side="right")
    times = np.r_[start, t[first:]]
    if np.diff(times).max() > 1 / (20 * fsw_hz):
        raise ValueError("Undersampled waveform: sample gap exceeds 1/20 period")

    def window(name):
        signal = wave[name]
        return np.r_[np.interp(start, t, signal), signal[first:]]

    voltage, current = window("v(out)"), window("i(l1)")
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
