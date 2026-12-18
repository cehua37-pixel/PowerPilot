"""Phase-3 waveform analysis, with new SPICE runs and known analytic limits."""

import json
from pathlib import Path
from tempfile import mkdtemp

import numpy as np
import pytest
from scipy.integrate import cumulative_trapezoid, trapezoid

from powerpilot.analysis.attribution import analyze_ripple, classify_conduction
from powerpilot.analysis.metrics import (
    BuckMetrics,
    analyze_buck,
    analyze_stress,
    compute_efficiency,
)
from powerpilot.analysis.waveform import extract_steady_window, read_raw, read_raw_metadata
from powerpilot.design import design_buck
from powerpilot.simulation import run_ltspice_checked, run_ngspice_checked
from powerpilot.simulation.netlist_builder import (
    build_ideal_buck_netlist,
    build_parasitic_buck_netlist,
)

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def design():
    return design_buck()


def simulate(design, bundle, run=run_ngspice_checked, binary=False):
    runs = ROOT / "runs"
    runs.mkdir(exist_ok=True)
    out = Path(mkdtemp(dir=runs, prefix="analysis_"))
    deck = bundle.write(out / "core.cir")
    if binary:
        deck = out / "binary.cir"
        deck.write_text(
            """* ngspice binary wrapper
.control
set filetype=binary
run
write binary.raw all
quit
.endc
.include "core.cir"
.end
""",
            encoding="ascii",
        )
    result = run(deck, out / "sim", expected_stop_s=bundle.expected_stop_s, timeout=90)
    assert result.ok, result
    raw = result.waveform
    wave = read_raw(raw)
    meta = read_raw_metadata(raw)
    assert meta["n_points"] == len(wave["time"])
    assert meta["plotname"] == "Transient Analysis" and "real" in meta["flags"]
    assert len(meta["variables"]) == 13 and meta["variables"] == list(wave)
    assert all(y.dtype == np.float64 for y in wave.values())
    m = analyze_buck(wave, design, bundle)
    assert m.steady.steady_converged, m.steady.convergence_note
    (out / "sim/bundle.json").write_text(bundle.model_dump_json(indent=2), encoding="utf-8")
    payload = m.model_dump_json(indent=2)
    assert BuckMetrics.model_validate_json(payload).model_dump() == m.model_dump()
    json.dumps(m.model_dump(), allow_nan=False)
    (out / "sim/analysis.json").write_text(payload, encoding="utf-8")
    return wave, m, meta


@pytest.fixture(scope="module")
def nominal(design):
    return simulate(design, build_parasitic_buck_netlist(design))


def test_real_raw_formats(nominal, design):
    wave, m, meta = nominal
    assert meta["simulator_format"] == "ngspice_ascii"
    b = build_parasitic_buck_netlist(design)
    binary, _, header = simulate(design, b, binary=True)
    assert header["simulator_format"] == "ngspice_binary"
    for name, y in wave.items():
        np.testing.assert_allclose(binary[name], y, rtol=1e-12, atol=1e-13)
    lt, other, header = simulate(design, b, run_ltspice_checked)
    assert header["simulator_format"] == "ltspice_binary"
    assert lt.keys() == wave.keys()
    assert lt["time"][0] == pytest.approx(b.params_snapshot.save_start_s)
    assert other.steady.vout_avg_v == pytest.approx(m.steady.vout_avg_v, abs=0.01)
    assert other.steady.il_ripple_pp_a == pytest.approx(m.steady.il_ripple_pp_a, rel=0.01)
    # LTspice Llead adds its default 1 mOhm, recovered independently by the fit.
    assert other.ripple.esr_est_ohm == pytest.approx(0.003, abs=5e-5)
    assert other.power.efficiency_sim == pytest.approx(m.power.efficiency_sim, abs=0.003)


