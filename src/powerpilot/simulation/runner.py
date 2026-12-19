"""Checked transient execution and diagnostics shared by both Windows simulators."""

import math
import os
import re
import shutil
import subprocess
from collections.abc import Callable, Iterable
from enum import Enum
from pathlib import Path
from time import perf_counter
from typing import Literal

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict

from powerpilot.analysis.waveform import read_raw
from powerpilot.simulation.netlist import ltspice_wrapper, stage_netlist


class SimErrorCode(str, Enum):
    OK = "OK"
    EXECUTABLE_NOT_FOUND = "EXECUTABLE_NOT_FOUND"
    MISSING_MODEL = "MISSING_MODEL"
    NETLIST_SYNTAX_ERROR = "NETLIST_SYNTAX_ERROR"
    CONVERGENCE_FAILURE = "CONVERGENCE_FAILURE"
    TIMEOUT = "TIMEOUT"
    INCOMPLETE_TRANSIENT = "INCOMPLETE_TRANSIENT"
    EMPTY_OR_CORRUPT_RAW = "EMPTY_OR_CORRUPT_RAW"
    SIMULATOR_RUNTIME_ERROR = "SIMULATOR_RUNTIME_ERROR"


class SimulationResult(BaseModel):
    """Returned on both success and failure. Paths identify the expected artifacts."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, frozen=True)

    simulator: Literal["ngspice", "ltspice"]
    error_code: SimErrorCode
    diagnostic: str
    returncode: int | None
    elapsed_s: float
    netlist: Path
    stdout_log: Path
    stderr_log: Path
    simulator_log: Path | None
    waveform: Path
    expected_stop_s: float | None
    t_end_s: float | None
    points: int | None
    command: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return self.error_code == SimErrorCode.OK


def find_executable(name: str, key: str) -> str:
    exe = shutil.which(name)
    if exe:
        return exe
    configured = os.getenv(key) or dotenv_values(".env").get(key)
    if not configured or not Path(configured).is_file():
        raise FileNotFoundError(f"{name} not in PATH and {key} is missing or invalid")
    return str(Path(configured).resolve())


def _literal_stop(deck: Path) -> float | None:
    """Resolve a literal or simple parameter without evaluating SPICE expressions."""
    text = deck.read_text(encoding="utf-8", errors="replace")
    tran = re.search(r"(?im)^\s*\.tran[ \t]+\S+[ \t]+([^\s;$]+)", text)
    if not tran:
        return None
    token = tran[1].lower()
    param = re.fullmatch(r"\{(\w+)\}", token)
    if param:
        definitions = re.findall(
            rf"(?im)^\s*\.param\b[^;$\n]*?\b{param[1]}[ \t]*=[ \t]*([^\s;$]+)", text
        )
        if len(definitions) != 1:
            return None
        token = definitions[0].lower()
    value = re.fullmatch(r"([\d.]+(?:e[+-]?\d+)?)(meg|[fpnumkgt]?)s?", token)
    if not value:
        return None
    scales = {
        "f": -15,
        "p": -12,
        "n": -9,
        "u": -6,
        "m": -3,
        "": 0,
        "k": 3,
        "meg": 6,
        "g": 9,
        "t": 12,
    }
    try:
        stop = float(value[1]) * 10.0 ** scales[value[2]]
    except ValueError:
        return None
    return stop if math.isfinite(stop) and stop > 0 else None


_LOG_ERRORS = {
    SimErrorCode.MISSING_MODEL: (
        r"unknown subckt|undefined (?:sub-?circuit|model)|sub-?circuit name is not defined|"
        r"could not find a valid model|unable to find definition of model|"
        r"file not found|could not open include|can't open lib|section definition .* not found|"
        r"cannot find (?:the )?(?:model|library)|no such model|unknown model|"
        r"can't find model .* from line\s+[dmsqj]\S* "
    ),
    SimErrorCode.CONVERGENCE_FAILURE: (
        r"time ?step too small|failed to converge|convergence (?:failure|problem)|"
        r"operating point could not be simulated|over-defined circuit matrix|"
        r"iteration limit reached|^singular matrix"
    ),
    SimErrorCode.NETLIST_SYNTAX_ERROR: (
        r"syntax error|error on line|error in netlist|circuit not parsed|"
        r"unknown (?:parameter|device|directive)|no such parameter|"
        r"unrecognized|undefined parameter|expected (?:node|device|expression|value)|"
        r"not a valid .* instance line|too few (?:nodes|parameters)|"
        r"missing (?:node|value)|\(\d+\): (?!warning\b)"
    ),
    SimErrorCode.SIMULATOR_RUNTIME_ERROR: (
        r"^\s*(?:fatal|error[: ])|simulation\(s\) aborted|simulation interrupted|fatal error"
    ),
}


def _log_error(logs: str) -> tuple[SimErrorCode, str] | None:
    # Both simulators echo a user-provided title or path that may contain error words.
    logs = re.sub(r"(?im)^Circuit:.*$", "", logs)
    for code, pattern in _LOG_ERRORS.items():
        hit = re.search(pattern, logs, re.IGNORECASE | re.MULTILINE)
        if hit:
            start = logs.rfind("\n", 0, hit.start()) + 1
            return code, logs[start:].lstrip().splitlines()[0]
    return None


def run_checked(
    simulator: Literal["ngspice", "ltspice"],
    executable: Callable[[], str],
    netlist: Path,
    output_dir: Path,
    timeout: float,
    expected_stop_s: float | None,
    search_paths: Iterable[Path] | None,
) -> SimulationResult:
    """Use an empty output directory. Invalid caller inputs raise before simulation."""
    if expected_stop_s is not None and (not math.isfinite(expected_stop_s) or expected_stop_s <= 0):
        raise ValueError("expected_stop_s must be positive and finite")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be positive and finite")
    source = Path(netlist).resolve(strict=True)
    out = Path(output_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise FileExistsError(f"Output directory is not empty: {out}")

    stdout_log, stderr_log = out / "stdout.log", out / "stderr.log"
    stdout_log.touch()
    stderr_log.touch()
    deck, missing = stage_netlist(source, out, search_paths)
    if expected_stop_s is None:
        expected_stop_s = _literal_stop(deck)
    lt = simulator == "ltspice"
    entry = ltspice_wrapper(deck) if lt else deck
    simulator_log = entry.with_suffix(".log") if lt else None
    raw = entry.with_suffix(".raw")
    args = ["-b", entry.name] if lt else ["-b", "-n", "-r", raw.name, entry.name]
    returncode = points = end = None
    command = ()
    start = perf_counter()

    def finish(code: SimErrorCode, detail: str = "") -> SimulationResult:
        result = SimulationResult(
            simulator=simulator,
            error_code=code,
            diagnostic=detail,
            returncode=returncode,
            elapsed_s=perf_counter() - start,
            netlist=entry,
            stdout_log=stdout_log,
            stderr_log=stderr_log,
            simulator_log=simulator_log,
            waveform=raw,
            expected_stop_s=expected_stop_s,
            t_end_s=end,
            points=points,
            command=command,
        )
        (out / "metrics.json").write_text(result.model_dump_json(indent=2), encoding="utf-8")
        return result

    with stdout_log.open("wb") as stdout, stderr_log.open("wb") as stderr:
        if missing:
            detail = "Missing model files: " + ", ".join(missing)
            stderr.write((detail + "\n").encode("utf-8"))
            stderr.flush()
        try:
            exe = executable()
            # Record the replay command without a machine-specific install prefix.
            command = (Path(exe).name, *args)
            proc = subprocess.run(
                [exe, *args],
                cwd=out,
                stdout=stdout,
                stderr=stderr,
                timeout=timeout,
                check=False,
            )
            returncode = proc.returncode
        except subprocess.TimeoutExpired:
            detail = f"{command[0]} timed out after {timeout:g} s"
            stderr.write((detail + "\n").encode("utf-8"))
            return finish(SimErrorCode.TIMEOUT, detail)
        except OSError as exc:
            stderr.write(f"{exc}\n".encode())
            if isinstance(exc, FileNotFoundError):
                return finish(SimErrorCode.EXECUTABLE_NOT_FOUND, str(exc))
            return finish(SimErrorCode.SIMULATOR_RUNTIME_ERROR, str(exc))

    if missing:
        return finish(SimErrorCode.MISSING_MODEL, detail)
    logs = {
        p: p.read_text(encoding="utf-8", errors="replace")
        for p in (stdout_log, stderr_log, simulator_log)
        if p and p.is_file()
    }
    error = _log_error("\n".join(logs.values()))
    if error:
        return finish(*error)
    if returncode:
        return finish(SimErrorCode.SIMULATOR_RUNTIME_ERROR, f"{simulator} exited with {returncode}")
    if simulator_log and "Total elapsed time:" not in logs.get(simulator_log, ""):
        return finish(SimErrorCode.SIMULATOR_RUNTIME_ERROR, "Missing LTspice completion record")
    try:
        times = read_raw(raw)["time"]
    except (OSError, ValueError, KeyError, IndexError, OverflowError) as exc:
        return finish(SimErrorCode.EMPTY_OR_CORRUPT_RAW, str(exc))
    points, end = len(times), float(times[-1])
    if not lt:
        counts = re.findall(r"No\. of Data Rows\s*:\s*(\d+)", logs[stdout_log])
        if not counts:
            return finish(SimErrorCode.SIMULATOR_RUNTIME_ERROR, "Missing ngspice row count")
        if int(counts[-1]) != points:
            return finish(SimErrorCode.EMPTY_OR_CORRUPT_RAW, "RAW and ngspice row counts differ")
    if expected_stop_s is None:
        return finish(
            SimErrorCode.SIMULATOR_RUNTIME_ERROR,
            "Cannot verify transient duration. Supply expected_stop_s for a computed stop time.",
        )
    if end < expected_stop_s * (1 - 1e-3):
        return finish(
            SimErrorCode.INCOMPLETE_TRANSIENT, f"Reached {end:g} s, expected {expected_stop_s:g} s"
        )
    return finish(SimErrorCode.OK)
