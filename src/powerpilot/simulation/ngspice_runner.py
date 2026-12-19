"""Checked ngspice transients with a phase-1 compatible raising interface."""

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from powerpilot.simulation.runner import (
    SimErrorCode,
    SimulationResult,
    find_executable,
    run_checked,
)


@dataclass(frozen=True)
class NgspiceResult:
    returncode: int
    stdout_log: Path
    stderr_log: Path
    waveform: Path
    elapsed_s: float


def _executable() -> str:
    return find_executable("ngspice_con.exe", "POWERPILOT_NGSPICE_EXE")


def binary_wrapper(core: Path) -> Path:
    """Keep long transient RAWs compact without changing the shared SPICE deck."""
    wrapper = core.with_name("transient.cir")
    with wrapper.open("x", encoding="ascii") as stream:
        stream.write(
            "* ngspice binary output\n.control\nset filetype=binary\nrun\n"
            f'write {wrapper.stem}.raw all\nquit\n.endc\n.include "{core.name}"\n.end\n'
        )
    return wrapper


def run_ngspice_checked(
    netlist: Path,
    output_dir: Path,
    timeout: float = 30,
    expected_stop_s: float | None = None,
    search_paths: Iterable[Path] | None = None,
) -> SimulationResult:
    return run_checked(
        "ngspice", _executable, netlist, output_dir, timeout, expected_stop_s, search_paths
    )


def run_ngspice(netlist: Path, output_dir: Path, timeout: float = 30) -> NgspiceResult:
    result = run_ngspice_checked(netlist, output_dir, timeout)
    if not result.ok:
        message = (
            f"{result.error_code.value}: {result.diagnostic}. Logs: {result.stdout_log.parent}"
        )
        if result.error_code == SimErrorCode.EXECUTABLE_NOT_FOUND:
            raise FileNotFoundError(message)
        if result.error_code == SimErrorCode.TIMEOUT:
            raise TimeoutError(message)
        if result.error_code == SimErrorCode.EMPTY_OR_CORRUPT_RAW:
            raise ValueError(message)
        raise RuntimeError(message)
    return NgspiceResult(0, result.stdout_log, result.stderr_log, result.waveform, result.elapsed_s)