@pytest.mark.parametrize(
    "wide,bom,eol,kind",
    [
        (True, True, "\r\n", "double"),
        (True, False, "\n", "double"),
        (True, True, "\n", "mixed"),
        (True, False, "\r\n", "mixed"),
        (True, True, "\r\n", "ascii"),
        (False, False, "\r\n", "ascii"),
    ],
)
def test_lt_encodings(tmp_path, wide, bom, eol, kind):
    header = f"""Title: test
Plotname: Transient Analysis
Flags: real forward nocompression {"double" if kind == "double" else ""}
No. Variables: 3
No. Points: 3
Offset: 0.5
Command: LTspice
Variables:
0 time time
1 V(Out) voltage
2 I(Vsense_L) device_current
{"Values" if kind == "ascii" else "Binary"}:
"""
    encoding = "utf-16le" if wide else "ascii"
    prefix = (b"\xff\xfe" if bom else b"") + header.replace("\n", eol).encode(encoding)
    if kind == "ascii":
        data = "0 0 5 1\n1 0.25 6 2\n2 0.5 7 3\n".replace("\n", eol).encode(encoding)
    else:
        dtype = "<f8,<f8,<f8" if kind == "double" else "<f8,<f4,<f4"
        data = np.array([(0.0, 5.0, 1.0), (0.25, 6.0, 2.0), (0.5, 7.0, 3.0)], dtype=dtype).tobytes()
    path = tmp_path / "lt.raw"
    path.write_bytes(prefix + data)
    w = read_raw(path)
    assert all(x.dtype == np.float64 for x in w.values())
    np.testing.assert_equal(w["time"], [0.5, 0.75, 1.0])
    np.testing.assert_equal(w["v(out)"], [5, 6, 7])
    np.testing.assert_equal(w["i(vsense_l)"], [1, 2, 3])
    assert read_raw_metadata(path)["offset_s"] == 0.5
    path.write_bytes(prefix + data[:-2])
    with pytest.raises(ValueError):
        read_raw(path)


@pytest.mark.parametrize("timestamp", [0, -1, np.inf, np.nan])
def test_invalid_lt_time(tmp_path, timestamp):
    path = tmp_path / "invalid.raw"
    head = """Title: invalid
Plotname: Transient Analysis
Flags: real forward nocompression
No. Variables: 2
No. Points: 2
Variables:
0 time time
1 V(out) voltage
Binary:
"""
    path.write_bytes(
        head.encode("utf-16le")
        + np.array([(0.0, 1.0), (timestamp, 2.0)], dtype="<f8,<f4").tobytes()
    )
    with pytest.raises(ValueError, match="time|finite"):
        read_raw(path)


def test_interpolated_cycles_and_drift():
    t = np.linspace(0.001, 21.013, 1804)
    w = {"time": t, "v(out)": 5 + 0.01 * t, "i(l1)": np.ones_like(t)}
    win = extract_steady_window(w, 1)
    assert not win.steady_converged and not win.undersampled
    assert win.window_start_s == pytest.approx(1.013)
    np.testing.assert_allclose(win.wave["time"][win.boundaries], 1.013 + np.arange(21))
    assert win.vout_half_drift_v == pytest.approx(0.1)
    assert win.vout_ripple_pp_v == pytest.approx(0.2)
    assert win.vout_ripple_cycle_worst_v == pytest.approx(0.01)
    assert win.shoot_through_detected is None
    assert extract_steady_window({k: y[::10] for k, y in w.items()}, 1).undersampled
    with pytest.raises(ValueError, match="too short"):
        extract_steady_window(w, 1, 22)


def test_timing_overlap_and_bcm():
    t = np.arange(2001) / 100.0
    phase = np.arange(2001) % 100
    w = {
        "time": t,
        "v(out)": 5 + 0 * t,
        "i(vsense_l)": np.abs(phase - 50) / 50,
        "v(sw)": 12.0 * (phase < 40),
        "v(gate_hs)": 5.0 * (phase < 40),
        "v(gate_ls)": 5.0 * (phase >= 39),
    }
    s = extract_steady_window(w, 1, vin_v=12)
    assert s.shoot_through_detected and s.dead_time_hl_measured_s == pytest.approx(-0.01)
    assert s.fsw_measured_hz == pytest.approx(1)
    assert classify_conduction(s).conduction_mode == "BCM"


