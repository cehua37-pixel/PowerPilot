"""End-to-end tests for the sync Buck .eprj3 template, BOM audit and Case B loop."""

from powerpilot.cli import main
from powerpilot.eda import (
    DEFAULT_BASELINE_TEMPLATE,
    build_spice_model_map,
    export_bom,
    identify_buck_topology,
    read_schematic,
    run_case_b_workflow,
    snapshot_project_hashes,
    validate_eprj3_project,
    verify_bom_consistency,
    verify_project_hashes,
)


def test_sync_buck_baseline_template_valid_and_no_fake_lcsc(tmp_path):
    assert DEFAULT_BASELINE_TEMPLATE.is_dir()
    validation = validate_eprj3_project(DEFAULT_BASELINE_TEMPLATE)
    assert validation.ok and validation.error_count == 0

    graph = read_schematic(DEFAULT_BASELINE_TEMPLATE)
    topo = identify_buck_topology(graph)
    model_map = build_spice_model_map(graph, topo)
    assert topo.is_complete_sync_buck and not model_map.blockers
    assert all(c.lcsc is None for c in model_map.components)

    bom = export_bom(DEFAULT_BASELINE_TEMPLATE, tmp_path / "bom")
    check = verify_bom_consistency(DEFAULT_BASELINE_TEMPLATE, bom.csv_path)
    assert check.ok and bom.row_count == len(graph.components)


def test_case_b_high_esr_end_to_end_and_cli(tmp_path):
    before = snapshot_project_hashes(DEFAULT_BASELINE_TEMPLATE)
    out = tmp_path / "case_b_esr"
    report = run_case_b_workflow(DEFAULT_BASELINE_TEMPLATE, out, fault_kind="high_esr")

    assert verify_project_hashes(DEFAULT_BASELINE_TEMPLATE, before)
    assert report.baseline_untouched and report.fault_cli_ok and report.repaired_cli_ok
    assert report.fault_bom_check.ok and report.repaired_bom_check.ok
    assert not report.fault_net_topology_changed and not report.repair_net_topology_changed
    assert report.fault_reproduced and report.verdict == "修复通过"
    assert len(report.paired_matrix) == 3
    for row in report.paired_matrix:
        assert row.fault_vout_ripple_mv > 50.0
        assert row.fault_cause == "esr_dominant"
        assert row.repaired_vout_ripple_mv <= 50.0
        assert row.repaired_cause == "capacitive_dominant"
    assert (out / "case_b_report.json").is_file() and (out / "case_b_report.md").is_file()

    # Exercise CLI commands cleanly
    assert main(["eda", "inspect", str(DEFAULT_BASELINE_TEMPLATE)]) == 0
    assert (
        main(
            [
                "eda",
                "export-bom",
                str(DEFAULT_BASELINE_TEMPLATE),
                "--out-dir",
                str(tmp_path / "cbom"),
            ]
        )
        == 0
    )


def test_case_b_low_cout_nominal_point(tmp_path):
    report = run_case_b_workflow(
        DEFAULT_BASELINE_TEMPLATE,
        tmp_path / "case_b_cout",
        fault_kind="low_cout",
        vin_points=(12.0,),
    )
    assert report.verdict == "修复通过"
    [row] = report.paired_matrix
    assert row.fault_vout_ripple_mv > 50.0 and row.fault_cause == "capacitive_dominant"
    assert row.repaired_vout_ripple_mv <= 50.0
