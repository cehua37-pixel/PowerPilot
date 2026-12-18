"""Real simulator integration tests for the portable model library and run archives."""

import json
import re
import subprocess
from decimal import Decimal
from pathlib import Path
from tempfile import mkdtemp

import numpy as np
import pytest
from pydantic import ValidationError
from scipy.integrate import trapezoid

from powerpilot.analysis.waveform import read_raw
from powerpilot.simulation import (
    SimErrorCode,
    SimulationResult,
    run_ltspice_checked,
    run_ngspice_checked,
)

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "models/powerpilot_models.lib"
BOTH = pytest.mark.parametrize("run", [run_ngspice_checked, run_ltspice_checked])

BENCH = """* PowerPilot device bench
.include "powerpilot_models.lib"
Vbus bus 0 5
Vsense_l bus lin 0
XL lin out pp_inductor L=10u DCR=50m
Vsense_cout out c 0
XC c 0 pp_capacitor C=10u ESR=10m
Rload out 0 5
Iload out 0 PULSE(0 0.5 10u 20n 20n 40u 80u)
Itest diode 0 1
Xdiode diode 0 0 pp_mosfet_sw VF=0.8
Vcmd drive 0 PULSE(0 5 1u 5n 5n 2u 50u)
Vsense_gate drive gate 0
Rpull bus drain 5
Xgate drain gate 0 pp_mosfet_sw QG=15n RON=25m
Xpwm h l pp_pwm_softstart DUTY_TARGET=0.4 T_SS=10u TD_HL=40n TD_LH=60n
.save V(out) I(Vsense_l) I(Vsense_cout) V(diode) V(drain) I(Vsense_gate) V(h) V(l)
.tran 2n 25u 0 2n
.end
"""

SWITCHING = """* PowerPilot loaded switching bench
.include powerpilot_models.lib
Vbus bus 0 12
Vsense_in bus vin 0
Vsense_hs vin d 0
Xhs d gate sw pp_mosfet_sw
Vsense_ls sw ls 0
Xls ls l 0 pp_mosfet_sw
Xpwm h l pp_pwm_softstart DUTY_TARGET=0.42 T_SS=10u TD_HL=40n TD_LH=60n
Eshift gate sw h 0 1
Vsense_l sw lin 0
XL lin out pp_inductor
Vsense_cout out c 0
XC c 0 pp_capacitor
Vsense_load out load 0
Rload load 0 1.66667
.save V(out) V(sw) V(h) V(l) I(Vsense_in) I(Vsense_hs) I(Vsense_ls) I(Vsense_l) I(Vsense_cout) I(Vsense_load)
.tran 2n 25u 0 2n
.end
"""


@pytest.fixture
def out():
    runs = ROOT / "runs"
    runs.mkdir(exist_ok=True)
    return Path(mkdtemp(prefix="sim_", dir=runs))


def write_deck(tmp_path, text):
    deck = tmp_path / "test.cir"
    deck.write_text(text, encoding="ascii")
    return deck


def check_archive(out, result, code=SimErrorCode.OK):
    assert result.error_code == code, result
    assert result.netlist.is_file() and (out / "test.cir").is_file()
    assert result.stdout_log.is_file() and result.stderr_log.is_file()
    assert SimulationResult.model_validate_json((out / "metrics.json").read_bytes()) == result
    if result.ok:
        assert result.returncode == 0 and result.points >= 2
        assert result.waveform.is_file()
        if result.simulator_log:
            assert "Total elapsed time:" in result.simulator_log.read_text(encoding="utf-8")
    else:
        assert result.diagnostic


def test_manifest_matches_library():
    manifest = json.loads(
        LIB.with_name("manifest.json").read_text(encoding="ascii"), parse_float=Decimal
    )
    library = LIB.read_text(encoding="ascii")
    assert "v" + manifest["version"] == "v1.0.0" and "v1.0.0" in library
    assert manifest["license"] == "MIT" and "MIT" in library
    assert not re.search(r"(?i)\.control|wrdata|plotwinsize|vfwd|vh\s*=\s*-", library)
    declarations = re.findall(r"(?im)^\.subckt (.*)", library.replace("\n+", ""))
    assert len(declarations) == len(manifest["subcircuits"]) == 4
    scale = {"p": -12, "n": -9, "u": -6, "m": -3, "k": 3, "Meg": 6, "": 0}
    for line in declarations:
        pins, params = line.split("params:")
        name, *ports = pins.split()
        spec = manifest["subcircuits"][name]
        assert ports == spec["ports"] and spec["limitations"]
        defaults = dict(token.split("=") for token in params.split())
        assert defaults.keys() == spec["parameters"].keys()
        for key, token in defaults.items():
            value, suffix = re.fullmatch(r"([\d.e]+)([a-zA-Z]*)", token).groups()
            param = spec["parameters"][key]
            assert param["unit"] and param["default"] == Decimal(value).scaleb(scale[suffix])


