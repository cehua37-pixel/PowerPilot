"""Dual-format (JSON + Chinese engineering Markdown) calculation report generator."""

from __future__ import annotations

import json
from pathlib import Path

from powerpilot.design.catalog import CatalogComponentBase
from powerpilot.design.engine import BuckDesignResult


def _esc_md(text: str) -> str:
    """Escape pipe characters and newlines for clean GitHub-Flavored Markdown table cells."""
    return text.replace("|", "\\|").replace("\n", " ")


def _fmt_lcsc(part: CatalogComponentBase) -> str:
    return part.lcsc if part.lcsc is not None else "未绑定(模板估算)"


def _fmt_est_fields(part: CatalogComponentBase) -> str:
    return ", ".join(part.estimated_fields) if part.estimated_fields else "无"


def _fmt_pct(ratio: float) -> str:
    return f"{ratio * 100.0:.2f}%"


def _fmt_margin(margin_ratio: float | None) -> str:
    if margin_ratio is None:
        return "—"
    return f"{margin_ratio * 100.0:+.2f}%"


def render_design_markdown(result: BuckDesignResult) -> str:
    """Render a traceable Chinese engineering Markdown calculation sheet from BuckDesignResult."""
    spec = result.spec
    op = result.operating_points
    ind = result.inductor
    cout = result.output_capacitor
    cin = result.input_capacitor
    mos = result.mosfets
    loss = result.losses
    audit = result.margins

    vin_pts = spec.resolved_vin_points()
    vin_pts_str = " / ".join(f"{v:.3g} V" for v in vin_pts)
    period_s = 1.0 / spec.fsw_hz
    vin_ripple_max_v = spec.resolved_vin_ripple_max_v()

    lines: list[str] = [
        "# PowerPilot 同步 Buck 功率级设计计算书",
        "",
        f"- **Schema 版本**：`{result.schema_version}`",
        (
            f"- **总体校核状态**：`{audit.overall_status}`"
            f"（纯电气/模式状态：`{audit.overall_electrical_status}`；"
            f"PASS={audit.pass_count}，WARN={audit.warn_count}，FAIL={audit.fail_count}）"
        ),
        (
            f"- **核心工况摘要**：输入 `{spec.vin_min_v:.3g}～{spec.vin_max_v:.3g} V`"
            f"（标称 `{spec.vin_nom_v:.3g} V`），输出 `{spec.vout_v:.3g} V / {spec.iout_max_a:.3g} A`"
            f"（`{loss.p_out_w:.2f} W`），开关频率 `{spec.fsw_hz:.0f} Hz ({spec.fsw_hz / 1e3:.1f} kHz)`"
        ),
        (
            f"- **建模效率摘要**：标称点 `{_fmt_pct(loss.nominal_efficiency_modeled)}`，"
            f"全输入最坏点 `{_fmt_pct(loss.worst_efficiency_modeled)}`"
            f"（@ `{loss.worst_efficiency_vin_v:.3g} V`，为未计入驱动与板级寄生的功率级上界估计）"
        ),
        "",
        "## 1. 设计输入条件与指标约束",
        "",
        "| 参数项 | SI 基本单位值 | 工程常用表示 | 说明 |",
        "| --- | --- | --- | --- |",
        (
            f"| 输入电压范围 (`vin_min_v` / `vin_nom_v` / `vin_max_v`) | "
            f"`{spec.vin_min_v:.6g} / {spec.vin_nom_v:.6g} / {spec.vin_max_v:.6g} V` | "
            f"{spec.vin_min_v:.3g}～{spec.vin_max_v:.3g} V（标称 {spec.vin_nom_v:.3g} V） | "
            f"离散覆盖点：{vin_pts_str} |"
        ),
        (
            f"| 输出电压与直流精度 (`vout_v`, `vout_dc_tolerance_ratio`) | "
            f"`{spec.vout_v:.6g} V`, `{spec.vout_dc_tolerance_ratio:.6g}` | "
            f"{spec.vout_v:.3g} V ±{spec.vout_dc_tolerance_ratio * 100.0:.2f}% | "
            f"闭环目标带 {spec.vout_v * (1.0 - spec.vout_dc_tolerance_ratio):.3f}～"
            f"{spec.vout_v * (1.0 + spec.vout_dc_tolerance_ratio):.3f} V |"
        ),
        (
            f"| 负载电流 (`iout_max_a`, `iout_min_a`) | "
            f"`{spec.iout_max_a:.6g} A`, `{spec.iout_min_a:.6g} A` | "
            f"满载 {spec.iout_max_a:.3g} A（{loss.p_out_w:.2f} W），轻载 {spec.iout_min_a:.3g} A | "
            "满载须处于 CCM，轻载检查 CCM/DCM/FCCM 边界 |"
        ),
        (
            f"| 开关频率与周期 (`fsw_hz`) | "
            f"`{spec.fsw_hz:.6g} Hz`（周期 `{period_s:.6e} s`） | "
            f"{spec.fsw_hz / 1e3:.2f} kHz（周期 {period_s * 1e6:.3f} µs） | 固定开关频率 |"
        ),
        (
            f"| 输出纹波上限 (`vout_ripple_max_v`) | "
            f"`{spec.vout_ripple_max_v:.6g} V` | "
            f"{spec.vout_ripple_max_v * 1e3:.2f} mV pp | "
            f"ESR 预算占比 {spec.esr_ripple_share_ratio * 100.0:.1f}% / "
            f"容性占比 {(1.0 - spec.esr_ripple_share_ratio) * 100.0:.1f}% |"
        ),
        (
            f"| 输入纹波上限 (`vin_ripple_max_v`) | "
            f"`{vin_ripple_max_v:.6g} V` | "
            f"{vin_ripple_max_v * 1e3:.1f} mV pp | "
            f"ESR 占比 {spec.vin_esr_ripple_share_ratio * 100.0:.1f}% / "
            f"容性占比 {(1.0 - spec.vin_esr_ripple_share_ratio) * 100.0:.1f}% |"
        ),
        (
            f"| 电感电流纹波比 (`min / target / max`) | "
            f"`{spec.inductor_ripple_ratio_min:.4g} / {spec.inductor_ripple_ratio_target:.4g} / "
            f"{spec.inductor_ripple_ratio_max:.4g}` | "
            f"{spec.inductor_ripple_ratio_min * 100.0:.1f}% / "
            f"{spec.inductor_ripple_ratio_target * 100.0:.1f}% / "
            f"{spec.inductor_ripple_ratio_max * 100.0:.1f}% | "
            f"标称点目标 {spec.inductor_ripple_ratio_target * spec.iout_max_a:.3f} A pp |"
        ),
        (
            f"| 满载效率目标 (`target_efficiency_min`) | "
            f"`{spec.target_efficiency_min:.6g}` | "
            f"≥ {spec.target_efficiency_min * 100.0:.1f}% | 全输入点最坏值核算 |"
        ),
        (
            f"| 双向负载阶跃参考 | "
            f"`{spec.iout_step_low_a:.4g} ↔ {spec.iout_step_high_a:.4g} A`，"
            f"`±{spec.vout_step_overshoot_max_ratio:.4g}`，"
            f"`{spec.load_step_edge_s:.3e} s` / `{spec.load_step_recovery_max_s:.3e} s` | "
            f"{spec.iout_step_low_a:.3g} A ↔ {spec.iout_step_high_a:.3g} A，"
            f"±{spec.vout_step_overshoot_max_ratio * 100.0:.1f}%，"
            f"边沿 {spec.load_step_edge_s * 1e6:.2f} µs，恢复 ≤ {spec.load_step_recovery_max_s * 1e6:.1f} µs | "
            "闭环瞬态将于阶段 5 补偿仿真复验 |"
        ),
        "",
        "### 降额策略阈值 (`DeratingPolicy`)",
        "",
        "| 校核对象 | WARN 阈值 | FAIL 阈值 |",
        "| --- | --- | --- |",
        (
            f"| MOSFET Vds（计振铃） | {spec.derating.mosfet_vds_warn_ratio:.2f} | "
            f"{spec.derating.mosfet_vds_fail_ratio:.2f} |"
        ),
        (
            f"| MOSFET Id RMS | {spec.derating.mosfet_id_rms_warn_ratio:.2f} | "
            f"{spec.derating.mosfet_id_rms_fail_ratio:.2f} |"
        ),
        (
            f"| 电感饱和电流 Isat（计负容差峰值） | {spec.derating.inductor_isat_warn_ratio:.2f} | "
            f"{spec.derating.inductor_isat_fail_ratio:.2f} |"
        ),
        (
            f"| 电感温升电流 Irms | {spec.derating.inductor_irms_warn_ratio:.2f} | "
            f"{spec.derating.inductor_irms_fail_ratio:.2f} |"
        ),
        (
            f"| 电容耐压 | {spec.derating.cap_voltage_warn_ratio:.2f} | "
            f"{spec.derating.cap_voltage_fail_ratio:.2f} |"
        ),
        (
            f"| 电容 RMS 纹波电流 | {spec.derating.cap_ripple_warn_ratio:.2f} | "
            f"{spec.derating.cap_ripple_fail_ratio:.2f} |"
        ),
        "",
        "## 2. 模型假设与未计入损耗边界",
        "",
        "### 关键建模参数 (`BuckModelAssumptions`)",
        "",
        f"- 环境温度 / 最大结温：`{spec.assumptions.ambient_temp_c:.1f} °C` / `{spec.assumptions.max_junction_temp_c:.1f} °C`",
        f"- 栅极驱动电压 `vdrive_v`：`{spec.assumptions.vdrive_v:.3g} V`",
        (
            f"- 死区时间：`dead_time_hl_s = {spec.assumptions.dead_time_hl_s:.3e} s "
            f"({spec.assumptions.dead_time_hl_s * 1e9:.1f} ns)`，"
            f"`dead_time_lh_s = {spec.assumptions.dead_time_lh_s:.3e} s "
            f"({spec.assumptions.dead_time_lh_s * 1e9:.1f} ns)`"
        ),
        f"- 开关节点振铃系数 `sw_ringing_factor`：`{spec.assumptions.sw_ringing_factor:.2f}x`",
        (
            f"- 热态导通电阻系数 `rds_on_temp_factor`：`{spec.assumptions.rds_on_temp_factor:.2f}x`"
            f"（HS 热态 `{loss.r_ds_on_hs_hot_ohm * 1e3:.2f} mΩ`，LS 热态 `{loss.r_ds_on_ls_hot_ohm * 1e3:.2f} mΩ`）"
        ),
        (
            f"- 轻载调制口径 `synchronous_forced_pwm`：`{spec.assumptions.synchronous_forced_pwm}`"
            + (
                "（同步强制 PWM / FCCM：低于临界电流时电感电流允许反向，保持 CCM 伏秒占空比）"
                if spec.assumptions.synchronous_forced_pwm
                else "（非同步/二极管仿真：低于临界电流时电流钳位至 0 A 并进入真 DCM）"
            )
        ),
        f"- 电感铁损近似说明：{_esc_md(loss.core_loss_model_note)}",
        "",
        "### 稳态与损耗模型假设",
        "",
    ]

    for item in [*op.model_assumptions, *loss.model_assumptions]:
        lines.append(f"- {item}")

    lines.extend(
        [
            "",
            "### 尚未计入 `p_loss_modeled_total_w` 的损耗边界（实板效率必然低于已建模上界）",
            "",
        ]
    )
    for boundary in loss.unmodeled_loss_boundaries:
        lines.append(f"- {boundary}")

    lines.extend(
        [
            "",
            "## 3. 多输入点占空比、电感纹波与 CCM/DCM 边界",
            "",
            (
                "关键解析公式（采用最终闭环耦合寄生参数 "
                f"`L = {op.inductance_h:.6e} H ({op.inductance_h * 1e6:.2f} µH)`、"
                f"`R_DCR = {op.parasitics.r_dcr_ohm * 1e3:.2f} mΩ`、"
                f"`R_ds_on_hs(hot) = {op.parasitics.r_ds_on_hs_ohm * 1e3:.2f} mΩ`、"
                f"`R_ds_on_ls(hot) = {op.parasitics.r_ds_on_ls_ohm * 1e3:.2f} mΩ`）："
            ),
            "",
            "- 理想占空比：`D_ideal = Vout / Vin`",
            "- 计压降伏秒平衡占空比：`D_loss = (Vout + Iout_max * (R_DCR + R_ds_on_ls)) / (Vin - Iout_max * (R_ds_on_hs - R_ds_on_ls))`",
            "- 电感峰峰值纹波电流：`dIL = (Vout + Iout_max * (R_DCR + R_ds_on_ls)) * (1 - D_loss) / (fsw * L)`",
            "- 电感 RMS 电流：`IL_rms = sqrt(Iout_max^2 + dIL^2 / 12)`；CCM 临界电流：`I_crit = dIL / 2`",
            "",
            "| Vin (V) | 标称 | D_ideal | D_loss | dIL (A pp) | 纹波比 | IL_pk (A) | IL_val (A) | IL_rms (A) | I_crit (A) | 满载模式 | 轻载模式 |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
    )

    for pt in op.points:
        nom_mark = "是" if pt.is_nominal else "否"
        lines.append(
            f"| {pt.vin_v:.3g} | {nom_mark} | {pt.duty_ideal:.5f} | {pt.duty_loss:.5f} | "
            f"{pt.il_ripple_a:.4f} | {_fmt_pct(pt.il_ripple_ratio)} | {pt.il_peak_a:.4f} | "
            f"{pt.il_valley_a:.4f} | {pt.il_rms_a:.4f} | {pt.i_crit_ccm_a:.4f} | "
            f"`{pt.full_load_mode}` | `{pt.min_load_mode}` |"
        )

    lines.extend(
        [
            "",
            (
                f"- **最坏占空比点**：`Vin = {op.max_duty_vin_v:.3g} V`"
                f"（`D_loss = {op.max_duty_point.duty_loss:.5f}`）"
            ),
            (
                f"- **最坏电感纹波与峰值电流点**：`Vin = {op.max_il_ripple_vin_v:.3g} V`"
                f"（`dIL = {op.max_il_ripple_point.il_ripple_a:.4f} A pp`，"
                f"`IL_pk(nom L) = {op.max_il_peak_point.il_peak_a:.4f} A`）"
            ),
            "",
            "## 4. 功率级解析目标与标称器件选型建议",
            "",
            "### 4.1 功率电感 (`InductorSizingResult`)",
            "",
            (
                f"- 标称目标电感 `l_target_nom_h`：`{ind.l_target_nom_h:.6e} H` "
                f"（`{ind.l_target_nom_h * 1e6:.2f} µH`）；"
                f"纹波带允许区间 `[{ind.l_min_for_ripple_max_h * 1e6:.2f}, "
                f"{ind.l_max_for_ripple_min_h * 1e6:.2f}] µH`"
            ),
            (
                f"- E24 标称对齐：最近值 `{ind.e24_nearest_h * 1e6:.2g} µH`，"
                f"向上取整 `{ind.e24_next_up_h * 1e6:.2g} µH`"
            ),
            (
                f"- 实选电感：`{ind.selected.part_id}`（`{ind.selected.inductance_h * 1e6:.3g} µH ±"
                f"{ind.selected.tolerance_ratio * 100.0:.0f}%`，DCR `{ind.selected.dcr_ohm * 1e3:.1f} mΩ`，"
                f"Isat `{ind.selected.i_sat_a:.2f} A`，Irms `{ind.selected.i_rms_a:.2f} A`，"
                f"选型来源 `{ind.selection_source}`）"
            ),
            (
                f"- 实算应力：标称纹波 `{ind.il_ripple_nom_a:.4f} A pp`（`{_fmt_pct(ind.il_ripple_nom_ratio)}`），"
                f"最坏纹波 `{ind.il_ripple_worst_a:.4f} A pp`（@ `{ind.il_ripple_worst_vin_v:.3g} V`），"
                f"标称 L 峰值 `{ind.il_peak_worst_nom_l_a:.3f} A`，"
                f"**计及负容差最坏峰值 `{ind.il_peak_worst_tol_a:.3f} A`**"
                f"（Isat 利用率 `{_fmt_pct(ind.i_sat_utilization_ratio)}`），"
                f"最坏 RMS `{ind.il_rms_worst_a:.3f} A`"
                f"（Irms 利用率 `{_fmt_pct(ind.i_rms_utilization_ratio)}`）"
            ),
        ]
    )
    for note in ind.selection_notes:
        lines.append(f"  - 选型说明：{note}")

    lines.extend(
        [
            "",
            "### 4.2 输出电容 (`OutputCapSizingResult`)",
            "",
            (
                f"- 纹波预算拆解：ESR 预算 `{cout.v_ripple_esr_budget_v * 1e3:.2f} mV pp` → "
                f"`esr_max_ohm = {cout.esr_max_ohm:.6f} Ω ({cout.esr_max_ohm * 1e3:.2f} mΩ)`；"
                f"容性预算 `{cout.v_ripple_cap_budget_v * 1e3:.2f} mV pp` → "
                f"`c_min_ripple_f = {cout.c_min_ripple_f:.6e} F ({cout.c_min_ripple_f * 1e6:.2f} µF)`"
            ),
            (
                f"- 开环动态能量参考容值 `c_dyn_energy_ref_f`：`{cout.c_dyn_energy_ref_f:.6e} F` "
                f"（`{cout.c_dyn_energy_ref_f * 1e6:.2f} µF`）—— {cout.c_dyn_energy_ref_note}"
            ),
            (
                f"- 实选方案：`{cout.n_parallel}x {cout.selected.part_id}`"
                f"（介质 `{cout.selected.dielectric_type}`，额定 `{cout.selected.voltage_rated_v:.3g} V`，"
                f"在 `Vout={spec.vout_v:.3g} V` 下 DC 偏压系数 `{cout.dc_bias_factor:.3f}`，"
                f"总有效容值 `{cout.c_eff_total_f * 1e6:.2f} µF`，等效总 ESR `{cout.esr_eff_total_ohm * 1e3:.2f} mΩ`，"
                f"总额定纹波电流 `{cout.i_rms_rated_total_a:.2f} A`，来源 `{cout.selection_source}`）"
            ),
            (
                f"- 实算纹波：容性分量 `{cout.v_ripple_cap_actual_v * 1e3:.2f} mV pp` + "
                f"ESR 分量 `{cout.v_ripple_esr_actual_v * 1e3:.2f} mV pp` → "
                f"**保守线性上界 `{cout.v_ripple_sum_upper_v * 1e3:.2f} mV pp`**，"
                f"**精确分段 RC 解析值 `{cout.v_ripple_exact_rc_v * 1e3:.2f} mV pp`**"
                f"（@ `{cout.v_ripple_exact_rc_vin_v:.3g} V`）；"
                f"最坏 RMS 电流 `{cout.i_cout_rms_worst_a:.4f} A`"
            ),
            f"- 相位差说明：{cout.ripple_phase_note}",
        ]
    )
    for note in cout.selection_notes:
        lines.append(f"  - 选型说明：{note}")

    d05_summary = (
        f"跨过 `D = 0.5`（已自动补算 `Vin = {cin.vin_d05_v:.3f} V` 处 "
        f"`I_cin_rms = {cin.i_cin_rms_d05_a:.4f} A`）"
        if cin.worst_case_includes_d05
        and cin.vin_d05_v is not None
        and cin.i_cin_rms_d05_a is not None
        else "未跨过 `D = 0.5`（最坏点位于最接近 `0.5` 的离散输入点）"
    )
    lines.extend(
        [
            "",
            "### 4.3 输入电容 (`InputCapSizingResult`)",
            "",
            f"- 宽输入 `D = 0.5` 最坏点专项核查：{d05_summary}",
            (
                f"- 全局最坏输入电容 RMS 电流：`{cin.i_cin_rms_worst_a:.4f} A`"
                f"（@ `Vin = {cin.i_cin_rms_worst_vin_v:.3f} V`，`d_worst_for_cin = {cin.d_worst_for_cin:.4f}`）"
            ),
            (
                f"- 解析下限：`c_in_min_f = {cin.c_in_min_f:.6e} F ({cin.c_in_min_f * 1e6:.2f} µF)`，"
                f"`esr_in_max_ohm = {cin.esr_in_max_ohm:.6f} Ω ({cin.esr_in_max_ohm * 1e3:.2f} mΩ)`"
                f"（按峰值电流 `{cin.il_peak_ref_a:.3f} A` 计）"
            ),
            (
                f"- 实选方案：`{cin.n_parallel}x {cin.selected.part_id}`"
                f"（介质 `{cin.selected.dielectric_type}`，额定 `{cin.selected.voltage_rated_v:.3g} V`，"
                f"在 `Vin_max={spec.vin_max_v:.3g} V` 下耐压利用率 `{_fmt_pct(cin.voltage_utilization_ratio)}`，"
                f"DC 偏压系数 `{cin.dc_bias_factor_at_vin_max:.3f}`，"
                f"总有效容值 `{cin.c_eff_total_at_vin_max_f * 1e6:.2f} µF`，"
                f"等效总 ESR `{cin.esr_eff_total_ohm * 1e3:.2f} mΩ`，"
                f"总额定纹波电流 `{cin.i_rms_rated_total_a:.2f} A` / 利用率 "
                f"`{_fmt_pct(cin.ripple_current_utilization_ratio)}`，"
                f"纹波上界 `{cin.v_in_ripple_sum_upper_v * 1e3:.1f} mV pp` vs 限值 "
                f"`{cin.vin_ripple_max_v * 1e3:.1f} mV pp`，来源 `{cin.selection_source}`）"
            ),
        ]
    )
    for note in cin.selection_notes:
        lines.append(f"  - 选型说明：{note}")

    lines.extend(
        [
            "",
            "### 4.4 上下桥 MOSFET (`MosfetSizingResult`)",
            "",
            (
                f"- 电压应力：理想最大 `Vds = {mos.v_ds_ideal_max_v:.3g} V`，"
                f"计振铃 `Vds_ring = {mos.v_ds_with_ringing_v:.2f} V`"
                f"（振铃系数 `{spec.assumptions.sw_ringing_factor:.2f}x`）"
            ),
            (
                f"- 电流应力：高边最坏 RMS `{mos.i_hs_rms_worst_a:.4f} A`（@ `{mos.i_hs_rms_worst_vin_v:.3g} V`），"
                f"低边最坏 RMS `{mos.i_ls_rms_worst_a:.4f} A`（@ `{mos.i_ls_rms_worst_vin_v:.3g} V`），"
                f"漏极峰值（计容差）`{mos.i_d_peak_worst_a:.3f} A`（标称 L `{mos.i_d_peak_worst_nom_l_a:.3f} A`）"
            ),
            (
                f"- 高边选型：`{mos.high_side.selected.part_id}`（`{mos.high_side.selected.v_ds_max_v:.3g} V / "
                f"{mos.high_side.selected.i_d_cont_a:.3g} A / {mos.high_side.selected.r_ds_on_ohm * 1e3:.1f} mΩ / "
                f"Qg={mos.high_side.selected.q_g_c * 1e9:.1f} nC`，"
                f"Vds 利用率 `{_fmt_pct(mos.high_side.v_ds_utilization_ratio)}`，"
                f"Id RMS 利用率 `{_fmt_pct(mos.high_side.i_d_rms_utilization_ratio)}`，"
                f"来源 `{mos.high_side.selection_source}`）"
            ),
            (
                f"- 低边选型：`{mos.low_side.selected.part_id}`（`{mos.low_side.selected.v_ds_max_v:.3g} V / "
                f"{mos.low_side.selected.i_d_cont_a:.3g} A / {mos.low_side.selected.r_ds_on_ohm * 1e3:.1f} mΩ / "
                f"Qg={mos.low_side.selected.q_g_c * 1e9:.1f} nC`，"
                f"Vds 利用率 `{_fmt_pct(mos.low_side.v_ds_utilization_ratio)}`，"
                f"Id RMS 利用率 `{_fmt_pct(mos.low_side.i_d_rms_utilization_ratio)}`，"
                f"来源 `{mos.low_side.selection_source}`）"
            ),
            "",
            "### 4.5 器件溯源与估算字段披露表（防编造审计）",
            "",
            "| 角色 | 数量 | `part_id` | 名称 / 封装 | `lcsc` | `data_origin` | `estimated_fields` | `source_note` |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
    )

    provenance_rows: list[tuple[str, int, CatalogComponentBase]] = [
        ("功率电感 L", 1, ind.selected),
        ("输出电容 Cout", cout.n_parallel, cout.selected),
        ("输入电容 Cin", cin.n_parallel, cin.selected),
        ("高边开关管 Q_HS", 1, mos.high_side.selected),
        ("低边同步管 Q_LS", 1, mos.low_side.selected),
    ]
    for role_label, qty, part in provenance_rows:
        lines.append(
            f"| {role_label} | {qty} | `{part.part_id}` | "
            f"{_esc_md(part.name)} (`{_esc_md(part.footprint)}`) | "
            f"`{_fmt_lcsc(part)}` | `{part.data_origin}` | "
            f"`{_esc_md(_fmt_est_fields(part))}` | {_esc_md(part.source_note)} |"
        )

    lines.extend(
        [
            "",
            "## 5. 分项损耗拆解与建模效率",
            "",
            "| Vin (V) | HS 导通 (mW) | LS 导通 (mW) | HS 开关 (mW) | LS 开关 (mW) | 死区体二极管 (mW) | 电感铜损 (mW) | 电感近似铁损 (mW) | Cout ESR (mW) | Cin ESR (mW) | 已建模总损 (mW) | 输出功率 (W) | 建模效率上界 |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
    )

    for pt in loss.points:
        lines.append(
            f"| {pt.vin_v:.3g} | {pt.p_mosfet_hs_cond_w * 1e3:.2f} | "
            f"{pt.p_mosfet_ls_cond_w * 1e3:.2f} | {pt.p_mosfet_hs_sw_w * 1e3:.2f} | "
            f"{pt.p_mosfet_ls_sw_w * 1e3:.2f} | {pt.p_dead_time_ls_w * 1e3:.2f} | "
            f"{pt.p_inductor_copper_w * 1e3:.2f} | {pt.p_inductor_core_approx_w * 1e3:.2f} | "
            f"{pt.p_cout_esr_w * 1e3:.2f} | {pt.p_cin_esr_w * 1e3:.2f} | "
            f"{pt.p_loss_modeled_total_w * 1e3:.2f} | {pt.p_out_w:.2f} | "
            f"{_fmt_pct(pt.efficiency_modeled)} |"
        )

    lines.extend(
        [
            "",
            (
                f"- **标称点建模效率**：`{_fmt_pct(loss.nominal_efficiency_modeled)}`"
                f"（总损耗 `{loss.nominal_loss_total_w * 1e3:.2f} mW`）"
            ),
            (
                f"- **全输入最坏建模效率**：`{_fmt_pct(loss.worst_efficiency_modeled)}`"
                f"（@ `Vin = {loss.worst_efficiency_vin_v:.3g} V`，"
                f"最大建模总损耗 `{loss.worst_loss_total_w * 1e3:.2f} mW` @ "
                f"`{loss.worst_loss_vin_v:.3g} V`）"
            ),
            (
                f"- **独立参考项（未计入上表已建模总损耗）**：栅极驱动参考损耗 "
                f"`p_gate_drive_ref_w = {loss.p_gate_drive_ref_w:.6e} W "
                f"({loss.p_gate_drive_ref_w * 1e3:.2f} mW)` = `(Qg_hs + Qg_ls) * Vdrive * fsw`。"
            ),
            "",
            "## 6. 降额与设计裕量校核预警表",
            "",
            (
                f"- **汇总结果**：`overall_status = {audit.overall_status}` | "
                f"`overall_electrical_status = {audit.overall_electrical_status}` | "
                f"**PASS={audit.pass_count}** / **WARN={audit.warn_count}** / **FAIL={audit.fail_count}**"
            ),
            f"- **聚合规则**：{audit.status_aggregation_rule}",
            "",
            "| 校核项 (`check_id`) | 分类 | 状态 | 计算值 | 限值 | 单位 | 裕量比 | 最坏 Vin (V) | 详细说明 | 整改建议 |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
    )

    for chk in audit.checks:
        vin_col = f"{chk.worst_vin_v:.3g}" if chk.worst_vin_v is not None else "—"
        rec_col = _esc_md(chk.recommendation) if chk.recommendation is not None else "—"
        lines.append(
            f"| `{chk.check_id}` | `{chk.category}` | **{chk.severity}** | "
            f"`{chk.actual_value:.5g}` | `{chk.limit_value:.5g}` | `{chk.unit}` | "
            f"{_fmt_margin(chk.margin_ratio)} | {vin_col} | "
            f"{_esc_md(chk.message)} | {rec_col} |"
        )

    lines.append("")
    return "\n".join(lines)


def write_design_report(
    result: BuckDesignResult,
    output_dir: str | Path,
) -> tuple[Path, Path]:
    """Write strict JSON and Chinese engineering Markdown reports into output_dir."""
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    json_path = (out_dir / "design_report.json").resolve()
    md_path = (out_dir / "design_report.md").resolve()

    json_payload = json.dumps(
        result.model_dump(mode="json"),
        indent=2,
        ensure_ascii=False,
        allow_nan=False,
    )
    json_path.write_text(json_payload + "\n", encoding="utf-8")
    md_path.write_text(render_design_markdown(result), encoding="utf-8")
    return json_path, md_path
