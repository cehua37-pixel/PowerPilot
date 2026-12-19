"""Case B end-to-end loop: fault copy -> reproduce & attribute -> repair copy -> re-verify."""

from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from powerpilot.analysis.attribution import analyze_ripple, analyze_switch_node, classify_conduction
from powerpilot.analysis.metrics import compute_efficiency
from powerpilot.analysis.waveform import extract_steady_window, read_raw
from powerpilot.simulation import run_ngspice_checked

from .bom import BomConsistencyReport, export_bom, verify_bom_consistency
from .cli_bridge import snapshot_project_hashes, verify_project_hashes
from .eprj3_editor import ComponentParamEdit, edit_eprj3_copy
from .netlist_extractor import extract_buck_netlist

FaultKind = Literal["high_esr", "low_cout", "low_inductance"]
DEFAULT_BASELINE_TEMPLATE = Path(__file__).resolve().parents[3] / "templates/sync_buck_baseline"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class CaseBPointMetrics(_Model):
    vin_v: float
    iout_a: float
    steady_converged: bool
    vout_avg_v: float
    vout_ripple_pp_v: float
    il_ripple_pp_a: float
    il_ripple_ratio: float
    v_sw_max_v: float
    esr_est_ohm: float
    c_eff_est_f: float | None
    ripple_dominant_cause: str
    conduction_mode: str
    efficiency_sim: float | None
    netlist_rel: str
    raw_rel: str


class CaseBPairedDelta(_Model):
    vin_v: float
    fault_vout_ripple_mv: float
    repaired_vout_ripple_mv: float
    vout_ripple_reduction_pct: float
    fault_il_ripple_a: float
    repaired_il_ripple_a: float
    fault_cause: str
    repaired_cause: str
    vout_ripple_pass_after: bool


class CaseBReport(_Model):
    fault_kind: FaultKind
    baseline_project: str
    baseline_untouched: bool
    fault_cli_ok: bool
    repaired_cli_ok: bool
    fault_bom_check: BomConsistencyReport
    repaired_bom_check: BomConsistencyReport
    fault_net_topology_changed: bool
    repair_net_topology_changed: bool
    fault_reproduced: bool
    diagnosis_summary: str
    repair_plan: str
    verdict: Literal["修复通过", "改善未达标", "未复现"]
    fault_points: list[CaseBPointMetrics]
    repaired_points: list[CaseBPointMetrics]
    paired_matrix: list[CaseBPairedDelta]
    report_json: str | None = None
    report_md: str | None = None


def _fault_and_repair_edits(
    fault_kind: FaultKind,
) -> tuple[list[ComponentParamEdit], list[ComponentParamEdit], str, str]:
    if fault_kind == "high_esr":
        fault = [
            ComponentParamEdit(
                designator="COUT1",
                attributes={"ESR": "160mΩ"},
                reason="Case B fault injection: aged/high-ESR output capacitor",
            ),
            ComponentParamEdit(
                designator="COUT2",
                attributes={"ESR": "160mΩ"},
                reason="Case B fault injection: aged/high-ESR output capacitor",
            ),
        ]
        repair = [
            ComponentParamEdit(
                designator="COUT1",
                attributes={"ESR": "4mΩ"},
                reason="Restore low-ESR MLCC bank to eliminate ESR-dominated ripple",
            ),
            ComponentParamEdit(
                designator="COUT2",
                attributes={"ESR": "4mΩ"},
                reason="Restore low-ESR MLCC bank to eliminate ESR-dominated ripple",
            ),
        ]
        plan = "物理归因指向 ESR 主导纹波；将 COUT1/COUT2 的 ESR 由 160 mΩ 恢复至 4 mΩ（并联等效 2 mΩ），预期显著压低输出纹波且不增加电感电流应力。"
        return fault, repair, "高 ESR 输出电容导致 Vout 纹波超 50 mV pp 限值", plan
    if fault_kind == "low_cout":
        fault = [
            ComponentParamEdit(
                designator="COUT1",
                value="3.3uF",
                attributes={"PP_C_EFF": "3.0uF"},
                reason="Case B fault injection: undersized output capacitance",
            ),
            ComponentParamEdit(
                designator="COUT2",
                value="3.3uF",
                attributes={"PP_C_EFF": "3.0uF"},
                reason="Case B fault injection: undersized output capacitance",
            ),
        ]
        repair = [
            ComponentParamEdit(
                designator="COUT1",
                value="22uF",
                attributes={"PP_C_EFF": "20.46uF"},
                reason="Restore 2x 22 uF (40.92 uF eff) bank to suppress capacitive ripple",
            ),
            ComponentParamEdit(
                designator="COUT2",
                value="22uF",
                attributes={"PP_C_EFF": "20.46uF"},
                reason="Restore 2x 22 uF (40.92 uF eff) bank to suppress capacitive ripple",
            ),
        ]
        plan = "物理归因指向容性充放电主导纹波；将 COUT1/COUT2 恢复至 22 uF（有效 20.46 uF/颗），预期输出纹波回到 50 mV pp 以内。"
        return fault, repair, "有效输出容值偏小导致容性纹波超 50 mV pp 限值", plan
    fault = [
        ComponentParamEdit(
            designator="L1",
            value="4.7uH",
            reason="Case B fault injection: undersized power inductor",
        )
    ]
    repair = [
        ComponentParamEdit(
            designator="L1",
            value="16uH",
            reason="Restore 16 uH inductor to bring inductor current ripple back to 25%-35% band",
        )
    ]
    plan = "电感值过小导致电感电流峰峰值大幅超出 1.05 A（35%）目标并推高输出纹波；将 L1 恢复至 16 uH，预期电流与电压纹波同步回落。"
    return fault, repair, "电感量过小导致电流纹波与输出纹波超限", plan