def test_nonuniform_projection_and_fallback():
    # Cluster samples in one part of each cycle. v = R*i + q/C exactly.
    phase = np.linspace(0, 1, 301) ** 2
    t = np.unique(np.concatenate([phase + k for k in range(20)]))
    current = np.sin(2 * np.pi * t)
    charge = cumulative_trapezoid(current, t, initial=0)
    w = {"time": t, "v(out)": 5 + 0.1 * current + 0.6 * charge, "i(l1)": current + 3}
    r = analyze_ripple(extract_steady_window(w, 1))
    assert r.current_source == "i(vsense_l)"
    assert r.ripple_dominant_cause == "mixed_esr_capacitive"
    assert r.esr_est_ohm == pytest.approx(0.1, abs=1e-5)
    assert r.c_eff_est_f == pytest.approx(1 / 0.6, rel=1e-4)
    assert r.r_squared > 0.9999


@pytest.mark.parametrize(
    "cap,esr,expected", [(100e-6, 0.1, "esr_dominant"), (10e-6, 0.002, "capacitive_dominant")]
)
def test_real_rc_attribution(design, cap, esr, expected):
    # Inject the effective bank values only. The estimator receives just the wave.
    bank = design.output_capacitor.model_copy(
        update={"c_eff_total_f": cap, "esr_eff_total_ohm": esr}
    )
    altered = design.model_copy(update={"output_capacitor": bank})
    _, m, _ = simulate(altered, build_parasitic_buck_netlist(altered))
    r = m.ripple
    assert r.ripple_dominant_cause == expected
    assert r.esr_est_ohm == pytest.approx(esr, rel=0.02)
    assert r.c_eff_est_f == pytest.approx(cap, rel=0.1 if esr == 0.1 else 0.02)
    assert r.r_squared > 0.99
    assert (r.esr_energy_ratio > 0.5) == (esr == 0.1)
    assert (r.esr_dominance_ratio > 0.5) == (esr == 0.1)
    assert m.stress.stress_flags["vout_ripple_v"] == "FAIL"


def test_real_esl_residual(design):
    _, m, _ = simulate(design, build_parasitic_buck_netlist(design, esl_out_h=50e-9))
    assert m.ripple.ripple_dominant_cause == "esl_or_switching_spike"
    assert m.ripple.v_ripple_residual_pp_v > 0.025
    assert m.ripple.r_squared < 0.5
    assert m.switch_node.sw_ringing_detected
    assert 80e6 < m.switch_node.sw_ringing_frequency_hz < 140e6
    assert m.switch_node.sw_overshoot_v > 1 and m.switch_node.sw_undershoot_v > 0


def test_correlated_power_requires_instantaneous_products(nominal, design):
    wave, _, _ = nominal
    # Correlate input voltage and current while leaving the bus trace unchanged.
    varied = wave | {"v(vin)": 12.0 + 0.1 * wave["i(vsense_in)"]}
    win = extract_steady_window(varied, 2e5)
    result = compute_efficiency(win, build_parasitic_buck_netlist(design), 0.9)
    t, v, i = (win.wave[key] for key in ("time", "v(vin)", "i(vsense_in)"))
    assert result.p_in_avg_w == pytest.approx(trapezoid(v * i, t) / (t[-1] - t[0]))
    assert abs(result.p_in_avg_w - win.mean(v) * win.mean(i)) > 0.01


