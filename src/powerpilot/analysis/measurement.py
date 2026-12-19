"""Oscilloscope CSV schema validation and matched open-loop bench-vs-simulation alignment."""

import csv
import math
from datetime import datetime
from pathlib import Path
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, PositiveFloat, model_validator
from scipy.integrate import trapezoid

from powerpilot.analysis.attribution import analyze_switch_node
from powerpilot.analysis.waveform import extract_steady_window, read_raw
from powerpilot.design import BuckDesignSpec, design_buck
from powerpilot.simulation import run_ngspice_checked
from powerpilot.simulation.netlist_builder import (
    BuckSimParams,
    _render,
    build_parasitic_buck_netlist,
    estimate_settling_time_s,
)


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class HardwarePowerStage(_Model):
    vin_rated_range_v: list[float] | None = None
    vout_nominal_v: float | None = None
    iout_max_a: float | None = None
    fsw_hz: float | None = None
    dead_time_hl_s: float | None = None
    dead_time_lh_s: float | None = None
    inductor_part: str = "TBD_LAB_VERIFY"
    inductance_h: float | None = None
    inductor_dcr_ohm: float | None = None
    cout_part: str = "TBD_LAB_VERIFY"
    cout_parallel_count: int | None = None
    cout_eff_total_f: float | None = None
    cout_esr_total_ohm: float | None = None
    cin_part: str = "TBD_LAB_VERIFY"
    cin_eff_total_f: float | None = None
    mosfet_hs_part: str = "TBD_LAB_VERIFY"
    mosfet_ls_part: str = "TBD_LAB_VERIFY"
    ron_hs_ohm: float | None = None
    ron_ls_ohm: float | None = None
    vf_ls_v: float | None = None


class HardwareBoardCard(_Model):
    board_id: str = Field(min_length=1)
    controller: str = Field(min_length=1)
    topology: Literal["synchronous_buck"] = "synchronous_buck"
    control_mode: Literal["open_loop"] = "open_loop"
    verification_status: Literal["TBD_LAB_VERIFY", "VERIFIED"] = "TBD_LAB_VERIFY"
    boundary_note: str
    power_stage: HardwarePowerStage
    lab_notes: str = ""


class ProbeConfig(_Model):
    channel_role: Literal["vout", "sw", "il", "vin", "other"]
    probe_model: str = Field(min_length=1)
    attenuation_ratio: PositiveFloat = 10.0
    coupling: Literal["DC", "AC"]
    bandwidth_limit_mhz: PositiveFloat | None = None
    ground_method: Literal[
        "ground_spring", "alligator_lead", "differential_probe", "coax_tip", "other"
    ] = "ground_spring"
    note: str = ""


class BoardParamsOverride(_Model):
    inductance_h: PositiveFloat
    dcr_ohm: float = Field(ge=0.0)
    cout_eff_f: PositiveFloat
    cout_esr_ohm: float = Field(ge=0.0)
    cin_eff_f: PositiveFloat = 44e-6
    cin_esr_ohm: float = Field(default=0.002, ge=0.0)
    ron_hs_ohm: PositiveFloat = 0.01
    ron_ls_ohm: PositiveFloat = 0.006
    vf_ls_v: PositiveFloat = 0.7


class BenchCaptureMetadata(_Model):
    capture_id: str = Field(min_length=1)
    board_id: str = Field(min_length=1)
    capture_date: str = Field(min_length=1)
    data_origin: Literal["real_oscilloscope", "synthetic_test_fixture"]
    control_mode: Literal["open_loop"] = "open_loop"
    vin_v: PositiveFloat
    vout_nominal_v: PositiveFloat
    vout_dmm_dc_v: PositiveFloat | None = None
    iout_a: PositiveFloat | None = None
    r_load_ohm: PositiveFloat | None = None
    fsw_hz: PositiveFloat
    duty_command: float = Field(gt=0.0, lt=1.0)
    dead_time_hl_s: float = Field(ge=0.0)
    dead_time_lh_s: float = Field(ge=0.0)
    ambient_temp_c: float
    oscilloscope_model: str = Field(min_length=1)
    sample_rate_hz: PositiveFloat
    probes: list[ProbeConfig] = Field(min_length=1)
    vout_csv: str = "vout_ripple.csv"
    sw_csv: str = "sw_node.csv"
    board_params_override: BoardParamsOverride | None = None

    @model_validator(mode="after")
    def _validate_load_and_timing(self):
        if self.iout_a is None and self.r_load_ohm is None:
            raise ValueError("Provide at least one of iout_a or r_load_ohm")
        if self.vin_v <= self.vout_nominal_v:
            raise ValueError("vin_v must exceed vout_nominal_v for Buck operation")
        if (self.dead_time_hl_s + self.dead_time_lh_s) * self.fsw_hz >= 1.0 - self.duty_command:
            raise ValueError("Dead time exceeds off-time budget")
        return self

    @property
    def effective_iout_a(self) -> float:
        if self.iout_a is not None:
            return self.iout_a
        assert self.r_load_ohm is not None
        return (self.vout_dmm_dc_v or self.vout_nominal_v) / self.r_load_ohm


