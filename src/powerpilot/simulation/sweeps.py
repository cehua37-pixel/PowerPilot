"""Wide-input and load sweeps of the selected open-loop parasitic power stage."""

import math
from collections.abc import Iterable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from powerpilot.design import BuckDesignResult, Severity
from powerpilot.simulation.batch import (
    BatchExecutionSummary,
    CaseEvidence,
    SimulationCaseRecord,
    SimulationCaseSpec,
    Simulator,
    _write,
    run_batch,
)
from powerpilot.simulation.netlist_builder import build_parasitic_buck_netlist

Axis = Literal["vin", "load"]


class SweepPoint(CaseEvidence):
    vin_v: float
    iout_a: float
    duty_cmd: float
    duty_effective: float | None = None
    vout_avg_v: float | None = None
    vout_error_v: float | None = None
    vout_ripple_pp_v: float | None = None
    vout_ripple_cycle_worst_v: float | None = None
    il_ripple_pp_a: float | None = None
    il_ripple_cycle_worst_a: float | None = None
    il_ripple_ratio: float | None = None
    efficiency_sim: float | None = None
    efficiency_spec_status: str | None = None
    v_sw_max_v: float | None = None
    cin_i_rms_a: float | None = None
    conduction_mode: str | None = None
    zero_crossing_detected: bool | None = None
    reverse_current_peak_a: float | None = None
    steady_converged: bool | None = None
    stress_flags: dict[str, Severity] | None = None
    stress_status: Severity | None = None
    overlimit_components: list[str] | None = None