def test_ccm_timing_and_power(nominal, design):
    wave, m, _ = nominal
    assert m.conduction.conduction_mode == "CCM" and not m.conduction.zero_crossing_detected
    s = m.steady
    assert len(s.vout_cycle_means_v) == 20 and s.window_end_s - s.window_start_s == pytest.approx(
        100e-6
    )
    assert abs(s.fsw_error_pct) < 0.01
    assert s.duty_effective == pytest.approx(0.42366, abs=0.0001)
    assert not s.shoot_through_detected
    assert s.dead_time_hl_measured_s == pytest.approx(50e-9, abs=1e-10)
    assert s.dead_time_lh_measured_s == pytest.approx(50e-9, abs=1e-10)
    assert m.power.efficiency_spec_status == "PASS_MODELED_POWER_STAGE_ONLY"
    assert not m.power.can_claim_hardware_efficiency_pass
    assert m.power.efficiency_sim == pytest.approx(0.9778, abs=0.001)
    assert m.power.p_loss_sim_w == pytest.approx(0.338, abs=0.005)
    assert m.stress.stress_flags["sw_overshoot"] == "WARN"
    assert m.stress.cin.i_rms_a == pytest.approx(0.429, abs=0.005)
    assert m.stress.cout.i_rms_a == pytest.approx(0.263, abs=0.005)
    assert m.stress.high_side.vds_peak_v == pytest.approx(15.898, abs=0.05)
    assert m.stress.low_side.id_rms_a == pytest.approx(2.277, abs=0.01)
    b = build_parasitic_buck_netlist(design)
    win = extract_steady_window(wave, 2e5)
    assert compute_efficiency(win, b, 0.99).efficiency_spec_status == "FAIL"
    drifting = wave | {"v(out)": wave["v(out)"] + 1000 * wave["time"]}
    invalid = compute_efficiency(extract_steady_window(drifting, 2e5), b, 0.90)
    assert invalid.efficiency_spec_status == "EVIDENCE_INSUFFICIENT"


@pytest.mark.parametrize("forced,mode", [(True, "FCCM_REVERSE"), (False, "DCM")])
def test_real_light_load(design, forced, mode):
    _, m, _ = simulate(
        design, build_parasitic_buck_netlist(design, iout_a=0.3, synchronous_forced_pwm=forced)
    )
    assert m.conduction.conduction_mode == mode
    assert abs(m.steady.fsw_error_pct) < 0.05
    assert "il_ripple_ratio" not in m.stress.stress_flags
    if forced:
        assert m.conduction.reverse_current_peak_a > 0.1
    else:
        assert m.conduction.zero_dwell_ratio > 0.1
        assert m.conduction.floating_sw_ratio > 0.03
        assert m.steady.dead_time_hl_measured_s is None


def test_ideal_efficiency_boundary(design):
    _, m, _ = simulate(design, build_ideal_buck_netlist(design))
    assert m.power.efficiency_spec_status == "NOT_APPLICABLE_IDEAL_MODEL"
    assert not m.power.can_claim_hardware_efficiency_pass


def test_actual_high_line_derating(design):
    b = build_parasitic_buck_netlist(design, vin_v=16)
    assert b.params_snapshot.l_sw_par_h == 5e-9
    _, m, _ = simulate(design, b)
    stress = m.stress
    assert stress.overall_status == "FAIL"
    assert stress.stress_flags["hs_vds_v"] == "WARN"
    assert stress.low_side.vds_peak_v == pytest.approx(25.14, abs=0.1)
    assert stress.fail_limits["ls_vds_v"] == 24
    assert stress.stress_flags["ls_vds_v"] == stress.stress_flags["sw_overshoot"] == "FAIL"
    assert stress.stress_flags["il_ripple_ratio"] == "FAIL"
    assert stress.low_side.part_id in stress.overlimit_components


def test_underrated_inductor(nominal, design):
    w, _, _ = nominal
    part = design.inductor.selected.model_copy(update={"i_sat_a": 3.0})
    ind = design.inductor.model_copy(update={"selected": part})
    altered = design.model_copy(update={"inductor": ind})
    stress = analyze_stress(
        extract_steady_window(w, 2e5), altered, build_parasitic_buck_netlist(altered)
    )
    assert stress.stress_flags["inductor_isat_a"] == "FAIL"
    assert part.part_id in stress.overlimit_components
