"""Physical comparisons for design-driven open-loop Buck decks."""

import json
import re
from itertools import pairwise
from pathlib import Path
from tempfile import mkdtemp

import numpy as np
import pytest
from pydantic import ValidationError
from scipy.integrate import cumulative_trapezoid, trapezoid

from powerpilot.analysis.waveform import read_raw
from powerpilot.design import design_buck, write_design_report
from powerpilot.design.sizing import _exact_piecewise_rc_ripple_v
from powerpilot.simulation import SimErrorCode, run_ltspice_checked, run_ngspice_checked
from powerpilot.simulation.netlist_builder import (
    SimNetlistBundle,
    build_ideal_buck_netlist,
    build_load_step_netlist,
    build_parasitic_buck_netlist,
    build_soft_start_netlist,
)

ROOT = Path(__file__).resolve().parents[1]
BOTH = pytest.mark.parametrize("run", [run_ngspice_checked, run_ltspice_checked])


@pytest.fixture(scope="module")
def design():
    return design_buck()


def simulate(bundle, run=run_ngspice_checked):
    runs = ROOT / "runs"
    runs.mkdir(exist_ok=True)
    out = Path(mkdtemp(dir=runs, prefix="buck_"))
    source = bundle.write(out / "core.cir")
    result = run(source, out / "sim", expected_stop_s=bundle.expected_stop_s, timeout=90)
    archive = result.waveform.parent
    (archive / "bundle.json").write_text(bundle.model_dump_json(indent=2), encoding="ascii")
    assert result.error_code == SimErrorCode.OK, result
    assert result.waveform.stat().st_size > 0
    wave = read_raw(result.waveform)
    assert wave["time"][-1] == pytest.approx(bundle.expected_stop_s)
    # Nonzero .tran Tstart is absolute in ngspice and stored as Offset by LTspice.
    assert wave["time"][0] == pytest.approx(
        bundle.params_snapshot.save_start_s, abs=bundle.max_step_s
    )
    return archive, wave


def window(wave, fsw):
    end = wave["time"][-1]
    start = end - 20 / fsw
    times = wave["time"]
    assert times[0] <= start
    first = np.searchsorted(times, start, side="right")
    return {name: np.r_[np.interp(start, times, y), y[first:]] for name, y in wave.items()}


def crossings(t, y, level):
    i = np.flatnonzero(np.diff(y > level))
    return t[i] + (t[i + 1] - t[i]) * (level - y[i]) / (y[i + 1] - y[i])


def measure(bundle, run=run_ngspice_checked):
    archive, wave = simulate(bundle, run)
    p = bundle.params_snapshot
    w = window(wave, p.fsw_hz)
    t, v, il = w["time"], w["v(out)"], w["i(vsense_l)"]
    sw = w["v(sw)"]
    length = t[-1] - t[0]

    def mean(y):
        return float(trapezoid(y, t) / length)

    def worst_pp(y):
        edges = np.linspace(t[0], t[-1], 21)
        values = np.interp(edges, t, y)
        return max(
            float(np.ptp(np.r_[values[k], y[(t > a) & (t < b)], values[k + 1]]))
            for k, (a, b) in enumerate(pairwise(edges))
        )

    # The input meter precedes the input bank. External gate drivers are excluded.
    pin = mean(w["v(vin)"] * w["i(vsense_in)"])
    pout = mean(v * w["i(vsense_load)"])
    edges = crossings(t, sw, p.vin_v / 2)
    assert len(edges) == 40
    m = {
        "control_mode": bundle.control_mode,
        "window_cycles": 20,
        "vout_avg_v": mean(v),
        "il_avg_a": mean(il),
        "il_pp_a": float(np.ptp(il)),
        "il_worst_cycle_pp_a": worst_pp(il),
        "vout_pp_v": float(np.ptp(v)),
        "vout_worst_cycle_pp_v": worst_pp(v),
        "pin_w": pin,
        "pout_w": pout,
        "stage_efficiency": pout / pin,
        "duty_effective": float(np.sum(edges[1::2] - edges[::2]) / length),
        "sw_max_v": float(np.max(sw)),
        "sw_min_v": float(np.min(sw)),
    }
    if bundle.model_fidelity == "parasitic":
        h, l = w["v(gate_hs)"], w["v(gate_ls)"]
        assert not np.any((h > p.vdrive_v / 2) & (l > p.vdrive_v / 2))
        he, le = (crossings(t, y, p.vdrive_v / 2) for y in (h, l))
        assert len(he) == len(le) == 40
        hl, lh = le[1::2] - he[1::2], he[::2] - le[::2]
        np.testing.assert_allclose(hl, p.dead_time_hl_s, atol=0.2e-9)
        np.testing.assert_allclose(lh, p.dead_time_lh_s, atol=0.2e-9)
        # Sample the settled portion of each blanking interval, away from commutation.
        m["dead_time_hl_s"] = float(hl.mean())
        m["dead_time_lh_s"] = float(lh.mean())
        for name, falling, gap in (("hl", he[1::2], hl), ("lh", le[::2], lh)):
            clamp = np.interp(falling + 0.8 * gap, t, sw)
            m[f"clamp_{name}_v"] = float(np.median(clamp))
            np.testing.assert_allclose(clamp, -p.vf_ls_v, atol=0.24)
        # Recover ESR from Vout - integral(Ic/C) on the constant-slope charging
        # segment. ESL*di/dt is nearly constant there, absorbed by the intercept.
        ic = w["i(vsense_cout)"]
        vc = cumulative_trapezoid(ic, t, initial=0) / p.cout_f
        phase = (t - t[0]) * p.fsw_hz % 1
        ramp = (phase > 0.05) & (phase < 0.39)
        m["fitted_esr_ohm"] = float(np.polyfit(ic[ramp], (v - vc)[ramp], 1)[0])
        m["esr_pp_v"] = float(np.ptp(ic) * m["fitted_esr_ohm"])
        m["rc_pp_v"] = float(np.ptp(vc + p.esr_out_ohm * ic))
    (archive / "comparison.json").write_text(
        json.dumps(m, indent=2, allow_nan=False), encoding="ascii"
    )
    return m


