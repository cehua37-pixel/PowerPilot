"""Read one real SPICE transient and measure the last complete periods."""

import re
from pathlib import Path

import numpy as np
from scipy.integrate import trapezoid


def read_raw(path: Path) -> dict[str, np.ndarray]:
    raw = path.read_bytes()
    ltspice = raw.startswith(b"T\x00i\x00")
    if ltspice:
        prefix, separator, body = raw.partition("Binary:\n".encode("utf-16le"))
        if not separator:
            prefix, separator, body = raw.partition("Binary:\r\n".encode("utf-16le"))
        if not separator:
            raise ValueError(f"{path}: missing LTspice binary data marker")
        text = prefix.decode("utf-16le")
        binary = True
    else:
        marker = re.search(rb"^(Values|Binary):\r?\n", raw, re.MULTILINE)
        if not marker:
            raise ValueError(f"{path}: missing RAW data marker")
        text = raw[: marker.start()].decode("ascii")
        body = raw[marker.end() :]
        binary = marker[1] == b"Binary"
    header, variables = text.replace("\r\n", "\n").split("Variables:\n")
    fields = dict(line.split(":", 1) for line in header.splitlines())
    flags = set(fields["Flags"].lower().split())
    allowed = {"real", "forward", "nocompression", "double"} if ltspice else {"real"}
    if "real" not in flags or flags - allowed or fields["Plotname"].strip() != "Transient Analysis":
        raise ValueError(f"{path}: expected a real transient analysis")
    n, width = int(fields["No. Points"]), int(fields["No. Variables"])
    columns = [line.split() for line in variables.splitlines()]
    if any(len(col) < 3 or int(col[0]) != i for i, col in enumerate(columns)):
        raise ValueError(f"{path}: invalid RAW variable table")
    names = [col[1].lower() for col in columns]
    if n < 2 or width < 1 or len(names) != width or len(set(names)) != width or names[0] != "time":
        raise ValueError(f"{path}: invalid point or variable count")
    if ltspice:
        if "nocompression" not in flags:
            raise ValueError(f"{path}: expected a single uncompressed LTspice transient")
        # LTspice stores the independent variable as double and traces as singles.
        dtype = np.dtype(
            [("time", "<f8"), ("traces", "<f8" if "double" in flags else "<f4", (width - 1,))]
        )
        rows = np.frombuffer(body, dtype=dtype).reshape(n)
        # With a nonzero .tran Tstart, LTspice stores relative times plus Offset.
        time = rows["time"] + float(fields.get("Offset", "0"))
        wave = dict(zip(names, [time, *rows["traces"].T], strict=True))
    elif binary:
        values = np.frombuffer(body, dtype="<f8").reshape(n, width)
        wave = dict(zip(names, values.T, strict=True))
    else:
        # A torn last number can still parse as a float with the wrong exponent.
        if not body.endswith(b"\n"):
            raise ValueError(f"{path}: incomplete ASCII RAW record")
        rows = np.asarray(body.split(), dtype=float).reshape(n, width + 1)
        if not np.array_equal(rows[:, 0], np.arange(n)):
            raise ValueError(f"{path}: invalid ASCII sample indices")
        wave = dict(zip(names, rows[:, 1:].T, strict=True))
    if not all(np.isfinite(v).all() for v in wave.values()) or np.any(np.diff(wave["time"]) <= 0):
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
