"""Run the same RC transient in both installed Windows simulators."""

import json
import math
import shutil
import struct
import subprocess
from pathlib import Path
from tempfile import mkdtemp
from time import perf_counter

import pytest

from powerpilot.simulation.ngspice_runner import run_ngspice

ROOT = Path(__file__).resolve().parents[1]
DECK = ROOT / "examples/smoke_test/rc_smoke.cir"


@pytest.fixture
def run_dir():
    runs = ROOT / "runs"
    runs.mkdir(exist_ok=True)
    return Path(mkdtemp(prefix="rc_", dir=runs))


def check_rc(out, simulator, code, elapsed, samples):
    time_s, voltage = samples[-1]
    expected = 12 * (1 - math.exp(-(time_s - 1e-6) / 1e-3))
    metrics = {
        "simulator": simulator,
        "returncode": code,
        "elapsed_s": elapsed,
        "points": len(samples),
        "end_s": time_s,
        "vout_V": voltage,
        "expected_V": expected,
    }
    (out / "metrics.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
    assert code == 0
    assert samples[0] == pytest.approx((0, 0))
    assert time_s == pytest.approx(0.01)
    assert voltage == pytest.approx(expected, abs=1e-4)
    assert voltage == pytest.approx(12, abs=1e-3)
    t, v = min(samples, key=lambda point: abs(point[0] - 0.001001))
    assert abs(t - 0.001001) <= 5e-6
    assert v == pytest.approx(12 * (1 - math.exp(-(t - 1e-6) / 1e-3)), abs=0.01)


def test_ngspice_rc(run_dir):
    result = run_ngspice(DECK, run_dir, timeout=30)
    stdout = result.stdout_log.read_text(encoding="utf-8")
    stderr = result.stderr_log.read_text(encoding="utf-8")
    assert not stderr, stderr
    assert "No. of Data Rows" in stdout and "fatal" not in stdout.lower(), stdout
    assert result.waveform.is_file()
    header, body = result.waveform.read_text(encoding="ascii").split("Values:\n")
    assert "1\tv(out)\tvoltage" in header
    lines = body.splitlines()
    samples = [
        (float(a.split()[1]), float(b)) for a, b in zip(lines[::2], lines[1::2], strict=True)
    ]
    check_rc(run_dir, "ngspice", result.returncode, result.elapsed_s, samples)


def test_ltspice_rc(run_dir):
    exe = shutil.which("LTspice.exe")
    if not exe:
        raise FileNotFoundError("LTspice.exe not in PATH")
    shutil.copyfile(DECK, run_dir / DECK.name)
    start = perf_counter()
    with (
        (run_dir / "stdout.log").open("wb") as stdout,
        (run_dir / "stderr.log").open("wb") as stderr,
    ):
        proc = subprocess.run(
            [exe, "-b", DECK.name],
            cwd=run_dir,
            stdout=stdout,
            stderr=stderr,
            timeout=30,
            check=False,
        )
    elapsed = perf_counter() - start
    assert proc.returncode == 0, (run_dir, (run_dir / "stderr.log").read_bytes())
    log_path = run_dir / "rc_smoke.log"
    raw_path = run_dir / "rc_smoke.raw"
    assert log_path.is_file() and raw_path.is_file()
    log = log_path.read_text(encoding="utf-8")
    assert "Total elapsed time:" in log and "fatal" not in log.lower(), log
    header, data = raw_path.read_bytes().split("Binary:\n".encode("utf-16le"), 1)
    assert "1\tV(out)\tvoltage" in header.decode("utf-16le")
    # This two-variable transient stores time as float64 and V(out) as float32.
    samples = list(struct.iter_unpack("<df", data))
    check_rc(run_dir, "LTspice", proc.returncode, elapsed, samples)
