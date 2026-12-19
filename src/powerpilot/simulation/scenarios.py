"""Independent open-loop transients with the same evidence trail as steady sweeps."""

from pathlib import Path
from typing import Literal

from powerpilot.analysis.transient import LoadStepResult, StartupResult
from powerpilot.design import BuckDesignResult
from powerpilot.simulation.batch import (
    BatchExecutionSummary,
    SimulationCaseSpec,
    Simulator,
    _write,
    run_batch,
)
from powerpilot.simulation.netlist_builder import (
    build_hard_start_netlist,
    build_load_step_netlist,
    build_soft_start_netlist,
)


class LoadStepSummary(BatchExecutionSummary):
    control_mode: Literal["open_loop"] = "open_loop"
    step_up: LoadStepResult | None
    step_down: LoadStepResult | None


class SoftStartSummary(BatchExecutionSummary):
    control_mode: Literal["open_loop"] = "open_loop"
    soft_start: StartupResult | None
    hard_start: StartupResult | None
    overshoot_reduction_v: float | None = None
    overshoot_reduction_pct: float | None = None
    inrush_reduction_a: float | None = None
    inrush_reduction_pct: float | None = None


def run_load_step_scenario(
    design: BuckDesignResult,
    output_dir: str | Path,
    *,
    vin_v: float | None = None,
    step_interval_s: float = 10e-3,
    max_step_s: float = 25e-9,
    simulator: Simulator = "ngspice",
    timeout_s: float = 120,
    batch_id: str | None = None,
) -> LoadStepSummary:
    """Use independent DC starts and the builder's constant-current settling estimate.

    step_interval_s is the observation time after each leading corner. The
    default covers about eight nominal LC decay constants after each step.
    """
    cases = [
        SimulationCaseSpec(
            case_id=f"step_{direction}",
            simulator=simulator,
            timeout_s=timeout_s,
            analyze_transient=True,
            bundle=build_load_step_netlist(
                design,
                vin_v=vin_v,
                step_direction=direction,
                step_interval_s=step_interval_s,
                max_step_s=max_step_s,
            ),
        )
        for direction in ("up", "down")
    ]
    batch = run_batch(design, cases, output_dir, batch_id=batch_id)
    summary = LoadStepSummary(
        **batch.model_dump(),
        **{r.case_id: r.metrics.transient if r.metrics else None for r in batch.records()},
    )
    _write(batch.batch_dir / "load_step_summary.json", summary)
    return summary


def run_soft_start_scenario(
    design: BuckDesignResult,
    output_dir: str | Path,
    soft_start_s: float = 1e-3,
    include_hard_start_baseline: bool = True,
    *,
    vin_v: float | None = None,
    max_step_s: float = 8e-9,
    simulator: Simulator = "ngspice",
    timeout_s: float = 120,
    batch_id: str | None = None,
) -> SoftStartSummary:
    """Compare the same carrier, load, source, stop time and parasitic network.

    A common supply ramp over the first fifth of a period gives zero stored
    energy at the DC operating point, even with finite switch off resistance.
    """
    options = {"vin_v": vin_v, "max_step_s": max_step_s, "input_ramp_s": 0.2 / design.spec.fsw_hz}
    soft = build_soft_start_netlist(design, soft_start_s=soft_start_s, **options)
    bundles = [soft]
    if include_hard_start_baseline:
        bundles.append(
            build_hard_start_netlist(design, expected_stop_s=soft.expected_stop_s, **options)
        )
    cases = [
        SimulationCaseSpec(
            case_id=b.params_snapshot.mode,
            bundle=b,
            simulator=simulator,
            timeout_s=timeout_s,
            analyze_transient=True,
        )
        for b in bundles
    ]
    batch = run_batch(design, cases, output_dir, batch_id=batch_id)
    events = {r.case_id: r.metrics.transient for r in batch.records() if r.metrics}
    ramp, hard = events.get("soft_start"), events.get("hard_start")
    reductions = {}
    if ramp is not None and hard is not None:
        dv = hard.vout_startup_overshoot_v - ramp.vout_startup_overshoot_v
        di = hard.il_inrush_peak_a - ramp.il_inrush_peak_a
        reductions = {
            "overshoot_reduction_v": dv,
            "overshoot_reduction_pct": 100 * dv / hard.vout_startup_overshoot_v
            if hard.vout_startup_overshoot_v
            else None,
            "inrush_reduction_a": di,
            "inrush_reduction_pct": 100 * di / hard.il_inrush_peak_a
            if hard.il_inrush_peak_a
            else None,
        }
    summary = SoftStartSummary(
        **batch.model_dump(),
        soft_start=ramp,
        hard_start=hard,
        **reductions,
    )
    _write(batch.batch_dir / "soft_start_summary.json", summary)
    return summary