class ScopeCsvSummary(_Model):
    file_name: str
    channels: list[str]
    n_points: int
    duration_s: float
    estimated_sample_rate_hz: float
    cycles_covered: float
    samples_per_cycle: float


class BenchValidationReport(_Model):
    ok: bool
    capture_id: str
    data_origin: str
    evidence_status: Literal["OK", "EVIDENCE_INSUFFICIENT", "REJECTED"]
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    vout_summary: ScopeCsvSummary | None = None
    sw_summary: ScopeCsvSummary | None = None


class MetricDeviation(_Model):
    metric: str
    unit: str
    measured: float | None
    simulated: float | None
    abs_diff: float | None
    rel_diff_pct: float | None


class BenchAlignmentReport(_Model):
    capture_id: str
    control_mode: Literal["open_loop"] = "open_loop"
    can_claim_closed_loop_pass: Literal[False] = False
    boundary_notice: str = (
        "开环 F280049C 实板仅支持同工况功率级稳态与开关节点对标，不能证明闭环稳定性或闭环阶跃达标。"
    )
    evidence_status: Literal["OK", "EVIDENCE_INSUFFICIENT"]
    warnings: list[str] = Field(default_factory=list)
    measured_metrics: dict[str, float | None]
    simulated_metrics: dict[str, float | None]
    deviations: list[MetricDeviation]
    error_sources: list[str]
    report_json: str | None = None
    report_md: str | None = None


def load_oscilloscope_csv(csv_path: Path) -> tuple[np.ndarray, dict[str, np.ndarray]]:
    """Parse common Keysight/Tektronix/Rigol/Siglent oscilloscope CSV exports into SI arrays."""
    path = Path(csv_path)
    if not path.is_file():
        raise FileNotFoundError(f"Missing oscilloscope CSV: {path}")

    header_names: list[str] | None = None
    rows: list[list[float]] = []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        for raw_row in csv.reader(handle):
            cells = [c.strip() for c in raw_row if c.strip() != ""]
            if len(cells) < 2:
                continue
            try:
                nums = [float(c) for c in cells]
            except ValueError:
                if not rows:
                    header_names = cells
                continue
            if not all(math.isfinite(v) for v in nums):
                raise ValueError(f"{path.name}: non-finite NaN/Inf sample detected")
            rows.append(nums)

    if len(rows) < 20:
        raise ValueError(f"{path.name}: insufficient numeric samples ({len(rows)})")
    width = len(rows[0])
    if any(len(r) != width for r in rows):
        raise ValueError(f"{path.name}: inconsistent CSV column count")

    arr = np.asarray(rows, dtype=np.float64)
    t = arr[:, 0]
    if np.any(np.diff(t) <= 0):
        raise ValueError(f"{path.name}: time column must be strictly increasing")
    t = t - t[0]

    channels: dict[str, np.ndarray] = {}
    for col in range(1, width):
        name = (
            header_names[col].lower()
            if header_names and col < len(header_names) and header_names[col]
            else f"ch{col}"
        )
        channels[name] = arr[:, col]
    return t, channels


def _summarize_csv(
    path: Path, fsw_hz: float
) -> tuple[ScopeCsvSummary, np.ndarray, dict[str, np.ndarray]]:
    t, channels = load_oscilloscope_csv(path)
    duration = float(t[-1] - t[0])
    dt_med = float(np.median(np.diff(t)))
    fs = 1.0 / dt_med if dt_med > 0 else 0.0
    cycles = duration * fsw_hz
    spc = fs / fsw_hz if fsw_hz > 0 else 0.0
    return (
        ScopeCsvSummary(
            file_name=path.name,
            channels=list(channels),
            n_points=len(t),
            duration_s=duration,
            estimated_sample_rate_hz=fs,
            cycles_covered=cycles,
            samples_per_cycle=spc,
        ),
        t,
        channels,
    )


