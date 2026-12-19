import json
import subprocess
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

import pytest

from powerpilot.eda import (
    LcedaHeadlessSession,
    cli_bridge,
    copy_eprj3_project,
    find_lceda_pro,
    probe_cli_capabilities,
    read_eprj3,
    snapshot_project_hashes,
    validate_eprj3_file,
    validate_eprj3_project,
    verify_project_hashes,
)

PROJECT = Path(__file__).resolve().parents[1] / "templates/sample_test"
INDEX = PROJECT / "sample_test.eprj3"


@contextmanager
def unchanged_project():
    before = snapshot_project_hashes(PROJECT)
    try:
        yield before
    finally:
        assert verify_project_hashes(PROJECT, before)


def test_find_cli_precedence(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    local = tmp_path / "Programs/lceda-pro-4/lceda-pro.exe"
    local.parent.mkdir(parents=True)
    local.touch()
    monkeypatch.setattr(cli_bridge.shutil, "which", lambda _: None)
    monkeypatch.delenv("LCEDA_PRO_PATH", raising=False)
    assert find_lceda_pro() == local
    configured = tmp_path / "configured.exe"
    configured.touch()
    (tmp_path / ".env").write_text("LCEDA_PRO_PATH=configured.exe\n", encoding="utf-8")
    assert find_lceda_pro() == configured
    monkeypatch.setenv("LCEDA_PRO_PATH", str(local))
    assert find_lceda_pro() == local
    monkeypatch.setattr(cli_bridge.shutil, "which", lambda _: str(configured))
    assert find_lceda_pro() == configured


def test_hashes_cover_all_files(tmp_path):
    folder = tmp_path / "nested"
    folder.mkdir()
    file = folder / ".hidden"
    file.write_bytes(b"test")
    before = snapshot_project_hashes(tmp_path)
    assert before == {"nested/.hidden": sha256(b"test").hexdigest()}
    (tmp_path / "extra").touch()
    assert not verify_project_hashes(tmp_path, before)
    (tmp_path / "extra").unlink()
    file.write_bytes(b"changed")
    assert not verify_project_hashes(tmp_path, before)
    file.unlink()
    assert not verify_project_hashes(tmp_path, before)


def test_refuse_unsafe_destinations(tmp_path):
    with unchanged_project():
        for dst in (PROJECT, PROJECT / "nested", PROJECT / "sch" / ".." / "nested"):
            with pytest.raises(ValueError, match="outside"):
                copy_eprj3_project(PROJECT, dst)
        (tmp_path / "occupied").touch()
        with pytest.raises(ValueError, match="empty"):
            copy_eprj3_project(PROJECT, tmp_path)


@pytest.mark.parametrize("name", ["", "..", "../outside", r"..\outside", "C:escape", "NUL", "x."])
def test_refuse_unsafe_names(tmp_path, name):
    with unchanged_project(), pytest.raises(ValueError, match="name"):
        copy_eprj3_project(PROJECT, tmp_path / "copy", name)
    assert not (tmp_path / "copy").exists()


def test_real_cli_project_and_damaged_copy(tmp_path):
    with unchanged_project() as before:
        report = validate_eprj3_project(PROJECT)
        assert report.ok and report.error_count == 0 and report.index_error is None
        assert {f.file_path.suffix for f in report.files} == {".esch2", ".epcb2", ".epan2", ".ecfg"}
        assert all(f.ok and f.summary["error"] == 0 for f in report.files)

        copy = copy_eprj3_project(PROJECT, tmp_path, "renamed")
        assert copy.validation.ok and copy.source_hashes == before
        assert copy.index_path == tmp_path / "renamed.eprj3"
        assert not (tmp_path / INDEX.name).exists()
        assert json.loads(copy.index_path.read_bytes()) == {
            **json.loads(INDEX.read_bytes()),
            "name": "renamed",
        }
        assert read_eprj3(tmp_path) == read_eprj3(PROJECT)
        after = snapshot_project_hashes(tmp_path)
        after.pop("renamed.eprj3")
        assert after == {key: value for key, value in before.items() if key != INDEX.name}

        page = next(tmp_path.rglob("*.esch2"))
        with page.open("ab") as stream:
            stream.write(b"\nBROKEN|")
        damaged = validate_eprj3_project(tmp_path)
        assert not damaged.ok and damaged.error_count > 0
        [failure] = [f for f in damaged.files if not f.ok]
        assert failure.file_path == page and failure.summary["error"] > 0
        assert any(p["severity"] == "error" for p in failure.problems)


def test_failed_validation_still_checks_source(monkeypatch, tmp_path):
    checked = []

    def verify(path, expected):
        checked.append(path)
        return verify_project_hashes(path, expected)

    def reject(*args, **kwargs):
        return subprocess.CompletedProcess(args, 1, b'{"ok":false}', b"")

    monkeypatch.setattr(cli_bridge, "verify_project_hashes", verify)
    monkeypatch.setattr(subprocess, "run", reject)
    with unchanged_project(), pytest.raises(ValueError, match="validation failed"):
        copy_eprj3_project(PROJECT, tmp_path)
    assert checked == [tmp_path.resolve(), PROJECT.resolve()]


def test_index_is_checked_locally(tmp_path, monkeypatch):
    index = tmp_path / "broken.eprj3"
    index.write_text('{"format":"folder"}', encoding="utf-8")
    monkeypatch.setattr(cli_bridge, "_run", lambda *a, **kw: pytest.fail("unexpected CLI call"))
    report = validate_eprj3_project(tmp_path)
    assert not report.ok and report.error_count == 1
    assert "broken.eprj3" in report.index_error
    with pytest.raises(ValueError):
        validate_eprj3_file(index)


@pytest.mark.parametrize(
    "response,code",
    [
        (b'{"ok":false,"error":{"code":"DENIED","message":"failed"}}', "DENIED"),
        (b"not json", "INVALID_RESPONSE"),
        (b'{"ok":true,"value":{"ok":true,"summary":{}}}', "INVALID_RESPONSE"),
        (None, "TIMEOUT"),
    ],
)
def test_bad_cli_result_is_not_success(monkeypatch, tmp_path, response, code):
    def run(args, **options):
        assert options == {"capture_output": True, "timeout": 2, "check": False}
        if response is None:
            raise subprocess.TimeoutExpired(args, 2)
        return subprocess.CompletedProcess(args, 0, response, b"")

    monkeypatch.setattr(cli_bridge, "find_lceda_pro", lambda: Path("lceda-pro.exe"))
    monkeypatch.setattr(subprocess, "run", run)
    result = validate_eprj3_file(tmp_path / "page.esch2", timeout_s=2)
    assert not result.ok and result.error_count == 1 and result.error_code == code


@pytest.fixture
def fake_cli(monkeypatch):
    calls = []
    user = {"origin": "user", "sessionId": "existing", "status": "alive"}
    own = {"origin": "cli", "sessionId": "own", "status": "alive", "headless": True}
    sessions = [user]
    options = {}

    def run(args, **kwargs):
        _, *cmd = args
        calls.append(cmd)
        result = None
        if cmd == ["--help"]:
            return subprocess.CompletedProcess(args, 0, b"JLCEDA Pro 4.1.128.test\n", b"")
        if cmd == ["doctor"]:
            result = {"connected": True, "versionMatch": True, "resultChannel": True}
        elif cmd == ["mode", "query"]:
            result = {"mode": "ONLINE"}
        elif cmd[:2] == ["format", "validate"]:
            result = {"ok": True, "summary": {"error": 0}, "problems": []}
        elif cmd == ["session", "list"]:
            result = sessions
        elif cmd[0] == "open":
            assert cmd[1:4] == ["--headless", "true", "--path"]
            own["path"] = cmd[4]
            if options.get("reuse"):
                result = {"sessionId": "existing"}
            elif not options.get("open_error"):
                sessions.append(own)
                result = {"sessionId": "own", "headless": True}
        elif cmd[0] == "invoke":
            assert cmd[1:3] == ["--session", "own"]
            assert "getReadyState" in cmd[4]
            if options.get("nested_error"):
                result = {"ok": False, "error": {"code": "MODE_DENIED", "message": "unavailable"}}
            elif not options.get("invoke_error"):
                result = "ready"
        elif cmd == ["session", "close", "--session", "own", "--destroy"]:
            assert own["origin"] == "cli"
            own["status"] = "closed"
            result = own
        else:
            pytest.fail("Unapproved CLI command")
        if result is None:
            error = {"ok": False, "error": {"code": "MODE_DENIED", "message": "unavailable"}}
            return subprocess.CompletedProcess(args, 1, b"", json.dumps(error).encode())
        return subprocess.CompletedProcess(
            args, 0, json.dumps({"ok": True, "value": result}).encode(), b""
        )

    monkeypatch.setattr(cli_bridge, "find_lceda_pro", lambda: Path("lceda-pro.exe"))
    monkeypatch.setattr(subprocess, "run", run)
    return calls, own, options


def test_headless_rejects_template_before_calling_cli(fake_cli):
    calls, _, _ = fake_cli
    with pytest.raises(ValueError, match="outside templates"), LcedaHeadlessSession(INDEX):
        pytest.fail("opened a template")
    assert not calls


def test_session_finally_closes_only_own_id(tmp_path, fake_cli):
    calls, own, _ = fake_cli
    with pytest.raises(LookupError), LcedaHeadlessSession(tmp_path / "copy.eprj3") as session:
        assert session.session_id == "own"
        assert session.invoke_readonly() == "ready"
        raise LookupError
    assert session.closed and session.session_id is None and own["status"] == "closed"
    assert calls[-1] == ["session", "close", "--session", "own", "--destroy"]


@pytest.mark.parametrize("case", ["reuse", "user", "visible", "changed"])
def test_session_refuses_user_or_unverified_session(tmp_path, fake_cli, case):
    calls, own, options = fake_cli
    if case == "reuse":
        options["reuse"] = True
    elif case == "user":
        own["origin"] = "user"
    elif case == "visible":
        own["headless"] = False
    with (
        pytest.raises(RuntimeError, match="ownership|existing"),
        LcedaHeadlessSession(tmp_path / "copy.eprj3") as session,
    ):
        assert case == "changed"
        own["origin"] = "user"
        session.invoke_readonly()
    assert not any(c[0] == "invoke" or c[:2] == ["session", "close"] for c in calls)


@pytest.mark.parametrize("failure", ["open_error", "invoke_error", "nested_error", None])
def test_probe_handles_online_results(fake_cli, failure):
    calls, _, options = fake_cli
    options[failure] = True
    with unchanged_project():
        report = probe_cli_capabilities(PROJECT)
    assert report.mode == "ONLINE" and report.version == "4.1.128.test"
    assert report.supported == (failure is None)
    assert report.opened == report.closed == (failure != "open_error")
    if failure:
        assert report.error_code == "MODE_DENIED" and report.reason == "unavailable"
    else:
        assert report.invoked and report.project_state == "ready"
    [index] = [Path(c[-1]) for c in calls if c[0] == "open"]
    assert not index.is_relative_to(PROJECT) and not index.exists()