@pytest.fixture(scope="module")
def ideal(design):
    # ngspice is the L1 reference. LTspice implicitly adds 1 mOhm to each L,
    # including Llead inside each pp_capacitor. No private Rser overrides.
    return measure(build_ideal_buck_netlist(design))


def test_ideal_l1(design, ideal):
    spec = design.spec
    duty = spec.vout_v / spec.vin_nom_v
    il_pp = spec.vout_v * (1 - duty) / (design.inductor.selected.inductance_h * spec.fsw_hz)
    vpp = il_pp / (8 * spec.fsw_hz * design.output_capacitor.c_eff_total_f)
    for key, target in (
        ("vout_avg_v", 5),
        ("il_avg_a", 3),
        ("il_pp_a", il_pp),
        ("il_worst_cycle_pp_a", il_pp),
        ("vout_pp_v", vpp),
        ("vout_worst_cycle_pp_v", vpp),
    ):
        assert abs(ideal[key] / target - 1) < 0.01


@pytest.fixture(scope="module")
def parasitic(design):
    return build_parasitic_buck_netlist(design, vin_v=12, iout_a=3)


@BOTH
def test_parasitics_dead_time_and_overshoot(parasitic, ideal, design, run):
    m = measure(parasitic, run)
    p = parasitic.params_snapshot
    point = design.operating_points.nominal_point
    assert p.duty == point.duty_loss
    assert 4.9 < m["vout_avg_v"] < ideal["vout_avg_v"]
    assert 0 < m["stage_efficiency"] < ideal["stage_efficiency"] - 0.01
    assert m["sw_max_v"] > p.vin_v + 0.5
    assert m["duty_effective"] == pytest.approx(p.duty, abs=0.001)
    # Compare with the nominal point, not the phase-2 worst case at 16 V.
    exact = _exact_piecewise_rc_ripple_v(
        point.il_ripple_a, p.duty, p.fsw_hz, p.cout_f, p.esr_out_ohm
    )
    assert m["rc_pp_v"] == pytest.approx(exact, rel=0.02)
    assert m["vout_pp_v"] == pytest.approx(exact, rel=0.05)
    assert abs(m["vout_pp_v"] - ideal["vout_pp_v"]) > 0.0001
    expected = p.esr_out_ohm + (1e-3 if run == run_ltspice_checked else 0)
    assert m["fitted_esr_ohm"] == pytest.approx(expected, rel=0.03)
    assert m["esr_pp_v"] == pytest.approx(expected * point.il_ripple_a, rel=0.03)


@BOTH
def test_soft_start(design, run):
    bundle = build_soft_start_netlist(design, soft_start_s=25e-6, expected_stop_s=50e-6)
    _, w = simulate(bundle, run)
    h, l = w["v(gate_hs)"], w["v(gate_ls)"]
    assert h[0] == 0 and not np.any((h > 2.5) & (l > 2.5))
    edges = crossings(w["time"], h, 2.5)
    widths = edges[1::2] - edges[::2]
    assert len(widths) == 10 and np.all(np.diff(widths[:5]) > 0)
    assert w["v(out)"][-1] > 3