def _sim_project_points(
    project_dir: Path,
    sim_root: Path,
    out_root: Path,
    vin_points: tuple[float, ...],
    *,
    iout_a: float,
    vout_v: float,
    fsw_hz: float,
) -> list[CaseBPointMetrics]:
    results: list[CaseBPointMetrics] = []
    for vin in vin_points:
        case_dir = sim_root / f"vin_{vin:g}v"
        extracted = extract_buck_netlist(
            project_dir, vin_v=vin, vout_target_v=vout_v, iout_a=iout_a, fsw_hz=fsw_hz
        )
        deck = extracted.bundle.write(case_dir / "extracted.cir")
        run = run_ngspice_checked(
            deck, case_dir / "run", expected_stop_s=extracted.bundle.expected_stop_s, timeout=60
        )
        if not run.ok:
            raise RuntimeError(f"Case B simulation failed at Vin={vin} V: {run.diagnostic}")
        window = extract_steady_window(read_raw(run.waveform), fsw_hz)
        ripple = analyze_ripple(window)
        cond = classify_conduction(window)
        sw = analyze_switch_node(window, vin_v=vin)
        power = compute_efficiency(window, extracted.bundle, 0.9)
        results.append(
            CaseBPointMetrics(
                vin_v=vin,
                iout_a=iout_a,
                steady_converged=window.steady_converged,
                vout_avg_v=window.vout_avg_v,
                vout_ripple_pp_v=window.vout_ripple_pp_v,
                il_ripple_pp_a=window.il_ripple_pp_a,
                il_ripple_ratio=window.il_ripple_pp_a / iout_a if iout_a > 0 else 0.0,
                v_sw_max_v=sw.v_sw_max_v,
                esr_est_ohm=ripple.esr_est_ohm,
                c_eff_est_f=ripple.c_eff_est_f,
                ripple_dominant_cause=ripple.ripple_dominant_cause,
                conduction_mode=cond.conduction_mode,
                efficiency_sim=power.efficiency_sim,
                netlist_rel=deck.relative_to(out_root).as_posix(),
                raw_rel=run.waveform.relative_to(out_root).as_posix(),
            )
        )
    return results


def _render_markdown(report: CaseBReport) -> str:
    lines = [
        f"# PowerPilot 案例 B 故障诊断与副本复验报告（`{report.fault_kind}`）",
        "",
        f"- 基线原件：`{report.baseline_project}`（SHA-256 未改：`{report.baseline_untouched}`）",
        f"- 官方 CLI 校验：故障副本 `{report.fault_cli_ok}` / 修复副本 `{report.repaired_cli_ok}`（均 `error == 0`）",
        f"- BOM 一致性：故障副本 `{report.fault_bom_check.ok}` / 修复副本 `{report.repaired_bom_check.ok}`",
        f"- 拓扑网络变动：故障注入 `{report.fault_net_topology_changed}` / 修复回写 `{report.repair_net_topology_changed}`",
        f"- 故障复现：`{report.fault_reproduced}` | 总结判定：**{report.verdict}**",
        "",
        "## 物理归因与定向修复依据",
        f"- 诊断结论：{report.diagnosis_summary}",
        f"- 修复方案：{report.repair_plan}",
        "",
        "## 9 / 12 / 16 V 修复前后成对复验矩阵",
        "",
        "| Vin (V) | 故障纹波 (mV pp) | 修复纹波 (mV pp) | 纹波降幅 (%) | 故障电感纹波 (A pp) | 修复电感纹波 (A pp) | 故障归因 | 修复归因 | 纹波 ≤ 50 mV |",
        "| :---: | :---: | :---: | :---: | :---: | :---: | :--- | :--- | :---: |",
    ]
    for row in report.paired_matrix:
        lines.append(
            f"| {row.vin_v:g} | {row.fault_vout_ripple_mv:.2f} | {row.repaired_vout_ripple_mv:.2f} | "
            f"{row.vout_ripple_reduction_pct:.1f}% | {row.fault_il_ripple_a:.3f} | "
            f"{row.repaired_il_ripple_a:.3f} | `{row.fault_cause}` | `{row.repaired_cause}` | "
            f"{'PASS' if row.vout_ripple_pass_after else 'FAIL'} |"
        )
    lines.append("")
    return "\n".join(lines)


def default_case_b_dir() -> Path:
    return Path("runs/phase4_case_b") / datetime.now().strftime("%Y%m%d_%H%M%S_%f")


