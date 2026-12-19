"""Copy-only .eprj3 editing, diff readback, CLI validation and guardrails."""

import json
from pathlib import Path

import pytest
from test_eda_schematic_topology import SyntheticSheet

from powerpilot.eda import (
    ComponentParamEdit,
    edit_eprj3_copy,
    iter_records,
    snapshot_project_hashes,
    verify_project_hashes,
)

SAMPLE = Path(__file__).resolve().parents[1] / "templates/sample_test"


def test_edit_sample_copy_preserves_ids_validates_and_diffs(tmp_path):
    before_hashes = snapshot_project_hashes(SAMPLE)
    orig_page = SAMPLE / "sch/Schematic1_1/P1.esch2"
    orig_headers = [
        (hdr.get("type"), hdr.get("id"), hdr.get("ticket")) for _, hdr, _ in iter_records(orig_page)
    ]

    dest = tmp_path / "edited_sample"
    diff_file = tmp_path / "diff.json"
    res = edit_eprj3_copy(
        SAMPLE,
        dest,
        [
            ComponentParamEdit(
                designator="C1",
                value="47uF",
                attributes={"ESR": "5mΩ"},
                reason="Increase Cout and set explicit ESR",
            ),
            ComponentParamEdit(designator="L1", value="16uH", reason="Tune inductance"),
        ],
        new_project_name="edited_sample",
        write_diff_json=diff_file,
    )

    assert verify_project_hashes(SAMPLE, before_hashes)
    assert res.validation.ok and res.validation.error_count == 0
    assert res.readback_verified and res.diff.source_untouched
    assert not res.diff.net_topology_changed
    assert {d.designator for d in res.diff.component_diffs} == {"C1", "L1"}
    assert all(d.internal_ids_preserved for d in res.diff.component_diffs)
    assert (
        diff_file.is_file()
        and json.loads(diff_file.read_text(encoding="utf-8"))["source_untouched"]
    )

    # Every original record header (type, id, ticket) must remain untouched in place.
    edited_headers = [
        (hdr.get("type"), hdr.get("id"), hdr.get("ticket"))
        for _, hdr, _ in iter_records(dest / "sch/Schematic1_1/P1.esch2")
    ]
    assert edited_headers[: len(orig_headers)] == orig_headers


def test_edit_guardrails(tmp_path):
    # 1. Refuse in-place edit on template
    with pytest.raises(ValueError, match="outside"):
        edit_eprj3_copy(SAMPLE, SAMPLE, [ComponentParamEdit(designator="C1", value="47uF")])

    # 2. Refuse unitless value
    with pytest.raises(ValueError, match="unit_missing"):
        edit_eprj3_copy(SAMPLE, tmp_path / "u", [ComponentParamEdit(designator="C1", value="47")])

    # 3. Refuse unauthorized BOM/LCSC change
    with pytest.raises(ValueError, match="allow_bom_part_change"):
        ComponentParamEdit(designator="C1", lcsc="C999999")

    # 4. Refuse auto-writeback when target component has unit_missing/ambiguity
    s = SyntheticSheet()
    s.symbol("cap", ["1", "2"])
    s.page()
    s.add("COMPONENT", "c1", partId="A", x=0, y=0)
    s.attr("c1", "Designator", "C1")
    s.attr("c1", "Symbol", "cap")
    s.attr("c1", "Value", "22")
    s.wire("w", 0, 0, 10, 0)
    src = tmp_path / "ambiguous_src"
    src.mkdir()
    s.read(src)
    with pytest.raises(ValueError, match="Auto-writeback blocked"):
        edit_eprj3_copy(
            src, tmp_path / "ambiguous_dst", [ComponentParamEdit(designator="C1", value="47uF")]
        )
