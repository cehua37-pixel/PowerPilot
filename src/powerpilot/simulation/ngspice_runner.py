"""Run a self-contained SPICE deck in a fresh output directory."""

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter

from dotenv import dotenv_values


@dataclass(frozen=True)
class NgspiceResult:
    returncode: int
    stdout_log: Path
    stderr_log: Path
    waveform: Path
    elapsed_s: float


def _executable() -> str:
    exe = shutil.which("ngspice_con.exe")
    if exe:
        return exe
    key = "POWERPILOT_NGSPICE_EXE"
    configured = os.getenv(key) or dotenv_values(".env").get(key)
    if not configured or not Path(configured).is_file():
        raise FileNotFoundError(f"ngspice_con.exe not in PATH and {key} is missing or invalid")
    return str(Path(configured).resolve())


def run_ngspice(netlist: Path, output_dir: Path, timeout: float = 30) -> NgspiceResult:
    """Copy the input and capture both streams. Use a new directory for every run."""
    exe = _executable()
    source = Path(netlist).resolve(strict=True)
    out = Path(output_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise FileExistsError(f"Output directory is not empty: {out}")
    deck = out / source.name
    shutil.copyfile(source, deck)
    raw = deck.with_suffix(".raw")
    stdout_log, stderr_log = out / "stdout.log", out / "stderr.log"
    cmd = [exe, "-b", "-n", "-r", raw.name, deck.name]
    start = perf_counter()
    with stdout_log.open("wb") as stdout, stderr_log.open("wb") as stderr:
        try:
            proc = subprocess.run(
                cmd, cwd=out, stdout=stdout, stderr=stderr, timeout=timeout, check=False
            )
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError(f"ngspice timed out after {timeout}s. Logs: {out}") from exc
    elapsed = perf_counter() - start
    if proc.returncode:
        raise RuntimeError(
            f"ngspice exited with {proc.returncode}. Logs: {out}\n"
            f"{stderr_log.read_text(encoding='utf-8', errors='replace')}"
        )
    if not raw.is_file() or not raw.stat().st_size:
        raise ValueError(f"Missing or empty waveform: {raw}. See {stdout_log} and {stderr_log}")
    return NgspiceResult(proc.returncode, stdout_log, stderr_log, raw, elapsed)
