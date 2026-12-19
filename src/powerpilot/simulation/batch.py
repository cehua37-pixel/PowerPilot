"""Isolated SPICE runs. Successful execution and electrical compliance are independent."""

import os
import re
import subprocess
from collections.abc import Iterable
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, PositiveFloat, field_validator

from powerpilot.analysis.attribution import ConductionResult, RippleAttribution, SwitchNodeResult
from powerpilot.analysis.metrics import PowerMetrics, StressMetrics, analyze_buck
from powerpilot.analysis.transient import (
    LoadStepResult,
    StartupResult,
    analyze_load_step,
    analyze_soft_start,
)
from powerpilot.analysis.waveform import SteadyStats, read_raw
from powerpilot.design import BuckDesignResult, Severity
from powerpilot.simulation import ltspice_runner, ngspice_runner
from powerpilot.simulation.netlist_builder import BuckSimParams, SimNetlistBundle
from powerpilot.simulation.runner import SimErrorCode, SimulationResult

_ROOT = Path(__file__).resolve().parents[3]
Simulator = Literal["ngspice", "ltspice"]


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, frozen=True)


def _identifier(value: str) -> str:
    """One Windows-safe path component, including on non-Windows hosts."""
    if (
        not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,79}", value)
        or value.endswith(".")
        or re.fullmatch(r"con|prn|aux|nul|com\d|lpt\d", value.split(".")[0], re.IGNORECASE)
    ):
        raise ValueError(f"Invalid run directory identifier: {value!r}")
    return value


class SimulationCaseSpec(_Record):
    case_id: str
    bundle: SimNetlistBundle
    simulator: Simulator = "ngspice"
    timeout_s: PositiveFloat = 60
    search_paths: tuple[Path, ...] = ()
    analyze_transient: bool = False

    @field_validator("case_id")
    @classmethod
    def validate_id(cls, value: str) -> str:
        return _identifier(value)


class CaseEvidence(_Record):
    """All artifact paths are relative to the batch directory."""

    run_id: str
    case_id: str
    status: Literal["success", "failed"]
    error_code: SimErrorCode
    error_message: str | None
    simulator: Simulator
    elapsed_s: float
    metrics_path: Path
    netlist: Path
    waveform: Path | None
    stdout_log: Path
    stderr_log: Path
    simulator_log: Path | None


class CaseMetrics(_Record):
    power: PowerMetrics
    conduction: ConductionResult
    switch_node: SwitchNodeResult
    stress: StressMetrics
    transient: LoadStepResult | StartupResult | None = None


class SimulationCaseRecord(CaseEvidence):
    git_commit: str | None
    git_dirty: bool | None
    simulator_version: str | None
    command: tuple[str, ...]
    returncode: int | None
    timeout_s: float
    t_end_s: float | None
    points: int | None
    inputs: BuckSimParams
    window: SteadyStats | None
    metrics: CaseMetrics | None
    attribution: RippleAttribution | None
    stress_flags: dict[str, Severity] | None


class BatchExecutionSummary(_Record):
    batch_id: str
    batch_dir: Path
    git_commit: str | None
    git_dirty: bool | None
    total_count: int
    success_count: int
    failed_count: int
    elapsed_s: float
    cases: list[CaseEvidence]

    def records(self) -> Iterable[SimulationCaseRecord]:
        """Read the exact persisted analysis for each case without re-running SPICE."""
        for case in self.cases:
            yield SimulationCaseRecord.model_validate_json(
                (self.batch_dir / case.metrics_path).read_bytes()
            )


def _revision() -> tuple[str | None, bool | None]:
    def git(*args):
        return subprocess.check_output(
            ["git", *args], cwd=_ROOT, stderr=subprocess.DEVNULL, timeout=5
        ).strip()

    try:
        commit = git("rev-parse", "HEAD").decode("ascii")
        return commit, bool(git("status", "--porcelain"))
    except (OSError, subprocess.SubprocessError):
        return None, None