def _pick_channel(channels: dict[str, np.ndarray], keywords: tuple[str, ...]) -> np.ndarray:
    for name, arr in channels.items():
        if any(k in name for k in keywords):
            return arr
    return next(iter(channels.values()))


def validate_bench_capture(
    capture_dir: Path, *, allow_synthetic_fixture: bool = False
) -> BenchValidationReport:
    """Validate bench metadata and oscilloscope CSV integrity. Rejects synthetic data by default."""
    root = Path(capture_dir)
    meta_path = root / "metadata.json"
    if not meta_path.is_file():
        raise FileNotFoundError(f"Missing bench metadata file: {meta_path}")
    meta = BenchCaptureMetadata.model_validate_json(meta_path.read_bytes())

    if not allow_synthetic_fixture and meta.data_origin != "real_oscilloscope":
        raise ValueError(
            f"Refused non-real oscilloscope data ({meta.data_origin!r}); "
            "measurements/ must contain real bench captures only."
        )

    warnings: list[str] = []
    errors: list[str] = []
    vout_summary, _, _ = _summarize_csv(root / meta.vout_csv, meta.fsw_hz)
    sw_summary, _, _ = _summarize_csv(root / meta.sw_csv, meta.fsw_hz)

    insufficient = False
    for label, s in (("vout", vout_summary), ("sw", sw_summary)):
        if s.cycles_covered < 20.0:
            insufficient = True
            warnings.append(
                f"{label} CSV covers only {s.cycles_covered:.1f} cycles (< 20 required)"
            )
        if s.samples_per_cycle < 25.0:
            insufficient = True
            warnings.append(
                f"{label} CSV has only {s.samples_per_cycle:.1f} samples/cycle (< 25 recommended)"
            )

    probe_by_role = {p.channel_role: p for p in meta.probes}
    vout_probe = probe_by_role.get("vout")
    sw_probe = probe_by_role.get("sw")
    if vout_probe and vout_probe.coupling == "AC" and meta.vout_dmm_dc_v is None:
        warnings.append("Vout uses AC coupling without vout_dmm_dc_v; DC mean cannot be verified")
    for p in meta.probes:
        if p.ground_method == "alligator_lead":
            warnings.append(
                f"Probe {p.channel_role} uses alligator_lead; extra ground inductance can inflate ringing"
            )
    if sw_probe and sw_probe.bandwidth_limit_mhz and sw_probe.bandwidth_limit_mhz <= 20.0:
        warnings.append(
            "SW probe has <=20 MHz bandwidth limit; overshoot/ringing may be attenuated"
        )

    status: Literal["OK", "EVIDENCE_INSUFFICIENT", "REJECTED"] = (
        "EVIDENCE_INSUFFICIENT" if insufficient else "OK"
    )
    return BenchValidationReport(
        ok=not errors,
        capture_id=meta.capture_id,
        data_origin=meta.data_origin,
        evidence_status=status,
        errors=errors,
        warnings=warnings,
        vout_summary=vout_summary,
        sw_summary=sw_summary,
    )


def _measure_fsw_from_sw(t: np.ndarray, sw: np.ndarray) -> float | None:
    mid = 0.5 * (float(sw.min()) + float(sw.max()))
    rising = np.flatnonzero((sw[:-1] < mid) & (sw[1:] >= mid))
    if len(rising) < 3:
        return None
    periods = np.diff(t[rising])
    med = float(np.median(periods))
    return 1.0 / med if med > 0 else None


