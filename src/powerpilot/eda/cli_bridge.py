"""Read-only CLI probes and validated folder copies for JLCEDA Pro."""

import json
import os
import re
import shutil
import stat
import subprocess
from collections.abc import Iterator
from hashlib import sha256
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, computed_field

from .eprj3_reader import _read_manifest

_SOURCE_TYPES = {".esch2", ".ecfg", ".epcb2", ".epan2"}
_TEMPLATES = Path(__file__).resolve().parents[3] / "templates"


class _Report(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class FormatValidationResult(_Report):
    file_path: Path
    ok: bool
    error_count: int
    summary: dict = Field(default_factory=dict)
    problems: list[dict] = Field(default_factory=list)
    error_code: str | None = None
    reason: str | None = None


class ProjectValidationReport(_Report):
    project_dir: Path
    index_error: str | None
    files: list[FormatValidationResult]

    @computed_field
    @property
    def error_count(self) -> int:
        return int(self.index_error is not None) + sum(f.error_count for f in self.files)

    @computed_field
    @property
    def ok(self) -> bool:
        return self.index_error is None and all(f.ok for f in self.files)


class ProjectCopyResult(_Report):
    source_hashes: dict[str, str]
    project_dir: Path
    index_path: Path
    validation: ProjectValidationReport


class CliProbeReport(_Report):
    version: str | None = None
    connected: bool = False
    bridge_version: str | None = None
    version_match: bool = False
    result_channel: bool = False
    mode: str | None = None
    supported: bool = False
    opened: bool = False
    invoked: bool = False
    closed: bool = False
    project_state: str | None = None
    error_code: str | None = None
    reason: str | None = None


def find_lceda_pro() -> Path:
    if exe := shutil.which("lceda-pro.exe"):
        return Path(exe)
    configured = os.getenv("LCEDA_PRO_PATH") or dotenv_values(".env").get("LCEDA_PRO_PATH")
    if configured:
        candidate = Path(os.path.expandvars(configured)).expanduser()
        if candidate.is_file():
            return candidate.resolve()
    if local := os.getenv("LOCALAPPDATA"):
        candidate = Path(local) / "Programs/lceda-pro-4/lceda-pro.exe"
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("lceda-pro.exe not found. Check PATH or LCEDA_PRO_PATH.")


def _files(root: Path) -> Iterator[Path]:
    # Never follow a symlink or Windows junction into an unrelated tree.
    for path in sorted(root.iterdir()):
        attrs = getattr(path.lstat(), "st_file_attributes", 0)
        if path.is_symlink() or attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("Linked project entries are unsafe")
        if path.is_dir():
            yield from _files(path)
        elif path.is_file():
            yield path
        else:
            raise ValueError("Unsupported project entry")


def snapshot_project_hashes(project_dir: Path) -> dict[str, str]:
    result = {}
    for path in _files(project_dir):
        digest = sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        result[path.relative_to(project_dir).as_posix()] = digest.hexdigest()
    return result


def verify_project_hashes(project_dir: Path, expected: dict[str, str]) -> bool:
    return project_dir.is_dir() and snapshot_project_hashes(project_dir) == expected


def _root_index(root: Path) -> Path:
    indexes = [p for p in root.iterdir() if p.suffix.lower() == ".eprj3" and p.is_file()]
    if len(indexes) != 1:
        raise ValueError("Expected exactly one root .eprj3 index")
    return indexes[0]


def _require_unchanged(src: Path, expected: dict[str, str]) -> None:
    if not verify_project_hashes(src, expected):
        raise RuntimeError("Source project SHA-256 snapshot changed")


def copy_eprj3_project(src: Path, dst: Path, new_name: str | None = None) -> ProjectCopyResult:
    """Copy the entire project, validate the copy and check the source even on failure."""
    src, dst = src.resolve(strict=True), dst.resolve()
    if dst.is_relative_to(src) or dst.is_relative_to(_TEMPLATES.resolve()):
        raise ValueError("Destination must be outside the source and templates")
    if dst.exists() and (not dst.is_dir() or any(dst.iterdir())):
        raise ValueError("Destination must be empty or absent")
    if new_name is not None and (
        not new_name.strip()
        or new_name.endswith((" ", "."))
        or re.search(r'[<>:"/\\|?*\x00-\x1f]', new_name)
        or PureWindowsPath(new_name).is_reserved()
    ):
        raise ValueError("Invalid project name")

    before = snapshot_project_hashes(src)
    try:
        index = _root_index(src)
        manifest, _ = _read_manifest(index)
        shutil.copytree(src, dst, dirs_exist_ok=True)
        if not verify_project_hashes(dst, before):
            raise RuntimeError("Incomplete project copy")
        copied = dst / index.name
        if new_name is not None:
            renamed = dst / f"{new_name}.eprj3"
            if renamed != copied and renamed.exists():
                raise ValueError("Project name collision")
            manifest["name"] = new_name
            copied.rename(renamed)
            copied = renamed
            copied.write_bytes(json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
        validation = validate_eprj3_project(dst)
        if not validation.ok:
            raise ValueError(f"Copy validation failed ({validation.error_count} errors)")
        return ProjectCopyResult(
            source_hashes=before, project_dir=dst, index_path=copied, validation=validation
        )
    finally:
        _require_unchanged(src, before)


class _CliError(RuntimeError):
    def __init__(self, code: str, reason: str):
        self.code = code
        super().__init__(reason)


def _redact(message: str) -> str:
    return re.sub(r"(?i)[a-z]:[\\/]+users[\\/]+[^\\/\r\n]+", "<HOME>", message)


def _run(*args: str, timeout_s: float = 30.0) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            [str(find_lceda_pro()), *args], capture_output=True, timeout=timeout_s, check=False
        )
    except subprocess.TimeoutExpired:
        raise _CliError("TIMEOUT", f"{args[0]} timed out") from None
    except OSError as exc:
        raise _CliError("CLI_UNAVAILABLE", f"{args[0]} failed: {type(exc).__name__}") from None


def _call(*args: str, timeout_s: float = 30.0):
    proc = _run(*args, timeout_s=timeout_s)
    try:
        response = json.loads((proc.stdout or proc.stderr).decode("utf-8-sig"))
        if not isinstance(response, dict):
            raise TypeError
        value = response.get("value")
        # Format validation has its own failure payload (summary and problems).
        nested_failure = (
            args[0] != "format" and isinstance(value, dict) and value.get("ok") is False
        )
        if proc.returncode or response.get("ok") is not True or nested_failure:
            error = response.get("error") or (value.get("error") if nested_failure else None) or {}
            code = error.get("code") or f"EXIT_{proc.returncode}"
            # Session inventory can include private GUI metadata. Never forward it.
            reason = None if args[:2] == ("session", "list") else error.get("message")
            raise _CliError(str(code), _redact(str(reason or f"{args[0]} failed")))
        return response["value"]
    except (KeyError, ValueError, TypeError, AttributeError):
        raise _CliError("INVALID_RESPONSE", f"Invalid {args[0]} response") from None


def validate_eprj3_file(file_path: Path, timeout_s: float = 30.0) -> FormatValidationResult:
    if file_path.suffix.lower() not in _SOURCE_TYPES:
        raise ValueError("Expected a source record stream, not a project index")
    try:
        result = _call(
            "format", "validate", "--file", str(file_path.resolve()), timeout_s=timeout_s
        )
        summary = result["summary"]
        errors = summary["error"]
        if type(errors) is not int or errors < 0:
            raise TypeError
        ok = result["ok"] is True and errors == 0
        return FormatValidationResult(
            file_path=file_path,
            ok=ok,
            error_count=0 if ok else max(1, errors),
            summary=summary,
            problems=result["problems"],
        )
    except (_CliError, KeyError, TypeError, ValueError) as exc:
        return FormatValidationResult(
            file_path=file_path,
            ok=False,
            error_count=1,
            error_code=exc.code if isinstance(exc, _CliError) else "INVALID_RESPONSE",
            reason=str(exc) if isinstance(exc, _CliError) else "Invalid format validation result",
        )


def validate_eprj3_project(project_dir: Path) -> ProjectValidationReport:
    paths = list(_files(project_dir))
    index_error = None
    try:
        index = _root_index(project_dir)
        manifest, pages = _read_manifest(index)
        if not isinstance(manifest.get("name"), str) or not manifest["name"].strip():
            raise ValueError("Missing project name")
        for _, schematic, title in pages:
            if not (project_dir / "sch" / schematic / f"{title}.esch2").is_file():
                raise ValueError(f"Missing indexed page: {schematic}/{title}.esch2")
    except (OSError, ValueError) as exc:
        index_error = _redact(str(exc))
    files = [validate_eprj3_file(p) for p in paths if p.suffix.lower() in _SOURCE_TYPES]
    return ProjectValidationReport(project_dir=project_dir, index_error=index_error, files=files)


def _sessions() -> dict[str, dict]:
    entries = _call("session", "list")
    if not isinstance(entries, list):
        raise _CliError("INVALID_RESPONSE", "Invalid session list")
    sessions = {}
    for entry in entries:
        if not isinstance(entry, dict) or not entry.get("sessionId"):
            raise _CliError("INVALID_RESPONSE", "Missing session ID")
        sid = str(entry["sessionId"])
        if sid in sessions:
            raise _CliError("INVALID_RESPONSE", "Duplicate session ID")
        sessions[sid] = (
            {k: entry.get(k) for k in ("origin", "headless", "path", "status")}
            if entry.get("origin") == "cli"
            else {}
        )
    return sessions


class LcedaHeadlessSession:
    """Own one newly opened, hidden CLI session on a copy. Expose only a fixed read probe."""

    def __init__(self, copy_index: Path):
        self._index = copy_index.resolve()
        self._session_id: str | None = None
        self.closed = False

    @property
    def session_id(self) -> str | None:
        return self._session_id

    def _check_owner(self, sid: str) -> None:
        entry = _sessions().get(sid, {})
        if not (
            entry.get("origin") == "cli"
            and entry.get("headless") is True
            and entry.get("status") == "alive"
            and entry.get("path")
            and Path(entry["path"]).resolve() == self._index
        ):
            raise _CliError("UNSAFE_SESSION", "Cannot verify ownership of hidden CLI session")

    def __enter__(self):
        if self._session_id is not None:
            raise RuntimeError("Session already in use")
        if (
            self._index.is_relative_to(_TEMPLATES.resolve())
            or self._index.suffix.lower() != ".eprj3"
        ):
            raise ValueError("Expected a copy index outside templates")
        previous = _sessions()
        opened = _call("open", "--headless", "true", "--path", str(self._index), timeout_s=65)
        if not isinstance(opened, dict) or not opened.get("sessionId"):
            raise _CliError("INVALID_RESPONSE", "Missing open session ID")
        sid = str(opened["sessionId"])
        if sid in previous or opened.get("origin") == "user" or opened.get("headless") is False:
            raise _CliError("UNSAFE_SESSION", "Refused existing or user session")
        self._check_owner(sid)
        self._session_id = sid
        self.closed = False
        return self

    def invoke_readonly(self) -> str:
        sid = self._session_id
        if sid is None:
            raise RuntimeError("Session is not open")
        self._check_owner(sid)
        state = _call(
            "invoke",
            "--session",
            sid,
            "--code",
            "const path = __CLI__.args.path; "
            "await eda.dmt_Project.waitForReady(path, 10000); "
            "return await eda.dmt_Project.getReadyState(path);",
            "--args",
            json.dumps({"path": str(self._index)}),
        )
        if state not in ("ready", "notLoaded", "loading", "failed"):
            raise _CliError("INVALID_RESPONSE", "Unexpected project readiness state")
        return state

    def __exit__(self, exc_type, exc_value, traceback):
        sid = self._session_id
        if sid is not None:
            self._check_owner(sid)
            result = _call("session", "close", "--session", sid, "--destroy")
            if (
                not isinstance(result, dict)
                or str(result.get("sessionId")) != sid
                or result.get("status") != "closed"
            ):
                raise _CliError("CLOSE_UNCONFIRMED", "CLI did not confirm session destruction")
            self._session_id = None
            self.closed = True


def probe_cli_capabilities(sample_project: Path | None = None) -> CliProbeReport:
    """Check the bridge and optionally exercise the full read-only flow on a temporary copy."""
    report = CliProbeReport()
    try:
        help_result = _run("--help")
        match = re.search(rb"JLCEDA Pro ([\w.\-]+)", help_result.stdout)
        if help_result.returncode or not match:
            raise _CliError("UNKNOWN_VERSION", "Cannot read CLI version from --help")
        report.version = match[1].decode("ascii")
        doctor = _call("doctor")
        report.connected = doctor["connected"] is True
        report.version_match = doctor["versionMatch"] is True
        report.bridge_version = doctor.get("bridgeVersion")
        report.result_channel = doctor["resultChannel"] is True
        report.mode = _call("mode", "query")["mode"]
        if not (report.connected and report.version_match and report.result_channel):
            raise _CliError("BRIDGE_UNAVAILABLE", "Doctor did not confirm a compatible bridge")
        if sample_project is not None:
            before = snapshot_project_hashes(sample_project)
            try:
                with TemporaryDirectory(prefix="powerpilot-eda-") as tmp:
                    copy = copy_eprj3_project(sample_project, Path(tmp) / sample_project.name)
                    session = LcedaHeadlessSession(copy.index_path)
                    try:
                        with session:
                            report.opened = True
                            report.project_state = session.invoke_readonly()
                            report.invoked = True
                    finally:
                        report.closed = session.closed
                    if report.project_state != "ready":
                        raise _CliError(
                            "PROJECT_NOT_READY", f"getReadyState: {report.project_state}"
                        )
            finally:
                _require_unchanged(sample_project, before)
        report.supported = True
    except _CliError as exc:
        report.error_code = exc.code
        report.reason = str(exc)
    except (OSError, KeyError, TypeError, ValueError) as exc:
        report.error_code = "PROBE_FAILED"
        report.reason = _redact(str(exc))
    return report
