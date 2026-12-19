"""Tests for F280049C board card, oscilloscope CSV validation and open-loop bench alignment.

All CSV inputs created here live under pytest tmp_path and are explicitly tagged
data_origin="synthetic_test_fixture" (SYNTHETIC TEST FIXTURE — NOT REAL BENCH DATA).
"""

import json
from pathlib import Path

import numpy as np
import pytest

from powerpilot.analysis.measurement import (
    HardwareBoardCard,
    align_bench_with_simulation,
    validate_bench_capture,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _write_synthetic_capture(
    capture_dir: Path,
    *,
    fsw_hz: float = 200e3,
    cycles: int = 24,
    spc: int = 40,
    ground_method: str = "ground_spring",
) -> Path:
    """Create a synthetic oscilloscope capture under tmp_path for parser/aligner tests."""
    capture_dir.mkdir(parents=True, exist_ok=True)
    n = cycles * spc
    t = np.linspace(0.0, cycles / fsw_hz, n, endpoint=False)
    phase = (t * fsw_hz) % 1.0
    vout_ac = 0.008 * np.sin(2.0 * np.pi * fsw_hz * t)
    sw = np.where(phase < 0.4236, 12.0, 0.0)

    # Simulate common oscilloscope CSV format with leading metadata & units lines
    vout_lines = [
        "Model,SyntheticScope",
        "Time,Vout_AC",
        "Second,Volt",
        *[f"{ti:.9e},{vi:.6e}" for ti, vi in zip(t, vout_ac, strict=True)],
    ]
    sw_lines = [
        "Time,SW",
        "Second,Volt",
        *[f"{ti:.9e},{si:.6e}" for ti, si in zip(t, sw, strict=True)],
    ]
    (capture_dir / "vout_ripple.csv").write_text("\n".join(vout_lines), encoding="utf-8")
    (capture_dir / "sw_node.csv").write_text("\n".join(sw_lines), encoding="utf-8")
    meta = {
        "capture_id": "fixture_openloop_12v",
        "board_id": "f280049c_sync_buck_v1",
        "capture_date": "2026-12-19",
        "data_origin": "synthetic_test_fixture",
        "control_mode": "open_loop",
        "vin_v": 12.0,
        "vout_nominal_v": 5.0,
        "vout_dmm_dc_v": 4.98,
        "iout_a": 3.0,
        "fsw_hz": fsw_hz,
        "duty_command": 0.4236,
        "dead_time_hl_s": 50e-9,
        "dead_time_lh_s": 50e-9,
        "ambient_temp_c": 25.0,
        "oscilloscope_model": "SyntheticScope",
        "sample_rate_hz": fsw_hz * spc,
        "probes": [
            {
                "channel_role": "vout",
                "probe_model": "10x_passive",
                "attenuation_ratio": 10.0,
                "coupling": "AC",
                "bandwidth_limit_mhz": 20.0,
                "ground_method": ground_method,
            },
            {
                "channel_role": "sw",
                "probe_model": "10x_passive",
                "attenuation_ratio": 10.0,
                "coupling": "DC",
                "bandwidth_limit_mhz": None,
                "ground_method": "ground_spring",
            },
        ],
        "board_params_override": {
            "inductance_h": 16e-6,
            "dcr_ohm": 0.02,
            "cout_eff_f": 40.92e-6,
            "cout_esr_ohm": 0.002,
        },
    }
    (capture_dir / "metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return capture_dir


def test_hardware_card_valid_and_measurements_dir_has_no_fake_csv():
    card_path = REPO_ROOT / "hardware/f280049c_sync_buck.json"
    card = HardwareBoardCard.model_validate_json(card_path.read_bytes())
    assert card.control_mode == "open_loop"
    assert card.verification_status == "TBD_LAB_VERIFY"

    # Guardrail: measurements/ must never contain synthetic/fake or unverified CSV files.
    meas_dir = REPO_ROOT / "measurements"
    for csv_file in meas_dir.rglob("*.csv"):
        assert "synthetic" not in csv_file.name.lower() and "fake" not in csv_file.name.lower()
        rep = validate_bench_capture(csv_file.parent, allow_synthetic_fixture=False)
        assert rep.data_origin == "real_oscilloscope"


def test_default_validation_rejects_synthetic_and_aligns_fixture(tmp_path):
    cap = _write_synthetic_capture(tmp_path / "cap", ground_method="alligator_lead")

    # Production default must hard-reject synthetic fixtures
    with pytest.raises(ValueError, match="Refused non-real oscilloscope data"):
        validate_bench_capture(cap)

    # Explicit opt-in for unit testing runs full validation + matched ngspice alignment
    val = validate_bench_capture(cap, allow_synthetic_fixture=True)
    assert val.ok and val.evidence_status == "OK"
    assert any("alligator_lead" in w for w in val.warnings)

    out = tmp_path / "aligned"
    rep = align_bench_with_simulation(cap, out, allow_synthetic_fixture=True)
    assert rep.control_mode == "open_loop" and rep.can_claim_closed_loop_pass is False
    assert rep.measured_metrics["vout_avg_v"] == pytest.approx(4.98)
    assert rep.measured_metrics["fsw_khz"] == pytest.approx(200.0, rel=0.01)
    assert (out / "bench_alignment.json").is_file() and (out / "bench_alignment.md").is_file()


def test_reject_corrupt_csv_and_flag_short_window(tmp_path):
    short_cap = _write_synthetic_capture(tmp_path / "short", cycles=8)
    val = validate_bench_capture(short_cap, allow_synthetic_fixture=True)
    assert val.evidence_status == "EVIDENCE_INSUFFICIENT"

    bad_cap = _write_synthetic_capture(tmp_path / "bad_nan")
    (bad_cap / "vout_ripple.csv").write_text("Time,Vout\n0.0,1.0\n1e-6,NaN\n", encoding="utf-8")
    with pytest.raises(ValueError, match="non-finite"):
        validate_bench_capture(bad_cap, allow_synthetic_fixture=True)