def _build_matched_sim_bundle(meta: BenchCaptureMetadata):
    iout = meta.effective_iout_a
    if meta.board_params_override is None:
        spec = BuckDesignSpec(
            vin_min_v=min(9.0, meta.vin_v),
            vin_nom_v=meta.vin_v,
            vin_max_v=max(16.0, meta.vin_v),
            vout_v=meta.vout_nominal_v,
            iout_max_a=max(iout, 0.5),
            iout_min_a=min(0.3, iout * 0.1),
            iout_step_low_a=min(1.0, max(iout, 0.5) / 3.0),
            iout_step_high_a=max(iout, 0.5),
            fsw_hz=meta.fsw_hz,
        )
        design = design_buck(spec)
        return build_parasitic_buck_netlist(
            design,
            vin_v=meta.vin_v,
            iout_a=iout,
            duty=meta.duty_command,
            dead_time_hl_s=meta.dead_time_hl_s,
            dead_time_lh_s=meta.dead_time_lh_s,
        )
    ov = meta.board_params_override
    dcr = max(ov.dcr_ohm, 1e-9)
    settle = estimate_settling_time_s(
        ov.inductance_h,
        ov.cout_eff_f,
        dcr + min(ov.ron_hs_ohm, ov.ron_ls_ohm),
        meta.fsw_hz,
        meta.vout_nominal_v / iout,
    )
    p = BuckSimParams(
        model_fidelity="parasitic",
        mode="steady",
        vin_v=meta.vin_v,
        vout_v=meta.vout_nominal_v,
        iout_a=iout,
        fsw_hz=meta.fsw_hz,
        duty=meta.duty_command,
        synchronous_forced_pwm=True,
        vdrive_v=5.0,
        dead_time_hl_s=meta.dead_time_hl_s,
        dead_time_lh_s=meta.dead_time_lh_s,
        inductance_h=ov.inductance_h,
        dcr_ohm=dcr,
        cin_f=ov.cin_eff_f,
        cout_f=ov.cout_eff_f,
        esr_in_ohm=max(ov.cin_esr_ohm, 1e-9),
        esr_out_ohm=max(ov.cout_esr_ohm, 1e-9),
        esl_in_h=1e-9,
        esl_out_h=1e-9,
        ron_hs_ohm=ov.ron_hs_ohm,
        ron_ls_ohm=ov.ron_ls_ohm,
        qg_hs_c=10e-9,
        qg_ls_c=14e-9,
        vf_hs_v=ov.vf_ls_v,
        vf_ls_v=ov.vf_ls_v,
        l_sw_par_h=5e-9,
        expected_stop_s=settle + 30 / meta.fsw_hz,
        save_start_s=settle,
        max_step_s=1 / (200 * meta.fsw_hz),
        soft_start_s=1e-4,
        step_start_s=settle,
        step_interval_s=60 / meta.fsw_hz,
        step_low_a=0.0,
        step_high_a=max(1.0, iout),
        step_edge_s=5e-6,
        step_direction="up",
    )
    return _render(p)


def default_bench_dir(capture_id: str) -> Path:
    return Path("runs/phase4_bench") / f"{capture_id}_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}"