def run_case_b_workflow(
    baseline_project: Path = DEFAULT_BASELINE_TEMPLATE,
    out_dir: Path | None = None,
    *,
    fault_kind: FaultKind = "high_esr",
    vin_points: tuple[float, ...] = (9.0, 12.0, 16.0),
    iout_a: float = 3.0,
    vout_v: float = 5.0,
    fsw_hz: float = 200e3,
) -> CaseBReport:
    """Execute the complete Case B closed loop without touching the baseline template."""
    baseline = Path(baseline_project).resolve(strict=True)
    base_hashes = snapshot_project_hashes(baseline)
    out = (Path(out_dir) if out_dir is not None else default_case_b_dir()).resolve()
    out.mkdir(parents=True, exist_ok=True)

    fault_edits, repair_edits, diag_text, repair_plan = _fault_and_repair_edits(fault_kind)

    fault_edit_res = edit_eprj3_copy(
        baseline,
        out / "fault_project",
        fault_edits,
        new_project_name=f"case_b_fault_{fault_kind}",
        write_diff_json=out / "fault_injection_diff.json",
    )
    fault_bom = export_bom(fault_edit_res.copy_dir, out / "bom", stem="fault_bom")
    fault_bom_check = verify_bom_consistency(fault_edit_res.copy_dir, fault_bom.csv_path)

    fault_points = _sim_project_points(
        fault_edit_res.copy_dir,
        out / "sim_fault",
        out,
        vin_points,
        iout_a=iout_a,
        vout_v=vout_v,
        fsw_hz=fsw_hz,
    )

    repair_edit_res = edit_eprj3_copy(
        fault_edit_res.copy_dir,
        out / "repaired_project",
        repair_edits,
        new_project_name=f"case_b_repaired_{fault_kind}",
        write_diff_json=out / "repair_diff.json",
    )
    repaired_bom = export_bom(repair_edit_res.copy_dir, out / "bom", stem="repaired_bom")
    repaired_bom_check = verify_bom_consistency(repair_edit_res.copy_dir, repaired_bom.csv_path)

    repaired_points = _sim_project_points(
        repair_edit_res.copy_dir,
        out / "sim_repaired",
        out,
        vin_points,
        iout_a=iout_a,
        vout_v=vout_v,
        fsw_hz=fsw_hz,
    )

    paired: list[CaseBPairedDelta] = []
    for fp, rp in zip(fault_points, repaired_points, strict=True):
        f_mv = fp.vout_ripple_pp_v * 1e3
        r_mv = rp.vout_ripple_pp_v * 1e3
        red = 100.0 * (f_mv - r_mv) / f_mv if f_mv > 0 else 0.0
        paired.append(
            CaseBPairedDelta(
                vin_v=fp.vin_v,
                fault_vout_ripple_mv=f_mv,
                repaired_vout_ripple_mv=r_mv,
                vout_ripple_reduction_pct=red,
                fault_il_ripple_a=fp.il_ripple_pp_a,
                repaired_il_ripple_a=rp.il_ripple_pp_a,
                fault_cause=fp.ripple_dominant_cause,
                repaired_cause=rp.ripple_dominant_cause,
                vout_ripple_pass_after=r_mv <= 50.0,
            )
        )

    if fault_kind == "low_inductance":
        fault_reproduced = any(fp.il_ripple_pp_a > 1.05 for fp in fault_points)
    else:
        fault_reproduced = any(fp.vout_ripple_pp_v > 0.05 for fp in fault_points)

    baseline_ok = verify_project_hashes(baseline, base_hashes)
    all_ripple_pass = all(row.vout_ripple_pass_after for row in paired)
    all_improved = all(row.vout_ripple_reduction_pct > 10.0 for row in paired)
    if not fault_reproduced:
        verdict: Literal["修复通过", "改善未达标", "未复现"] = "未复现"
    elif (
        all_ripple_pass
        and all_improved
        and baseline_ok
        and fault_edit_res.validation.ok
        and repair_edit_res.validation.ok
        and fault_bom_check.ok
        and repaired_bom_check.ok
    ):
        verdict = "修复通过"
    else:
        verdict = "改善未达标"

    report = CaseBReport(
        fault_kind=fault_kind,
        baseline_project=baseline.name,
        baseline_untouched=baseline_ok,
        fault_cli_ok=fault_edit_res.validation.ok,
        repaired_cli_ok=repair_edit_res.validation.ok,
        fault_bom_check=fault_bom_check,
        repaired_bom_check=repaired_bom_check,
        fault_net_topology_changed=fault_edit_res.diff.net_topology_changed,
        repair_net_topology_changed=repair_edit_res.diff.net_topology_changed,
        fault_reproduced=fault_reproduced,
        diagnosis_summary=diag_text,
        repair_plan=repair_plan,
        verdict=verdict,
        fault_points=fault_points,
        repaired_points=repaired_points,
        paired_matrix=paired,
        report_json="case_b_report.json",
        report_md="case_b_report.md",
    )
    (out / "case_b_report.json").write_text(report.model_dump_json(indent=2), encoding="utf-8")
    (out / "case_b_report.md").write_text(_render_markdown(report), encoding="utf-8")
    return report
