"""Compare two independently executed copies of one immutable Buck deck."""

from pathlib import Path
from typing import Literal

from powerpilot.design import BuckDesignResult
from powerpilot.design.operating_point import _compute_lossy_duty
from powerpilot.design.sizing import _exact_piecewise_rc_ripple_v
from powerpilot.simulation.batch import (
    SimulationCaseRecord,
    SimulationCaseSpec,
    _Record,
    _run_batch_at,
    _write,
)
from powerpilot.simulation.netlist_builder import (
    BuckSimParams,
    Fidelity,
    build_ideal_buck_netlist,
    build_parasitic_buck_netlist,
)

# Percent limits. Peak SW voltage and efficiency have different modeling
# boundaries from theory and are reported separately as diagnostics.
_LIMITS = {"vout_avg_v": 0.5, "il_avg_a": 0.5, "il_ripple_pp_a": 3.0, "vout_ripple_pp_v": 5.0}


class Comparison(_Record):
    theory: float | None
    ngspice: float | None
    ltspice: float | None
    ng_vs_lt_abs: float | None
    ng_vs_lt_pct: float | None
    ng_vs_theory_abs: float | None
    ng_vs_theory_pct: float | None
    limit_pct: float | None
    agreement_pass: bool | None


class CrossVerifyResult(_Record):
    mode: Fidelity
    vin_v: float
    iout_a: float
    control_mode: Literal["open_loop"] = "open_loop"
    can_claim_hardware_efficiency_pass: Literal[False] = False
    ngspice: SimulationCaseRecord
    ltspice: SimulationCaseRecord | None
    ltspice_skipped: bool
    identical_inputs: bool | None
    comparisons: dict[str, Comparison]
    agreement_pass: bool | None
    notes: list[str]


def theory_at(design: BuckDesignResult, p: BuckSimParams) -> dict[str, float | None]:
    """Evaluate L1 or the phase-2 coupled RC model at this point, never at worst Vin."""
    if p.model_fidelity == "ideal":
        ripple = p.vout_v * (1 - p.duty) / (p.fsw_hz * p.inductance_h)
        voltage = ripple / (8 * p.fsw_hz * p.cout_f)
        sw = p.vin_v
        eta = 1.0
    else:
        duty, off = _compute_lossy_duty(
            p.vin_v, p.vout_v, p.iout_a, design.operating_points.parasitics
        )
        ripple = off * (1 - duty) / (p.fsw_hz * p.inductance_h)
        voltage = _exact_piecewise_rc_ripple_v(ripple, duty, p.fsw_hz, p.cout_f, p.esr_out_ohm)
        sw = p.vin_v * design.spec.assumptions.sw_ringing_factor
        # The phase-2 loss table only contains rated-load design points.
        eta = next(
            (
                pt.efficiency_modeled
                for pt in design.losses.points
                if pt.vin_v == p.vin_v and p.iout_a == design.spec.iout_max_a
            ),
            None,
        )
    return {
        "vout_avg_v": p.vout_v,
        "vout_ripple_pp_v": voltage,
        "il_avg_a": p.iout_a,
        "il_ripple_pp_a": ripple,
        "v_sw_max_v": sw,
        "efficiency": eta,
    }


def _values(record):
    if not record or not record.window or not record.metrics:
        return {}
    return {
        **{key: getattr(record.window, key) for key in _LIMITS},
        "v_sw_max_v": record.metrics.switch_node.v_sw_max_v,
        "efficiency": record.metrics.power.efficiency_sim,
    }


def _delta(value, reference):
    if value is None or reference is None:
        return None, None
    diff = abs(value - reference)
    return diff, 100 * diff / abs(reference) if reference else None


def compare(design, ng, lt=None, *, ideal_baseline=False):
    theory = theory_at(design, ng.inputs)
    a, b = _values(ng), _values(lt)
    rows = {}
    for key, ref in theory.items():
        x, y = a.get(key), b.get(key)
        diff, pct = _delta(x, y)
        error, relative = _delta(x, ref)
        limit = _LIMITS.get(key)
        if ideal_baseline and limit is not None:
            limit = 1.0
        measured = relative if ideal_baseline else pct
        rows[key] = Comparison(
            theory=ref,
            ngspice=x,
            ltspice=y,
            ng_vs_lt_abs=diff,
            ng_vs_lt_pct=pct,
            ng_vs_theory_abs=error,
            ng_vs_theory_pct=relative,
            limit_pct=limit,
            agreement_pass=measured < limit if measured is not None and limit is not None else None,
        )
    return rows