def crossings(t, signal):
    i = np.flatnonzero(np.diff(signal > 2.5))
    return t[i] + (t[i + 1] - t[i]) * (2.5 - signal[i]) / (signal[i + 1] - signal[i])


@BOTH
def test_device_bench(tmp_path, out, run):
    result = run(write_deck(tmp_path, BENCH), out, expected_stop_s=25e-6)
    check_archive(out, result)
    assert (out / "_models" / LIB.name).read_bytes() == LIB.read_bytes()
    assert "plotwinsize" not in (out / "test.cir").read_text()
    if result.simulator_log:
        assert ".options plotwinsize=0" in result.netlist.read_text()
    w = read_raw(result.waveform)
    t = w["time"]
    assert t[-1] == pytest.approx(25e-6)
    assert w["v(out)"][0] == pytest.approx(5 * 5 / 5.05, abs=0.002)
    assert np.interp(10.5e-6, t, w["i(vsense_cout)"]) == pytest.approx(-0.493, abs=0.002)
    assert w["i(vsense_l)"][-1] == pytest.approx(1.404, abs=0.003)
    # 1 A from source to drain: VF + 20 mOhm, plus simulator winding resistance.
    np.testing.assert_allclose(-w["v(diode)"], 0.82, atol=0.002)
    assert np.interp(2e-6, t, w["v(drain)"]) == pytest.approx(0.025, abs=0.002)
    charge = t < 2e-6
    assert trapezoid(w["i(vsense_gate)"][charge], t[charge]) == pytest.approx(
        15e-9, rel=0.005, abs=0
    )
    high, low = w["v(h)"], w["v(l)"]
    assert high[0] == 0 and low[0] == 5
    assert not np.any((high > 2.5) & (low > 2.5))
    h, l = crossings(t, high), crossings(t, low)
    assert len(h) == len(l) == 10
    widths = h[1::2] - h[::2]
    assert 0 < widths[0] < widths[1] < widths[2]
    np.testing.assert_allclose(widths[2:], 2e-6, atol=1e-9)
    np.testing.assert_allclose(np.diff(h[4::2]), 5e-6, atol=1e-9)
    np.testing.assert_allclose(l[5::2] - h[5::2], 40e-9, atol=1e-9)
    np.testing.assert_allclose(h[4::2] - l[4::2], 60e-9, atol=1e-9)


@BOTH
def test_loaded_switching_startup(tmp_path, out, run):
    result = run(write_deck(tmp_path, SWITCHING), out)
    check_archive(out, result)
    assert result.t_end_s == pytest.approx(25e-6)
    wave = read_raw(result.waveform)
    assert 1.2 < wave["v(out)"][-1] < 1.3
    assert wave["v(sw)"].min() < 0 and wave["v(sw)"].max() > 11
    current = {k: wave[f"i(vsense_{k})"] for k in ("in", "l", "hs", "ls", "cout", "load")}
    np.testing.assert_allclose(current["in"], current["hs"], atol=1e-5)
    np.testing.assert_allclose(current["cout"] + current["load"], current["l"], atol=1e-5)
    np.testing.assert_allclose(current["hs"] - current["ls"], current["l"], atol=1e-5)


@BOTH
def test_nested_sections_search_paths_and_cycles(tmp_path, out, run):
    external = tmp_path / "external"
    external.mkdir()
    (external / "parts library.lib").write_text(
        ".lib fast\n.inc 'inner.lib'\n.endl fast\n", encoding="ascii"
    )
    (external / "inner.lib").write_text(
        '.include "parts library.lib"\nR1 a 0 1k\n', encoding="ascii"
    )
    (tmp_path / "inner.lib").write_text("R2 a 0 1k\n", encoding="ascii")
    deck = write_deck(
        tmp_path,
        """Plain SPICE title
* .include absent.lib
  .LIB "parts library.lib" fast
.include inner.lib
V1 a 0 1
.tran 1n 1u
.save V(a)
.end
""",
    )
    original = deck.read_bytes()
    result = run(deck, out, search_paths=[external])
    check_archive(out, result)
    assert original == deck.read_bytes()
    assert len(list((out / "_models").iterdir())) == 3
    assert '.LIB "_models/parts library.lib" fast' in (out / deck.name).read_text()
    assert result.expected_stop_s == pytest.approx(1e-6)