def align_bench_with_simulation(
    capture_dir: Path,
    out_dir: Path | None = None,
    *,
    allow_synthetic_fixture: bool = False,
) -> BenchAlignmentReport:
    """Validate bench CSVs, run a matched open-loop ngspice simulation and compute deviations."""
    root = Path(capture_dir)
    val = validate_bench_capture(root, allow_synthetic_fixture=allow_synthetic_fixture)
    meta = BenchCaptureMetadata.model_validate_json((root / "metadata.json").read_bytes())

    t_vout, ch_vout = load_oscilloscope_csv(root / meta.vout_csv)
    t_sw, ch_sw = load_oscilloscope_csv(root / meta.sw_csv)
    vout_wave = _pick_channel(ch_vout, ("vout", "out", "ch1"))
    sw_wave = _pick_channel(ch_sw, ("sw", "phase", "ch2"))

    vout_probe = next((p for p in meta.probes if p.channel_role == "vout"), None)
    if vout_probe and vout_probe.coupling == "AC":
        meas_vout_avg = meta.vout_dmm_dc_v
    else:
        meas_vout_avg = float(trapezoid(vout_wave, t_vout) / (t_vout[-1] - t_vout[0]))
    meas_vout_pp = float(np.ptp(vout_wave))
    meas_fsw = _measure_fsw_from_sw(t_sw, sw_wave)
    meas_sw_max = float(np.max(sw_wave))
    meas_sw_min = float(np.min(sw_wave))

    out = (Path(out_dir) if out_dir is not None else default_bench_dir(meta.capture_id)).resolve()
    out.mkdir(parents=True, exist_ok=True)
    bundle = _build_matched_sim_bundle(meta)
    deck = bundle.write(out / "matched_open_loop.cir")
    run = run_ngspice_checked(deck, out / "sim", expected_stop_s=bundle.expected_stop_s, timeout=60)
    if not run.ok:
        raise RuntimeError(f"Matched open-loop simulation failed: {run.diagnostic}")

    w = extract_steady_window(read_raw(run.waveform), meta.fsw_hz)
    sw_sim = analyze_switch_node(w, vin_v=meta.vin_v)

    measured = {
        "vout_avg_v": meas_vout_avg,
        "vout_ripple_pp_mv": meas_vout_pp * 1e3,
        "fsw_khz": meas_fsw / 1e3 if meas_fsw is not None else None,
        "v_sw_max_v": meas_sw_max,
        "v_sw_min_v": meas_sw_min,
    }
    simulated = {
        "vout_avg_v": w.vout_avg_v,
        "vout_ripple_pp_mv": w.vout_ripple_pp_v * 1e3,
        "fsw_khz": w.fsw_measured_hz / 1e3 if w.fsw_measured_hz else meta.fsw_hz / 1e3,
        "v_sw_max_v": sw_sim.v_sw_max_v,
        "v_sw_min_v": sw_sim.v_sw_min_v,
    }

    units = {
        "vout_avg_v": "V",
        "vout_ripple_pp_mv": "mV pp",
        "fsw_khz": "kHz",
        "v_sw_max_v": "V",
        "v_sw_min_v": "V",
    }
    deviations: list[MetricDeviation] = []
    for key, unit in units.items():
        m_val, s_val = measured[key], simulated[key]
        diff = (m_val - s_val) if (m_val is not None and s_val is not None) else None
        rel = (
            100.0 * abs(diff) / abs(s_val)
            if (diff is not None and s_val is not None and abs(s_val) > 1e-12)
            else None
        )
        deviations.append(
            MetricDeviation(
                metric=key,
                unit=unit,
                measured=m_val,
                simulated=s_val,
                abs_diff=diff,
                rel_diff_pct=rel,
            )
        )

    sources = [
        "PCB 走线寄生电感/电容与开关管实际驱动边沿（宏模型采用简化阶跃开关）",
        "实板电容直流偏压退化、温升引起的 RDS(on)/DCR 漂移及电感饱和特性",
        "示波器探头带宽限制（20 MHz vs 全带宽）、接地环路电感与底噪",
        "F280049C 实测死区与门极驱动传播延迟差",
    ]
    report = BenchAlignmentReport(
        capture_id=meta.capture_id,
        evidence_status="EVIDENCE_INSUFFICIENT" if val.evidence_status != "OK" else "OK",
        warnings=val.warnings,
        measured_metrics=measured,
        simulated_metrics=simulated,
        deviations=deviations,
        error_sources=sources,
        report_json="bench_alignment.json",
        report_md="bench_alignment.md",
    )
    (out / "bench_alignment.json").write_text(report.model_dump_json(indent=2), encoding="utf-8")
    md_lines = [
        f"# PowerPilot 开环实板对标报告（`{meta.capture_id}`）",
        "",
        f"> **边界声明**：{report.boundary_notice}",
        "",
        f"- 工况：`Vin={meta.vin_v:g} V`、`Iout={meta.effective_iout_a:.3g} A`、`fsw={meta.fsw_hz / 1e3:.1f} kHz`、`D={meta.duty_command:.4f}`、`Td={meta.dead_time_hl_s * 1e9:.1f}/{meta.dead_time_lh_s * 1e9:.1f} ns`",
        f"- 证据状态：`{report.evidence_status}`",
        "",
        "| 指标 | 单位 | 实测 | 同工况开环仿真 | 偏差 | 相对偏差 (%) |",
        "| :--- | :---: | :---: | :---: | :---: | :---: |",
    ]
    for d in deviations:
        m_s = "—" if d.measured is None else f"{d.measured:.4f}"
        s_s = "—" if d.simulated is None else f"{d.simulated:.4f}"
        a_s = "—" if d.abs_diff is None else f"{d.abs_diff:+.4f}"
        r_s = "—" if d.rel_diff_pct is None else f"{d.rel_diff_pct:.2f}%"
        md_lines.append(f"| `{d.metric}` | {d.unit} | {m_s} | {s_s} | {a_s} | {r_s} |")
    if report.warnings:
        md_lines.extend(["", "## 采样告警", *(f"- {w}" for w in report.warnings)])
    md_lines.extend(["", "## 可能物理偏差来源", *(f"- {s}" for s in sources), ""])
    (out / "bench_alignment.md").write_text("\n".join(md_lines), encoding="utf-8")
    return report