def run_cross_verification(
    design: BuckDesignResult,
    output_dir: str | Path,
    vin_v: float | None = None,
    iout_a: float | None = None,
    mode: Fidelity = "parasitic",
    *,
    skip_ltspice: bool = False,
    timeout: float = 60,
) -> CrossVerifyResult:
    """Run into a new or empty output directory; skipping LT never grants agreement."""
    if mode not in ("ideal", "parasitic"):
        raise ValueError("Expected ideal or parasitic mode")
    build = build_ideal_buck_netlist if mode == "ideal" else build_parasitic_buck_netlist
    bundle = build(design, vin_v=vin_v, iout_a=iout_a)
    p = bundle.params_snapshot
    root = Path(output_dir).resolve()
    engines = ["ngspice"] if skip_ltspice else ["ngspice", "ltspice"]
    batch = _run_batch_at(
        design,
        [
            SimulationCaseSpec(case_id=name, simulator=name, bundle=bundle, timeout_s=timeout)
            for name in engines
        ],
        root,
        allow_empty_dir=True,
    )
    records = list(batch.records())
    ng, lt = records[0], None if skip_ltspice else records[1]
    rows = compare(design, ng, lt)
    identical = passed = None
    notes = [
        (
            "绝对偏差取差值的绝对值，相对偏差分别以 LTspice 和理论值为分母。"
            "双端须同网表、同模型且末窗 20 周期均收敛。直流偏差 <0.5%，电感纹波 <3%，"
            "输出纹波 <5%。SW 峰值及效率仅供诊断。"
        ),
        (
            "LTspice 为每个 L 默认附加 1 mΩ，包括 pp_capacitor.Llead、XL1.Lw 和两管的 Ldrain。"
            f"Cout 等效 ESR 从 {p.esr_out_ohm * 1e3:g} 增至 {p.esr_out_ohm * 1e3 + 1:g} mΩ。"
            f"主电流通路约多 2 mΩ，按设定负载估算压降 {2 * p.iout_a:.2f} mV。"
        ),
    ]
    if mode == "ideal":
        notes.append("理想 L1 以无损功率级为参照，LTspice 默认串阻仍存在。效率不适用实板判定。")
    else:
        notes.append(
            "阶段 2 采用目标直流值、耦合占空比及三角电流精确 RC 纹波。SW 为 Vin 乘振铃裕量系数，"
            "仅作选型参考。开环电阻负载下，死区及器件压降会同时改变输出电压和电流。"
            "理论效率仅列设计表中同输入的满载点，含估算铁损和开关交叠损耗。"
            "仿真含馈线、热态导通、DCR、ESR、体二极管、CDS 和吸收回路，未复现铁损及真实开关交叠。"
            "两者均未计入外部栅极驱动、控制器静态及完整板级损耗。"
        )
    if lt is None:
        notes.append("按请求跳过 LTspice，未作双端一致性判定。")
    else:
        identical = ng.inputs == lt.inputs and all(
            a.is_file() and b.is_file() and a.read_bytes() == b.read_bytes()
            for name in ("core.cir", "_models/powerpilot_models.lib")
            for a, b in [(root / "ngspice" / name, root / "ltspice" / name)]
        )
        passed = bool(
            identical
            and ng.window
            and lt.window
            and ng.window.steady_converged
            and lt.window.steady_converged
            and all(rows[k].agreement_pass for k in _LIMITS)
        )
        if ng.window and lt.window:
            notes.append(
                f"实测 Vout_avg（LTspice − ngspice）为 {(lt.window.vout_avg_v - ng.window.vout_avg_v) * 1e3:+.3f} mV。"
                "两端开关断点与 ESL 振铃采样也会影响峰峰值。"
            )
    result = CrossVerifyResult(
        mode=mode,
        vin_v=p.vin_v,
        iout_a=p.iout_a,
        ngspice=ng,
        ltspice=lt,
        ltspice_skipped=skip_ltspice,
        identical_inputs=identical,
        comparisons=rows,
        agreement_pass=passed,
        notes=notes,
    )
    _write(root / "cross_verify.json", result)
    return result
