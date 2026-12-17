"""End-to-end Buck and real ngspice RAW format checks."""

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from powerpilot.analysis.waveform import read_raw, steady_metrics
from powerpilot.demo import ROOT
from powerpilot.simulation.ngspice_runner import _executable


def test_demo_buck():
    cli = Path(sys.executable).with_name("powerpilot.exe")
    result = subprocess.run([cli, "demo-buck"], check=True, stdout=subprocess.PIPE, text=True)
    html = Path(result.stdout.splitlines()[-1])
    out = html.parent
    assert out.parent == ROOT / "runs/phase1_buck"
    for name in ("stdout.log", "stderr.log", "buck_minimal.cir", "buck_minimal.raw"):
        assert (out / name).is_file()
    page = html.read_text(encoding="utf-8")
    assert "Plotly.newPlot" in page and "<script src=" not in page
    assert all(name in page for name in ("V(out)", "I(L1)", "V(sw)"))
    m = json.loads((out / "metrics.json").read_text(encoding="utf-8"))
    assert m["inputs"]["fsw_hz"] == 200_000
    assert m["window_cycles"] == 20
    assert m["window_start_s"] == pytest.approx(1.9e-3)
    assert m["window_end_s"] == pytest.approx(2e-3)
    assert m["vout_avg_v"] == pytest.approx(5, abs=0.1)
    assert m["il_avg_a"] == pytest.approx(3, abs=0.1)
    assert 0 < m["vout_ripple_mv"] <= 50
    assert 0.75 <= m["il_ripple_a"] <= 1.05
    assert m["is_ccm"] is True
    wave = read_raw(out / "buck_minimal.raw")
    sw = wave["v(sw)"][wave["time"] >= m["window_start_s"]]
    assert sw.min() < 0.1 and sw.max() > 11.9
    assert np.count_nonzero(np.diff(sw > 6)) == 40


def test_real_raw_formats(tmp_path):
    rc = (ROOT / "examples/smoke_test/rc_smoke.cir").read_text(encoding="ascii")
    control = """.control
run
set filetype=ascii
write a.raw
set filetype=binary
write b.raw
quit
.endc
.end
"""
    (tmp_path / "formats.cir").write_text(rc.replace(".end\n", control), encoding="ascii")
    subprocess.run([_executable(), "-b", "-n", "formats.cir"], cwd=tmp_path, check=True, timeout=30)
    a, b = tmp_path / "a.raw", tmp_path / "b.raw"
    assert b"Values:" in a.read_bytes() and b"Binary:" in b.read_bytes()
    ascii_wave, binary_wave = read_raw(a), read_raw(b)
    for name in ("time", "v(out)"):
        np.testing.assert_allclose(ascii_wave[name], binary_wave[name], rtol=1e-12)
    b.write_bytes(b.read_bytes()[:-8])
    with pytest.raises(ValueError):
        read_raw(b)


def test_interpolated_start_and_time_weighted_mean():
    t = np.r_[0, np.linspace(0.04, 1.02, 60), np.linspace(1.021, 1.03, 20)]
    m = steady_metrics({"time": t, "v(out)": t, "i(l1)": t - 0.1}, 1, cycles=1)
    assert m["vout_avg_v"] == pytest.approx(0.53)
    assert m["vout_ripple_mv"] == pytest.approx(1000)
    assert m["is_ccm"] is False


def test_bad_windows():
    with pytest.raises(ValueError, match="too short"):
        steady_metrics({"time": np.array([0, 50e-6])}, 200_000)
    with pytest.raises(ValueError, match="Undersampled"):
        steady_metrics({"time": np.array([0, 200e-6])}, 200_000)
