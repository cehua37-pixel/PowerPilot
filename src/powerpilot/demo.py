"""Run the nominal open-loop synchronous Buck example from a source checkout."""

import json
from datetime import datetime
from math import isclose
from pathlib import Path
from string import Template
from tempfile import TemporaryDirectory

from powerpilot.analysis.waveform import read_raw, steady_metrics
from powerpilot.report.html_plot import write_waveform
from powerpilot.simulation.ngspice_runner import run_ngspice

ROOT = Path(__file__).resolve().parents[2]


def demo_buck() -> Path:
    vin, target, load = 12, 5, 3
    ron, dcr = 0.010, 0.020
    params = {
        "vin_v": vin,
        "fsw_hz": 200_000,
        "rload_ohm": target / load,
        "duty": (target + load * (ron + dcr)) / vin,
        "l_h": 16e-6,
        "c_f": 47e-6,
        "dcr_ohm": dcr,
        "esr_ohm": 0.012,
        "ron_ohm": ron,
        "max_step_s": 25e-9,
        "stop_s": 0.002,
    }
    out = ROOT / "runs/phase1_buck" / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    template = ROOT / "templates/netlists/buck_minimal.cir"
    with TemporaryDirectory() as tmp:
        deck = Path(tmp) / template.name
        deck.write_text(
            Template(template.read_text(encoding="ascii")).substitute(params), encoding="ascii"
        )
        result = run_ngspice(deck, out)

    wave = read_raw(result.waveform)
    if not isclose(wave["time"][-1], params["stop_s"]):
        raise ValueError(f"Incomplete transient at {wave['time'][-1]} s. See {result.stderr_log}")
    metrics = {
        "inputs": params,
        "points": len(wave["time"]),
        "elapsed_s": result.elapsed_s,
        **steady_metrics(wave, params["fsw_hz"]),
    }
    (out / "metrics.json").write_text(
        json.dumps(metrics, indent=2, allow_nan=False), encoding="utf-8"
    )
    html = out / "waveform.html"
    write_waveform(html, wave, metrics)
    print(f"V(out) {metrics['vout_avg_v']:.5f} V | {metrics['vout_ripple_mv']:.3f} mV pp")
    print(
        f"I(L1)  {metrics['il_avg_a']:.5f} A | {metrics['il_ripple_a']:.5f} A pp | CCM={metrics['is_ccm']}"
    )
    print(html)
    return out