def _version(result: SimulationResult) -> str | None:
    """Read the actual engine identifier. A failed run may have no RAW header."""
    try:
        if result.simulator == "ngspice":
            if result.waveform.is_file():
                with result.waveform.open("rb") as stream:
                    match = re.search(rb"Command: ngspice-([\d.]+)", stream.read(2048))
                    if match:
                        return match[1].decode("ascii")
            output = subprocess.check_output(
                [ngspice_runner._executable(), "-v"], stderr=subprocess.STDOUT, timeout=5
            )
            match = re.search(rb"ngspice-([\d.]+)", output)
            return match[1].decode("ascii") if match else None
        if result.simulator_log and result.simulator_log.exists():
            match = re.search(rb"LTspice ([\d.]+)", result.simulator_log.read_bytes())
            if match:
                return match[1].decode("ascii")
        # LTspice may exit before emitting its banner on parse errors or timeout.
        if os.name == "nt" and result.command:
            version = subprocess.check_output(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    "(Get-Item -LiteralPath $env:PP_VERSION_EXE).VersionInfo.ProductVersion",
                ],
                env={**os.environ, "PP_VERSION_EXE": ltspice_runner._executable()},
                stderr=subprocess.DEVNULL,
                timeout=5,
            ).strip()
            if re.fullmatch(rb"\d+(?:\.\d+)+", version):
                return version.decode("ascii").removesuffix(".0")
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def _write(path: Path, record: BaseModel) -> None:
    temp = path.with_suffix(".tmp")
    temp.write_text(record.model_dump_json(indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


def _event_metrics(wave, design: BuckDesignResult, p: BuckSimParams):
    if p.mode == "load_step" and p.step_direction != "both":
        a, b = p.step_low_a, p.step_high_a
        if p.step_direction == "down":
            a, b = b, a
        return analyze_load_step(
            wave,
            step_start_s=p.step_start_s,
            edge_s=p.step_edge_s,
            i_start_a=a,
            i_end_a=b,
            fsw_hz=p.fsw_hz,
            v_target_v=p.vout_v,
            tol=design.spec.vout_dc_tolerance_ratio,
            excursion_limit_ratio=design.spec.vout_step_overshoot_max_ratio,
            recovery_max_s=design.spec.load_step_recovery_max_s,
        )
    if p.mode in ("soft_start", "hard_start"):
        return analyze_soft_start(
            wave,
            mode=p.mode,
            i_sat_a=design.inductor.selected.i_sat_a,
            fsw_hz=p.fsw_hz,
            vdrive_v=p.vdrive_v,
            vout_target_v=p.vout_v,
        )
    raise ValueError("Transient analysis requires one independent step or startup")


def _execute(
    case: SimulationCaseSpec,
    design: BuckDesignResult,
    root: Path,
    commit: str | None,
    dirty: bool | None,
) -> CaseEvidence:
    start = perf_counter()
    directory = root / case.case_id
    directory.mkdir()
    runner = (
        ngspice_runner.run_ngspice_checked
        if case.simulator == "ngspice"
        else ltspice_runner.run_ltspice_checked
    )
    bundle = case.bundle
    result = None
    window = metrics = attribution = flags = None
    try:
        with TemporaryDirectory() as tmp:
            source = bundle.write(Path(tmp) / "core.cir")
            if case.analyze_transient and case.simulator == "ngspice":
                source = ngspice_runner.binary_wrapper(source)
            result = runner(
                source,
                directory,
                timeout=case.timeout_s,
                expected_stop_s=bundle.expected_stop_s,
                search_paths=case.search_paths,
            )
        code = result.error_code
        message = result.diagnostic or None
        if result.ok:
            wave = read_raw(result.waveform)
            analysis = analyze_buck(wave, design, bundle)
            metrics = CaseMetrics(
                power=analysis.power,
                conduction=analysis.conduction,
                switch_node=analysis.switch_node,
                stress=analysis.stress,
                transient=_event_metrics(wave, design, bundle.params_snapshot)
                if case.analyze_transient
                else None,
            )
            window = analysis.steady
            attribution = analysis.ripple
            flags = analysis.stress.stress_flags
    except (
        OSError,
        ValueError,
        LookupError,
        RuntimeError,
        ArithmeticError,
        subprocess.SubprocessError,
    ) as exc:
        # A bad deck or an analysis exception belongs to this case. Never swallow
        # cancellation, or failures writing the final evidence to disk.
        code = SimErrorCode.SIMULATOR_RUNTIME_ERROR
        message = f"{type(exc).__name__}: {exc}"
        if not (directory / "core.cir").exists():
            (directory / "core.cir").write_text(bundle.netlist_text, encoding="utf-8")
        (directory / "stdout.log").touch()
        with (directory / "stderr.log").open("a", encoding="utf-8") as stream:
            stream.write(f"\n{message}\n")

    relative = Path(case.case_id)
    log = result.simulator_log if result else None
    evidence = CaseEvidence(
        run_id=f"{root.name}/{case.case_id}",
        case_id=case.case_id,
        status="success" if code == SimErrorCode.OK else "failed",
        error_code=code,
        error_message=message,
        simulator=case.simulator,
        elapsed_s=perf_counter() - start,
        metrics_path=relative / "metrics.json",
        netlist=relative / (result.netlist.name if result else "core.cir"),
        waveform=relative / result.waveform.name if result and result.waveform.exists() else None,
        stdout_log=relative / "stdout.log",
        stderr_log=relative / "stderr.log",
        simulator_log=relative / log.name if log and log.exists() else None,
    )
    record = SimulationCaseRecord(
        **evidence.model_dump(),
        git_commit=commit,
        git_dirty=dirty,
        simulator_version=_version(result) if result else None,
        command=result.command if result else (),
        returncode=result.returncode if result else None,
        timeout_s=case.timeout_s,
        t_end_s=result.t_end_s if result else None,
        points=result.points if result else None,
        inputs=bundle.params_snapshot,
        window=window,
        metrics=metrics,
        attribution=attribution,
        stress_flags=flags,
    )
    _write(root / evidence.metrics_path, record)
    return evidence


def run_batch(
    design: BuckDesignResult,
    cases: Iterable[SimulationCaseSpec],
    output_dir: str | Path = _ROOT / "runs",
    *,
    batch_id: str | None = None,
) -> BatchExecutionSummary:
    """Execute in order in a new output_dir/batch_id, never reusing an old run."""
    name = _identifier(batch_id) if batch_id is not None else f"batch_{uuid4().hex}"
    return _run_batch_at(design, cases, Path(output_dir).resolve() / name)


def _run_batch_at(
    design: BuckDesignResult,
    cases: Iterable[SimulationCaseSpec],
    root: Path,
    *,
    allow_empty_dir: bool = False,
) -> BatchExecutionSummary:
    start = perf_counter()
    specs = list(cases)
    ids = {_identifier(case.case_id).casefold() for case in specs}
    if not specs or len(ids) != len(specs):
        raise ValueError("Batch needs nonempty, unique case IDs ignoring case")
    if any(name.endswith((".json", ".tmp")) for name in ids):
        raise ValueError("Case ID conflicts with a batch artifact")
    root.mkdir(parents=True, exist_ok=allow_empty_dir)
    if any(root.iterdir()):
        raise FileExistsError(f"Batch directory must be empty: {root}")
    commit, dirty = _revision()
    _write(root / "design_report.json", design)
    evidence = [_execute(case, design, root, commit, dirty) for case in specs]
    successes = sum(case.status == "success" for case in evidence)
    summary = BatchExecutionSummary(
        batch_id=root.name,
        batch_dir=root,
        git_commit=commit,
        git_dirty=dirty,
        total_count=len(specs),
        success_count=successes,
        failed_count=len(specs) - successes,
        elapsed_s=perf_counter() - start,
        cases=evidence,
    )
    _write(root / "batch_summary.json", summary)
    return summary