@BOTH
def test_bidirectional_load(design, run):
    b = build_load_step_netlist(design)
    p = b.params_snapshot
    _, w = simulate(b, run)
    assert p.step_edge_s == 5e-6
    for t, levels in [(p.step_start_s, [1, 2, 3]), (p.step_start_s + p.step_interval_s, [3, 2, 1])]:
        times = t + np.array([0, 0.5, 1]) * p.step_edge_s
        for name in ("v(i_cmd)", "i(vsense_load)"):
            np.testing.assert_allclose(np.interp(times, w["time"], w[name]), levels, atol=1e-4)
    assert w["v(out)"].min() < 4.5 and w["v(out)"].max() > 5.5


def test_light_load_and_diode_only(design):
    full = build_parasitic_buck_netlist(design)
    light = build_parasitic_buck_netlist(design, iout_a=0.3)
    diode = build_parasitic_buck_netlist(design, iout_a=0.3, synchronous_forced_pwm=False)
    assert light.expected_stop_s > full.expected_stop_s
    _, w = simulate(light)
    assert w["i(vsense_l)"].min() < -0.1
    _, free = simulate(diode)
    assert np.max(free["v(gate_ls)"]) == 0
    # The channel is off. Cds still permits displacement current during ringing.
    assert free["i(vsense_l)"].min() > -0.1
    averages = []
    for wave in (w, free):
        steady = window(wave, design.spec.fsw_hz)
        t, v = steady["time"], steady["v(out)"]
        averages.append(trapezoid(v, t) / (t[-1] - t[0]))
        # Compare equal phases in adjacent cycles after natural settling.
        assert np.ptp(np.interp(np.linspace(t[0], t[-1], 21), t, v)) < 0.001
    assert averages[1] > averages[0]


def test_asymmetric_dead_times(design):
    bundle = build_parasitic_buck_netlist(
        design, duty=0.4, dead_time_hl_s=35e-9, dead_time_lh_s=65e-9, expected_stop_s=50e-6
    )
    _, wave = simulate(bundle)
    h, l = (crossings(wave["time"], wave[name], 2.5) for name in ("v(gate_hs)", "v(gate_ls)"))
    np.testing.assert_allclose(l[1::2] - h[1::2], 35e-9, atol=0.2e-9)
    np.testing.assert_allclose(h[::2] - l[::2], 65e-9, atol=0.2e-9)
    np.testing.assert_allclose(h[1::2] - h[::2], 2e-6, atol=0.2e-9)


@BOTH
def test_current_sink_at_startup(design, run):
    bundle = build_load_step_netlist(
        design, step_direction="down", step_start_s=80e-6, step_interval_s=60e-6
    )
    _, w = simulate(bundle, run)
    assert abs(w["v(out)"][0]) < 1e-5
    assert abs(w["i(vsense_load)"][0]) < 1e-4
    assert w["v(i_cmd)"][0] == 3 and w["v(i_cmd)"][-1] == 1


@pytest.mark.parametrize(
    "factory",
    [
        build_ideal_buck_netlist,
        build_parasitic_buck_netlist,
        build_load_step_netlist,
        build_soft_start_netlist,
    ],
)
def test_report_and_portability(design, tmp_path, factory):
    report, _ = write_design_report(design, tmp_path)
    bundle = factory(report)
    assert (
        bundle == factory(design) == SimNetlistBundle.model_validate_json(bundle.model_dump_json())
    )
    assert bundle.control_mode == "open_loop" and bundle.excluded_losses
    text = bundle.netlist_text.lower()
    assert text.isascii()
    assert not re.search(r"\.control|plotwinsize|wrdata|rser|\.ic\b|\buic\b", text)
    assert set(re.findall(r"^vsense_(\w+) \w+ \w+ 0$", text, re.MULTILINE)) == set(
        bundle.current_directions
    )
    saved = text.split(".save ")[1].split(".tran ")[0].replace("\n+", "").split()
    assert all(re.fullmatch(r"v\(\w+\)|i\(vsense_\w+\)", token) for token in saved)
    assert all(f"i(vsense_{name})" in saved for name in bundle.current_directions)


def test_options_and_timing_guards(design):
    p = build_parasitic_buck_netlist(design, vin_v=9, l_sw_par_h=3e-9, cds_f=1e-9).params_snapshot
    assert p.duty == design.operating_points.points[0].duty_loss
    assert p.l_sw_par_h == 3e-9 and p.cds_f == 1e-9
    assert p.esl_in_h == 1e-9 / design.input_capacitor.n_parallel
    assert p.ron_hs_ohm == design.losses.r_ds_on_hs_hot_ohm
    assert p.cout_f == design.output_capacitor.c_eff_total_f
    for invalid in (
        {"duty": 1e-6},
        {"dead_time_hl_s": 4e-6},
        {"l_sw_par_h": 0},
        {"cds_f": float("inf")},
        {"max_step_s": float("nan")},
        {"unknown": 1},
    ):
        with pytest.raises(ValidationError):
            build_parasitic_buck_netlist(design, **invalid)