class WorstPoint(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    case_id: str
    vin_v: float
    iout_a: float
    value: float


class SweepSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    axis: Axis
    batch_id: str
    batch_dir: Path
    git_commit: str | None
    control_mode: Literal["open_loop"] = "open_loop"
    can_claim_hardware_efficiency_pass: Literal[False] = False
    total_count: int
    success_count: int
    failed_count: int
    converged_count: int
    points: list[SweepPoint]
    worst_cases: dict[str, WorstPoint | None]
    nominal_full_load_il_ripple_status: Severity | None
    cin_design_worst_rms_a: float
    notes: list[str]


def _point(evidence: CaseEvidence, record: SimulationCaseRecord) -> SweepPoint:
    p = record.inputs
    base = dict(**evidence.model_dump(), vin_v=p.vin_v, iout_a=p.iout_a, duty_cmd=p.duty)
    m, s = record.metrics, record.window
    if m is None or s is None:
        return SweepPoint(**base)
    return SweepPoint(
        **base,
        duty_effective=s.duty_effective,
        vout_avg_v=s.vout_avg_v,
        vout_error_v=m.stress.vout_dc_error_v,
        vout_ripple_pp_v=s.vout_ripple_pp_v,
        vout_ripple_cycle_worst_v=s.vout_ripple_cycle_worst_v,
        il_ripple_pp_a=s.il_ripple_pp_a,
        il_ripple_cycle_worst_a=s.il_ripple_cycle_worst_a,
        il_ripple_ratio=m.stress.il_ripple_ratio,
        efficiency_sim=m.power.efficiency_sim,
        efficiency_spec_status=m.power.efficiency_spec_status,
        v_sw_max_v=m.switch_node.v_sw_max_v,
        cin_i_rms_a=m.stress.cin.i_rms_a,
        conduction_mode=m.conduction.conduction_mode,
        zero_crossing_detected=m.conduction.zero_crossing_detected,
        reverse_current_peak_a=m.conduction.reverse_current_peak_a,
        steady_converged=s.steady_converged,
        stress_flags=record.stress_flags,
        stress_status=m.stress.overall_status,
        overlimit_components=m.stress.overlimit_components,
    )


def _worst(points: list[SweepPoint], field: str) -> WorstPoint | None:
    # Electrical FAIL points must remain eligible, even when efficiency passes.
    candidates = [p for p in points if getattr(p, field) is not None]
    if field == "efficiency_sim":
        candidates = [
            p
            for p in candidates
            if p.efficiency_spec_status in {"FAIL", "PASS_MODELED_POWER_STAGE_ONLY"}
        ]
    if not candidates:
        return None
    pick = min if field == "efficiency_sim" else max
    p = pick(candidates, key=lambda point: getattr(point, field))
    return WorstPoint(case_id=p.case_id, vin_v=p.vin_v, iout_a=p.iout_a, value=getattr(p, field))


def _summarize(design: BuckDesignResult, batch: BatchExecutionSummary, axis: Axis) -> SweepSummary:
    points = [
        _point(evidence, record)
        for evidence, record in zip(batch.cases, batch.records(), strict=True)
    ]
    valid = [p for p in points if p.status == "success" and p.steady_converged]
    spec = design.spec
    nominal = next(
        (p for p in valid if p.vin_v == spec.vin_nom_v and p.iout_a == spec.iout_max_a), None
    )
    band = nominal.stress_flags.get("il_ripple_ratio") if nominal and nominal.stress_flags else None
    cin = design.input_capacitor.i_cin_rms_worst_a
    notes = [
        "执行成功只表示仿真和分析完成。最坏点仅比较已收敛工况，保留电气超限点。效率只代表已建模功率级。",
        "vout_error_v 对应 vout_dc_error_v，仅作开环参考。闭环 ±1% 留待阶段 5 验证。",
        f"刚性输入源仅串联 Rfeed=5 mΩ，无馈线电感。电源承担部分脉动电流，Cin 仿真 RMS 不替代阶段 2 的最坏 RMS 选型校验（{cin:.3f} A）。",
        "pp_mosfet_sw 采用阶跃开关，可能保守估计 di/dt 过冲。保留实测降额告警，需结合实板波形复核。",
    ]
    if nominal:
        notes.append(
            f"标称 {nominal.vin_v:g} V 满载电感纹波比 {nominal.il_ripple_ratio:.2%}，"
            f"目标带 {spec.inductor_ripple_ratio_min:.0%}–{spec.inductor_ripple_ratio_max:.0%}，判定 {band}。"
            f"该点 Cin 仿真 RMS 为 {nominal.cin_i_rms_a:.3f} A。"
        )
    if axis == "vin":
        notes.append(
            "固定电感与开关频率下，输入电压改变占空比及电感伏秒积，宽输入端点纹波比会偏离标称点。逐点 il_ripple_ratio 标记原样保留。"
        )
    else:
        notes.append(
            "iout_a 为 Vout/Rload 对应的设定负载。电感纹波比以额定满载电流为分母，仅满载判定目标带。"
        )
    summary = SweepSummary(
        axis=axis,
        batch_id=batch.batch_id,
        batch_dir=batch.batch_dir,
        git_commit=batch.git_commit,
        total_count=batch.total_count,
        success_count=batch.success_count,
        failed_count=batch.failed_count,
        converged_count=len(valid),
        points=points,
        worst_cases={
            key: _worst(valid, key)
            for key in ("vout_ripple_pp_v", "il_ripple_pp_a", "efficiency_sim", "v_sw_max_v")
        },
        nominal_full_load_il_ripple_status=band,
        cin_design_worst_rms_a=cin,
        notes=notes,
    )
    _write(batch.batch_dir / f"{axis}_sweep_summary.json", summary)
    return summary


def _sweep(
    design: BuckDesignResult,
    output_dir: str | Path,
    axis: Axis,
    points: Iterable[float],
    vin_v: float,
    simulator: Simulator,
    timeout: float,
    batch_id: str | None,
) -> SweepSummary:
    cases = []
    for index, value in enumerate(dict.fromkeys(points), start=1):
        if not math.isfinite(value):
            raise ValueError("Sweep values must be finite")
        vin, load = (value, design.spec.iout_max_a) if axis == "vin" else (vin_v, value)
        b = build_parasitic_buck_netlist(design, vin_v=vin, iout_a=load)
        cases.append(
            SimulationCaseSpec(
                case_id=f"{axis}_{index:03d}_{value:g}",
                bundle=b,
                simulator=simulator,
                timeout_s=timeout,
            )
        )
    batch = run_batch(design, cases, output_dir, batch_id=batch_id)
    return _summarize(design, batch, axis)


def run_vin_sweep(
    design: BuckDesignResult,
    output_dir: str | Path,
    vin_points: Iterable[float] | None = None,
    *,
    simulator: Simulator = "ngspice",
    timeout: float = 60,
    batch_id: str | None = None,
) -> SweepSummary:
    """Sweep the design's input points at rated load unless given an explicit list."""
    points = design.spec.resolved_vin_points() if vin_points is None else vin_points
    return _sweep(
        design, output_dir, "vin", points, design.spec.vin_nom_v, simulator, timeout, batch_id
    )


def run_load_sweep(
    design: BuckDesignResult,
    output_dir: str | Path,
    load_points_a: Iterable[float] | None = None,
    vin_v: float | None = None,
    *,
    simulator: Simulator = "ngspice",
    timeout: float = 60,
    batch_id: str | None = None,
) -> SweepSummary:
    """Default to nominal Vin and the load range including both specified endpoints."""
    spec = design.spec
    if load_points_a is None:
        lo, hi = spec.iout_min_a, spec.iout_max_a
        load_points_a = [lo, *(a for a in (0.5, 1.0, 2.0) if lo < a < hi), hi]
    return _sweep(
        design,
        output_dir,
        "load",
        load_points_a,
        spec.vin_nom_v if vin_v is None else vin_v,
        simulator,
        timeout,
        batch_id,
    )
