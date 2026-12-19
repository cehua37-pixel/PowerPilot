import json
import shutil
import subprocess
from hashlib import sha256
from pathlib import Path

import pytest

from powerpilot.eda.eprj3_reader import Component, iter_records, read_eprj3

PROJECT = Path(__file__).resolve().parents[1] / "templates/sample_test"
INDEX = PROJECT / "sample_test.eprj3"
PAGE = Path("sch/Schematic1_1/P1.esch2")


def test_real_components_read_only():
    before = {p: sha256(p.read_bytes()).digest() for p in PROJECT.rglob("*") if p.is_file()}
    parts = read_eprj3(INDEX)
    assert parts == read_eprj3(PROJECT)
    assert all(sha256(p.read_bytes()).digest() == digest for p, digest in before.items())
    assert len(parts) == 7
    assert {(p.schematic, p.sheet) for p in parts} == {("Schematic1_1", "P1")}
    assert {p.designator: (p.value, p.lcsc) for p in parts} == {
        "L1": ("10uH", "C168076"),
        "C1": ("22uF", "C45783"),
        "R1": ("100Ω", "C35218"),
        "R2": ("100Ω", "C35218"),
        "R3": ("10kΩ", "C25804"),
        "Q1": (None, "C700953"),
        "J1": (None, "C358684"),
    }
    by_ref = {p.designator: p for p in parts}
    assert by_ref["L1"].attributes["DC Resistance(DCR)"] == "62mΩ"
    assert by_ref["Q1"].attributes["RDS(on)"] == "27mΩ@4.5V"
    assert by_ref["Q1"].footprint == "SOT-23"
    assert "ESR" not in by_ref["C1"].attributes


@pytest.mark.parametrize(
    "source",
    [PAGE, "sch/Schematic1_1/Schematic1_1.ecfg", "pcb/PCB1.epcb2", "panel/Panel1.epan2"],
)
def test_cli_validate(source):
    exe = shutil.which("lceda-pro.exe")
    if not exe:
        raise FileNotFoundError("lceda-pro.exe not in PATH")
    proc = subprocess.run(
        [exe, "format", "validate", "--file", PROJECT / source],
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, (proc.stderr, proc.stdout)
    report = json.loads(proc.stdout)
    assert report["ok"], report
    result = report["value"]
    assert result["ok"] and result["summary"]["error"] == 0, result["problems"]
    assert set(result["summary"]["byCode"]) <= {"COMPANION_MISSING", "REF_UNVERIFIABLE"}


def test_invalid_project(tmp_path):
    index = tmp_path / INDEX.name
    with pytest.raises(FileNotFoundError):
        read_eprj3(index)
    index.write_text("{", encoding="utf-8")
    with pytest.raises(ValueError, match="sample_test.eprj3"):
        read_eprj3(index)
    shutil.copyfile(INDEX, index)
    with pytest.raises(FileNotFoundError, match="P1.esch2"):
        read_eprj3(index)
    page = tmp_path / PAGE
    page.parent.mkdir(parents=True)
    for broken in ["no delimiter", '{"type":"DOCHEAD"}||{bad json}|']:
        page.write_text(broken, encoding="utf-8")
        with pytest.raises(ValueError, match="P1.esch2:1"):
            read_eprj3(index)


@pytest.mark.parametrize("ending", ["", "|"])
def test_last_empty_attr_deletes_previous_record(tmp_path, ending):
    index = tmp_path / "fixture.eprj3"
    index.write_text(
        json.dumps(
            {
                "format": "folder",
                "profile": {
                    "sheets": {"p": {"title": "P1", "schematic_uuid": "s"}},
                    "schematics": {"s": {"name": "Schematic1_1"}},
                },
            }
        ),
        encoding="utf-8",
    )
    page = tmp_path / PAGE
    page.parent.mkdir(parents=True)
    page.write_text(
        '{"type":"DOCHEAD"}||{"docType":"SCH_PAGE","uuid":"p"}|\n'
        '{"type":"COMPONENT","id":"c"}||{}|\n'
        '{"type":"ATTR","id":"r"}||{"parentId":"c","key":"Designator","value":"R1"}|\n'
        '{"type":"ATTR","id":"x"}||{"parentId":"c","key":"Value","value":"1k"}|\n'
        '{"type":"ATTR","id":"x"}||' + ending,
        encoding="utf-8",
    )
    assert list(iter_records(page))[-1] == (5, {"type": "ATTR", "id": "x"}, None)
    [part] = read_eprj3(index)
    assert part.designator == "R1" and part.value is None
    assert "Value" not in part.attributes
    with pytest.raises(ValueError, match="extra_forbidden"):
        Component(**part.model_dump(), unknown=True)


@pytest.mark.parametrize(
    "missing",
    [
        "format",
        "profile",
        "sheets",
        "schematics",
        "title",
        "schematic_uuid",
        "name",
    ],
)
def test_missing_index_key_includes_path(tmp_path, missing):
    sheet = {"title": "P1", "schematic_uuid": "s"}
    schematic = {"name": "Main"}
    profile = {"sheets": {"p": sheet}, "schematics": {"s": schematic}}
    manifest = {"format": "folder", "profile": profile}
    for mapping in (manifest, profile, sheet, schematic):
        mapping.pop(missing, None)
    index = tmp_path / "broken.eprj3"
    index.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="broken.eprj3") as error:
        read_eprj3(index)
    assert isinstance(error.value.__cause__, KeyError)


@pytest.mark.parametrize("profile", [None, [], {"sheets": [], "schematics": {}}])
def test_wrong_index_type_includes_path(tmp_path, profile):
    index = tmp_path / "broken.eprj3"
    index.write_text(json.dumps({"format": "folder", "profile": profile}), encoding="utf-8")
    with pytest.raises(ValueError, match="broken.eprj3") as error:
        read_eprj3(index)
    assert isinstance(error.value.__cause__, TypeError)