@BOTH
@pytest.mark.parametrize(
    "device,code",
    [
        ('.include "absent.lib"', SimErrorCode.MISSING_MODEL),
        ('.lib "absent.lib" fast', SimErrorCode.MISSING_MODEL),
        ("Xbad a 0 missing_subckt", SimErrorCode.MISSING_MODEL),
        ("D1 a 0 missing_diode", SimErrorCode.MISSING_MODEL),
        ("Rbad a", SimErrorCode.NETLIST_SYNTAX_ERROR),
        ("Vshort a 0 2", SimErrorCode.CONVERGENCE_FAILURE),
    ],
)
def test_real_failures(tmp_path, out, run, device, code):
    deck = write_deck(tmp_path, f"* fault\nV1 a 0 1\nR1 a 0 1k\n{device}\n.tran 1n 1u\n.end\n")
    result = run(deck, out)
    check_archive(out, result, code)
    assert result.returncode is not None
    if "absent.lib" in device:
        assert "absent.lib" in result.diagnostic and "absent.lib" in result.stderr_log.read_text()
    if device == "Rbad a" and run == run_ngspice_checked:
        assert result.returncode == 0 and result.waveform.is_file()


@BOTH
def test_short_transient(tmp_path, out, run):
    deck = write_deck(tmp_path, "* short\nV1 a 0 1\nR1 a 0 1k\n.tran 1n 1u\n.end\n")
    result = run(deck, out, expected_stop_s=2e-6)
    check_archive(out, result, SimErrorCode.INCOMPLETE_TRANSIENT)
    assert result.returncode == 0 and result.t_end_s == pytest.approx(1e-6)


@pytest.mark.parametrize(
    "stop,expected,code",
    [
        ("{duration}", None, SimErrorCode.OK),
        ("{duration*2}", None, SimErrorCode.SIMULATOR_RUNTIME_ERROR),
        ("{duration*2}", 2e-6, SimErrorCode.OK),
    ],
)
def test_parameterized_stop(tmp_path, out, stop, expected, code):
    deck = write_deck(
        tmp_path, f"* timing\n.param duration=1u\nV1 a 0 1\nR1 a 0 1k\n.tran 1n {stop}\n.end\n"
    )
    result = run_ngspice_checked(deck, out, expected_stop_s=expected)
    check_archive(out, result, code)
    assert result.returncode == 0
    if result.ok:
        assert result.t_end_s == pytest.approx(expected or 1e-6)
    else:
        assert "expected_stop_s" in result.diagnostic


def test_timeout(tmp_path, out):
    result = run_ngspice_checked(write_deck(tmp_path, SWITCHING), out, timeout=1e-6)
    check_archive(out, result, SimErrorCode.TIMEOUT)


def test_missing_executable_and_strict_result(tmp_path, out, monkeypatch):
    monkeypatch.setenv("PATH", "")
    monkeypatch.setenv("POWERPILOT_NGSPICE_EXE", str(tmp_path / "not-installed"))
    result = run_ngspice_checked(write_deck(tmp_path, BENCH), out)
    check_archive(out, result, SimErrorCode.EXECUTABLE_NOT_FOUND)
    for invalid in ({"elapsed_s": float("nan")}, {"other": True}):
        with pytest.raises(ValidationError):
            SimulationResult.model_validate(result.model_dump() | invalid)


def test_non_transient_raw(tmp_path, out):
    deck = write_deck(tmp_path, "* wrong plot\nV1 a 0 1\nR1 a 0 1k\n.op\n.end\n")
    result = run_ngspice_checked(deck, out)
    check_archive(out, result, SimErrorCode.EMPTY_OR_CORRUPT_RAW)
    assert result.returncode == 0 and result.waveform.is_file()


@pytest.mark.parametrize(
    "run,fault,code",
    [
        (run_ngspice_checked, "truncate", SimErrorCode.EMPTY_OR_CORRUPT_RAW),
        (run_ltspice_checked, "truncate", SimErrorCode.EMPTY_OR_CORRUPT_RAW),
        (run_ltspice_checked, "unfinished", SimErrorCode.SIMULATOR_RUNTIME_ERROR),
        (run_ltspice_checked, "fatal", SimErrorCode.SIMULATOR_RUNTIME_ERROR),
    ],
)
def test_damaged_artifacts_after_success(tmp_path, out, monkeypatch, run, fault, code):
    execute = subprocess.run

    def damage(command, **kwargs):
        proc = execute(command, **kwargs)
        entry = out / command[-1]
        if fault == "truncate":
            raw = entry.with_suffix(".raw")
            raw.write_bytes(raw.read_bytes()[:-16])
        else:
            log = entry.with_suffix(".log")
            text = log.read_text(encoding="utf-8")
            if fault == "unfinished":
                text = text.split("Total elapsed time:")[0]
            else:
                text += "\nFatal Error: aborted\n"
            log.write_text(text, encoding="utf-8")
        return proc

    monkeypatch.setattr(subprocess, "run", damage)
    deck = write_deck(tmp_path, "* RC\nV1 a 0 1\nR1 a 0 1k\n.tran 1n 1u\n.end\n")
    result = run(deck, out)
    check_archive(out, result, code)
    assert result.returncode == 0
