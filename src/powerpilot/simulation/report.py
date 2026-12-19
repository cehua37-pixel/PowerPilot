"""Run reproducible Buck suites and render portable, evidence-linked reports."""

import json
from datetime import datetime
from pathlib import Path
from typing import Literal, get_args

from powerpilot.design import BuckDesignResult
from powerpilot.simulation.batch import (
    CaseEvidence,
    SimulationCaseRecord,
    SimulationCaseSpec,
    _Record,
    _write,
    run_batch,
)
from powerpilot.simulation.cross_verify import (
    Comparison,
    CrossVerifyResult,
    compare,
    run_cross_verification,
)
from powerpilot.simulation.netlist_builder import (
    build_ideal_buck_netlist,
    build_parasitic_buck_netlist,
)
from powerpilot.simulation.scenarios import (
    LoadStepSummary,
    SoftStartSummary,
    run_load_step_scenario,
    run_soft_start_scenario,
)
from powerpilot.simulation.sweeps import SweepSummary, run_load_sweep, run_vin_sweep

Suite = Literal[
    "quick",
    "full",
    "ideal",
    "parasitic",
    "vin-sweep",
    "load-sweep",
    "load-step",
    "soft-start",
    "cross-verify",
]
SUITES = get_args(Suite)


class SimulationReport(_Record):
    suite: Suite
    design_source: str
    design_path: str = "design_report.json"
    git_commit: str | None
    git_dirty: bool | None
    control_mode: Literal["open_loop"] = "open_loop"
    can_claim_hardware_efficiency_pass: Literal[False] = False
    success_count: int
    failed_count: int
    evidence: list[CaseEvidence]
    ideal: SimulationCaseRecord | None
    ideal_vs_l1: dict[str, Comparison] | None
    parasitic: SimulationCaseRecord | None
    vin_sweep: SweepSummary | None
    load_sweep: SweepSummary | None
    load_step: LoadStepSummary | None
    soft_start: SoftStartSummary | None
    cross_verify: CrossVerifyResult | None


def _relative(record, prefix):
    """Rebase a batch-relative case onto the suite directory, preserving its type."""
    updates = {key: Path(prefix) / value for key, value in record if isinstance(value, Path)}
    return record.model_copy(update=updates)


