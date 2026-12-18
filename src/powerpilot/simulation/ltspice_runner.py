"""Batch LTspice transient execution with an uncompressed RAW wrapper."""

from collections.abc import Iterable
from pathlib import Path

from powerpilot.simulation.runner import SimulationResult, find_executable, run_checked


def _executable() -> str:
    return find_executable("LTspice.exe", "POWERPILOT_LTSPICE_EXE")


def run_ltspice_checked(
    netlist: Path,
    output_dir: Path,
    timeout: float = 30,
    expected_stop_s: float | None = None,
    search_paths: Iterable[Path] | None = None,
) -> SimulationResult:
    return run_checked(
        "ltspice", _executable, netlist, output_dir, timeout, expected_stop_s, search_paths
    )