def run_simulation_suite(
    design: BuckDesignResult,
    output_dir: str | Path,
    *,
    suite: Suite = "full",
    skip_ltspice: bool = False,
    design_source: str = "design_buck()",
) -> SimulationReport:
    """Run requested cases once. The full suite shares its nominal point with cross verification."""
    if suite not in SUITES:
        raise ValueError(f"Unknown suite: {suite}")
    root = Path(output_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    if any(root.iterdir()):
        raise FileExistsError(f"Choose a new or empty simulation directory: {root}")
    _write(root / "design_report.json", design)
    full = suite == "full"
    evidence = []

    def collect(record):
        evidence.append(CaseEvidence(**{k: getattr(record, k) for k in CaseEvidence.model_fields}))
        return record

    def single(build, name):
        case = SimulationCaseSpec(case_id="ngspice", bundle=build(design))
        batch = run_batch(design, [case], root, batch_id=name)
        return collect(_relative(next(iter(batch.records())), name))

    def group(run, name):
        if not full and suite != name:
            return None
        summary = run(design, root, batch_id=name)
        for record in summary.points if isinstance(summary, SweepSummary) else summary.cases:
            collect(_relative(record, name))
        return summary

    ideal = parasitic = cross = None
    if full or suite in ("ideal", "quick"):
        ideal = single(build_ideal_buck_netlist, "ideal")
    if full or suite == "cross-verify":
        cross = run_cross_verification(design, root / "cross-verify", skip_ltspice=skip_ltspice)
        parasitic = collect(_relative(cross.ngspice, "cross-verify"))
        lt = collect(_relative(cross.ltspice, "cross-verify")) if cross.ltspice else None
        cross = cross.model_copy(update={"ngspice": parasitic, "ltspice": lt})
    elif suite in ("quick", "parasitic"):
        parasitic = single(build_parasitic_buck_netlist, "parasitic")
    vin = group(run_vin_sweep, "vin-sweep")
    load = group(run_load_sweep, "load-sweep")
    step = group(run_load_step_scenario, "load-step")
    startup = group(run_soft_start_scenario, "soft-start")
    first = SimulationCaseRecord.model_validate_json((root / evidence[0].metrics_path).read_bytes())
    failed = sum(r.status == "failed" for r in evidence)
    result = SimulationReport(
        suite=suite,
        design_source=design_source,
        git_commit=first.git_commit,
        git_dirty=first.git_dirty,
        success_count=len(evidence) - failed,
        failed_count=failed,
        evidence=evidence,
        ideal=ideal,
        ideal_vs_l1=compare(design, ideal, ideal_baseline=True) if ideal else None,
        parasitic=parasitic,
        vin_sweep=vin,
        load_sweep=load,
        load_step=step,
        soft_start=startup,
        cross_verify=cross,
    )
    write_simulation_report(design, result, root)
    return result


def default_output_dir() -> Path:
    return Path("runs/phase3_sim") / datetime.now().strftime("%Y%m%d_%H%M%S_%f")


def _fmt(value, scale=1, digits=4):
    return "—" if value is None else f"{value * scale:.{digits}f}"


def _verdict(value):
    return "未判定" if value is None else ("PASS" if value else "FAIL")


def _comparison(rows, *, dual):
    columns = "指标 | 理论 | ngspice | 对理论绝对差 | 对理论偏差 %"
    if dual:
        columns += " | LTspice | 双端绝对差 | 双端偏差 %"
    columns += " | 判定"
    lines = [f"| {columns} |", "|" + " --- |" * (columns.count("|") + 1)]
    for key, label, scale in (
        ("vout_avg_v", "输出均值 V", 1),
        ("vout_ripple_pp_v", "输出纹波 mV", 1000),
        ("il_avg_a", "电感均值 A", 1),
        ("il_ripple_pp_a", "电感纹波 A", 1),
        ("v_sw_max_v", "SW 峰值 V", 1),
        ("efficiency", "效率 %", 100),
    ):
        r = rows[key]
        if not dual and r.limit_pct is None:
            continue
        values = [
            label,
            _fmt(r.theory, scale),
            _fmt(r.ngspice, scale),
            _fmt(r.ng_vs_theory_abs, scale),
            _fmt(r.ng_vs_theory_pct),
        ]
        if dual:
            values.extend(
                [_fmt(r.ltspice, scale), _fmt(r.ng_vs_lt_abs, scale), _fmt(r.ng_vs_lt_pct)]
            )
        values.append(_verdict(r.agreement_pass) if r.limit_pct else "参考")
        lines.append("| " + " | ".join(values) + " |")
    return lines


def _sweep_lines(sweep, design):
    title = "宽输入扫描" if sweep.axis == "vin" else "负载扫描"
    lines = [
        f"## {title}",
        "",
        "| Vin (V) | 负载 (A) | Vout (V) | 输出纹波 mV | 电感纹波 A | 效率 % | SW 峰值 V | 导通模式 | 收敛 | 应力 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for p in sweep.points:
        lines.append(
            f"| {p.vin_v:g} | {p.iout_a:g} | {_fmt(p.vout_avg_v)} | {_fmt(p.vout_ripple_pp_v, 1000)} | "
            f"{_fmt(p.il_ripple_pp_a)} | {_fmt(p.efficiency_sim, 100)} | {_fmt(p.v_sw_max_v)} | "
            f"{p.conduction_mode or p.error_code.value} | {_verdict(p.steady_converged)} | {p.stress_status or '—'} |"
        )
    lines.append("")
    for key, label, scale, unit in (
        ("vout_ripple_pp_v", "最大输出纹波", 1000, "mV"),
        ("il_ripple_pp_a", "最大电感纹波", 1, "A"),
        ("v_sw_max_v", "最高 SW", 1, "V"),
        ("efficiency_sim", "最低效率", 100, "%"),
    ):
        point = sweep.worst_cases[key]
        if point:
            lines.append(
                f"- {label} {_fmt(point.value, scale)} {unit}（{point.vin_v:g} V，{point.iout_a:g} A）"
            )
    limit = design.mosfets.low_side.selected.v_ds_max_v * design.spec.derating.mosfet_vds_fail_ratio
    for p in sweep.points:
        if p.stress_flags and p.stress_flags.get("il_ripple_ratio") == "FAIL":
            lines.append(
                f"- {p.vin_v:g} V / {p.iout_a:g} A 电感纹波比 {p.il_ripple_ratio:.2%}，il_ripple_ratio=FAIL。"
            )
        if p.stress_flags and p.stress_flags.get("ls_vds_v") == "FAIL":
            lines.append(
                f"- **{p.vin_v:g} V / {p.iout_a:g} A，ls_vds_v 超限**。"
                f"低边峰值 {p.v_sw_max_v:.3f} V，降额限值 {limit:g} V。"
            )
    if sweep.nominal_full_load_il_ripple_status:
        lines.append(
            f"- 标称 {design.spec.vin_nom_v:g} V 满载电感纹波比目标带 "
            f"{design.spec.inductor_ripple_ratio_min:.0%}～{design.spec.inductor_ripple_ratio_max:.0%}，"
            f"判定 {sweep.nominal_full_load_il_ripple_status}。"
        )
    lines.append("")
    return lines


def _step_lines(step):
    lines = [
        "## 双向负载阶跃（open_loop）",
        "",
        "两次独立稳态起步。恢复时间从实测核对后的边沿中点算至首次满足连续 10 个周期的入带时刻。",
        "",
        "| 方向 | 边沿 µs | 前均值 V | 后均值 V | 最低 V | 最高 V | 恢复 µs | 恢复判定 | 幅度判定 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    notes = []
    for r in (step.step_up, step.step_down):
        if r is None:
            continue
        label = f"{r.i_start_a:g} → {r.i_end_a:g} A"
        lines.append(
            f"| {label} | {_fmt(r.edge_measured_s, 1e6)} | {_fmt(r.v_pre_avg_v)} | "
            f"{_fmt(r.v_post_avg_v)} | {_fmt(r.v_min_v)} | {_fmt(r.v_max_v)} | "
            f"{_fmt(r.recovery_time_s, 1e6)} | {_verdict(r.recovery_spec_pass)} | {_verdict(r.excursion_spec_pass)} |"
        )
        if r.first_reexit_s is not None:
            notes.append(
                f"- {label} 首次合格入带后保持 {(r.first_reexit_s - r.t_enter_s) * 1e6:.2f} µs，随后再次越界。"
            )
        elif not r.recovered:
            notes.append(f"- {label} 观察窗内未满足连续保持要求。")
    return [*lines, "", *notes, ""]


def _startup_lines(start):
    lines = [
        "## 零初态启动对照",
        "",
        "上升时间以目标电压的 10% 和 90% 为基准，硬启动首周期即施加目标占空比。",
        "",
        "| 方式 | 上升 µs | 峰值 V | 过冲 V | 过冲 % | 冲击电流 A | Isat 利用率 % |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in (start.hard_start, start.soft_start):
        if r:
            lines.append(
                f"| {r.mode} | {_fmt(r.rise_time_10_90_s, 1e6)} | {_fmt(r.vout_startup_peak_v)} | "
                f"{_fmt(r.vout_startup_overshoot_v)} | {_fmt(r.vout_startup_overshoot_pct)} | "
                f"{_fmt(r.il_inrush_peak_a)} | {_fmt(r.inrush_isat_utilization_ratio, 100)} |"
            )
    if start.overshoot_reduction_pct is not None and start.inrush_reduction_pct is not None:
        lines.extend(
            [
                "",
                f"软启动过冲降低 {start.overshoot_reduction_pct:.2f}%，电感冲击电流峰值降低 {start.inrush_reduction_pct:.2f}%。",
            ]
        )
    return [*lines, ""]


def render_simulation_markdown(design: BuckDesignResult, report: SimulationReport) -> str:
    spec = design.spec
    lines = [
        "# PowerPilot 同步 Buck 仿真报告",
        "",
        (
            f"套件 `{report.suite}`，执行成功 {report.success_count} 项，失败 {report.failed_count} 项。"
            "执行状态与电气判定分别列出。"
        ),
        "",
        "## 输入设计与测量范围",
        "",
        (
            f"- 来源 `{report.design_source}`，见[阶段 2 设计快照]({report.design_path})。"
            f"代码版本 `{report.git_commit or '未知'}`，工作树变更 `{report.git_dirty}`。"
        ),
        (
            f"- 输入 {spec.vin_min_v:g}～{spec.vin_max_v:g} V，标称 {spec.vin_nom_v:g} V，"
            f"输出 {spec.vout_v:g} V / {spec.iout_max_a:g} A，开关频率 {spec.fsw_hz / 1e3:g} kHz。"
        ),
        (
            f"- 电感 {design.inductor.selected.inductance_h * 1e6:g} µH，"
            f"输出有效电容 {design.output_capacitor.c_eff_total_f * 1e6:g} µF。"
            "稳态统计取末端 20 个完整周期，表中纹波为全窗峰峰值。各工况 JSON 同时列出逐周期最坏值。"
        ),
        (
            "- `control_mode=open_loop`，`can_claim_hardware_efficiency_pass=false`。"
            "效率按瞬时功率先乘再平均，未覆盖外部驱动、控制器静态和全部板级损耗。"
        ),
        "",
    ]
    if report.ideal:
        lines += [
            "## 理想基准与 L1 理论",
            "",
            "依据理想占空比和 ΔIL/(8 f C) 比较，相对偏差限值为 1%。理想模型不作效率达标判定。",
            "",
            *_comparison(report.ideal_vs_l1, dual=False),
            "",
        ]
    p = report.parasitic
    if p and p.metrics:
        w, a, m = p.window, p.attribution, p.metrics
        lines += [
            "## 寄生、死区与纹波物理归因",
            "",
            (
                f"- 输出均值 {w.vout_avg_v:.5f} V，直流误差 {m.stress.vout_dc_error_v * 1e3:+.2f} mV，"
                f"纹波 {w.vout_ripple_pp_v * 1e3:.3f} mV，电感纹波 {w.il_ripple_pp_a:.4f} A，"
                f"功率级效率 {_fmt(m.power.efficiency_sim, 100)}%。"
            ),
            (
                f"- 指令占空比 {p.inputs.duty:.4%}，有效占空比 {_fmt(w.duty_effective, 100)}%，"
                f"HL / LH 死区 {_fmt(w.dead_time_hl_measured_s, 1e9, 2)} / {_fmt(w.dead_time_lh_measured_s, 1e9, 2)} ns，"
                f"直通检测 `{w.shoot_through_detected}`，SW 峰值 {m.switch_node.v_sw_max_v:.3f} V。"
            ),
            (
                f"- `{a.ripple_dominant_cause}`。{a.diagnosis} 拟合 ESR {a.esr_est_ohm * 1e3:.3f} mΩ，"
                f"Ceff {_fmt(a.c_eff_est_f, 1e6, 2)} µF，R² {a.r_squared:.5f}。"
            ),
            (
                f"- ESR、容值与残差分量峰峰值依次为 {a.v_ripple_esr_pp_v * 1e3:.3f}、"
                f"{a.v_ripple_cap_pp_v * 1e3:.3f}、{a.v_ripple_residual_pp_v * 1e3:.3f} mV，峰值时刻不同，不能直接相加。"
            ),
            f"- 标称 Cin 实测 RMS {m.stress.cin.i_rms_a:.3f} A。末窗收敛 {_verdict(w.steady_converged)}。",
        ]
        if report.ideal and report.ideal.window:
            base = report.ideal.window
            lines.append(
                f"- 相对理想基准，输出均值变化 {(w.vout_avg_v - base.vout_avg_v) * 1e3:+.3f} mV，"
                f"输出纹波变化 {(w.vout_ripple_pp_v - base.vout_ripple_pp_v) * 1e3:+.3f} mV。"
            )
        lines.append("")
    for sweep in (report.vin_sweep, report.load_sweep):
        if sweep:
            lines += _sweep_lines(sweep, design)
    if report.load_step:
        lines += _step_lines(report.load_step)
        lines += [
            (
                f"恢复带为目标值 ±{spec.vout_dc_tolerance_ratio:.2%}，时限 {spec.load_step_recovery_max_s * 1e6:g} µs，"
                f"全程幅度限制 ±{spec.vout_step_overshoot_max_ratio:.2%}。开环结果不证明闭环达标。"
            ),
            "",
        ]
    if report.soft_start:
        lines += _startup_lines(report.soft_start)
    cross = report.cross_verify
    if cross:
        lines += [
            "## 理论 / ngspice / LTspice 三方交叉复核",
            "",
            f"双端一致性 **{_verdict(cross.agreement_pass)}**。效率绝对差单位为百分点。",
            "",
            *_comparison(cross.comparisons, dual=True),
            "",
            *[f"- {n}" for n in cross.notes],
            "",
        ]
    lines += [
        "## 超限预警与模型局限",
        "",
        (
            f"- 刚性输入源仅有 Rfeed=5 mΩ，无馈线电感。Cin 电流不能替代阶段 2 最坏 RMS "
            f"{design.input_capacitor.i_cin_rms_worst_a:.3f} A 选型校验。"
        ),
        "- `pp_mosfet_sw` 为阶跃开关，可能保守高估 di/dt 过冲。保留降额告警，须用实板波形复核。",
        "- 固定电感在宽输入端点的纹波比例会偏离标称满载设计带。直流误差仅供开环参考。",
    ]
    for case in report.evidence:
        if case.status == "failed":
            lines.append(
                f"- **{case.run_id}** 执行失败，`{case.error_code.value}`，见[错误日志]({case.stderr_log.as_posix()})。"
            )
    for r in (report.ideal, p, cross.ltspice if cross else None):
        if r and r.stress_flags:
            flags = [f"{k}={v}" for k, v in r.stress_flags.items() if v != "PASS"]
            if flags:
                lines.append(f"- {r.run_id} " + "，".join(flags))
    lines += [
        "",
        "## 原始证据索引",
        "",
        "| 工况目录 | 引擎 | 状态 | 网表 | RAW | 指标 | 日志 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for e in report.evidence:
        folder = e.metrics_path.parent.as_posix()
        raw = f"[RAW]({e.waveform.as_posix()})" if e.waveform else "—"
        logs = f"[stdout]({e.stdout_log.as_posix()}) [stderr]({e.stderr_log.as_posix()})"
        if e.simulator_log:
            logs += f" [引擎]({e.simulator_log.as_posix()})"
        lines.append(
            f"| [{folder}]({folder}/) | {e.simulator} | {e.error_code.value} | "
            f"[网表]({e.netlist.as_posix()}) | {raw} | [JSON]({e.metrics_path.as_posix()}) | {logs} |"
        )
    return "\n".join(lines) + "\n"


def write_simulation_report(design: BuckDesignResult, report: SimulationReport, output_dir: Path):
    """All paths in the exported report resolve from its own directory."""
    # Keep the live summaries usable with batch.records(). Only rebase the
    # exported copy, including paths embedded in individual sweep points.
    data = report.model_dump()
    for name in ("vin_sweep", "load_sweep", "load_step", "soft_start"):
        group = data[name]
        if group is not None:
            prefix = Path(group["batch_id"])
            group["batch_dir"] = prefix
            for case in group["points" if "points" in group else "cases"]:
                for key, value in case.items():
                    if isinstance(value, Path):
                        case[key] = prefix / value
    payload = json.dumps(data, default=Path.as_posix, allow_nan=False, ensure_ascii=False, indent=2)
    markdown = render_simulation_markdown(design, report)
    (output_dir / "sim_report.json").write_text(payload + "\n", encoding="utf-8")
    (output_dir / "sim_report.md").write_text(markdown, encoding="utf-8")
