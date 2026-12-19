"""Command-line entry point for PowerPilot."""

from __future__ import annotations

import json
import sys
from argparse import ArgumentParser, Namespace
from datetime import datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

from pydantic import ValidationError


def _build_parser() -> ArgumentParser:
    from powerpilot.simulation.report import SUITES

    parser = ArgumentParser(
        prog="powerpilot",
        description="PowerPilot power supply design and simulation",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {version('powerpilot')}")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser(
        "demo-buck", help="Run the nominal open-loop Buck and write an offline report"
    )

    design_parser = commands.add_parser(
        "design",
        help="Run deterministic synchronous Buck power-stage sizing and write JSON/Markdown reports",
    )
    design_parser.add_argument(
        "--spec-json",
        type=Path,
        default=None,
        help="Optional path to a BuckDesignSpec JSON file (all SI base units)",
    )
    design_parser.add_argument(
        "--vin-min",
        type=float,
        default=None,
        help="Minimum input voltage in V (SI, e.g. 9.0)",
    )
    design_parser.add_argument(
        "--vin-nom",
        type=float,
        default=None,
        help="Nominal input voltage in V (SI, e.g. 12.0)",
    )
    design_parser.add_argument(
        "--vin-max",
        type=float,
        default=None,
        help="Maximum input voltage in V (SI, e.g. 16.0)",
    )
    design_parser.add_argument(
        "--vout",
        type=float,
        default=None,
        help="Target output voltage in V (SI, e.g. 5.0)",
    )
    design_parser.add_argument(
        "--iout",
        type=float,
        default=None,
        help="Maximum full-load output current in A (SI, e.g. 3.0)",
    )
    design_parser.add_argument(
        "--fsw",
        type=float,
        default=None,
        help="Switching frequency in Hz (SI, e.g. 200000)",
    )
    design_parser.add_argument(
        "--vout-ripple",
        type=float,
        default=None,
        help="Maximum allowable peak-to-peak output voltage ripple in V (SI, e.g. 0.05)",
    )
    design_parser.add_argument(
        "--catalog-json",
        type=Path,
        default=None,
        help="Optional custom/verified component catalog JSON merged onto the default catalog",
    )
    design_parser.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="Output directory for design_report.json and design_report.md "
        "(default: runs/phase2_design/<timestamp>/)",
    )
    sim = commands.add_parser(
        "simulate", help="Run Buck simulations and write JSON/Markdown reports"
    )
    sim.add_argument(
        "--suite",
        choices=SUITES,
        default="full",
        help="quick runs ideal and parasitic nominal ngspice cases",
    )
    sim.add_argument("--design-json", type=Path, help="Phase-2 design_report.json")
    sim.add_argument(
        "--skip-ltspice",
        action="store_true",
        help="Report ngspice only, without an agreement verdict",
    )
    sim.add_argument(
        "--out-dir", type=Path, help="New or empty directory (default runs/phase3_sim/<timestamp>)"
    )
    for option, unit in (
        ("vin-min", "V"),
        ("vin-nom", "V"),
        ("vin-max", "V"),
        ("vout", "V"),
        ("iout", "A"),
        ("fsw", "Hz"),
    ):
        sim.add_argument("--" + option, type=float, metavar=unit)

    eda = commands.add_parser("eda", help="Inspect, export BOM, extract netlists and run Case B")
    eda_sub = eda.add_subparsers(dest="eda_command")

    eda_inspect = eda_sub.add_parser("inspect", help="Inspect schematic nets and Buck topology")
    eda_inspect.add_argument("project", type=Path, help="Path to .eprj3 folder or index file")

    eda_extract = eda_sub.add_parser(
        "extract-netlist", help="Extract a SPICE netlist from a sync Buck .eprj3 project"
    )
    eda_extract.add_argument("project", type=Path)
    eda_extract.add_argument("--out", type=Path, required=True, help="Output .cir file path")
    eda_extract.add_argument("--vin", type=float, default=12.0)
    eda_extract.add_argument("--vout", type=float, default=5.0)
    eda_extract.add_argument("--iout", type=float, default=3.0)
    eda_extract.add_argument("--fsw", type=float, default=200e3)

    eda_bom = eda_sub.add_parser("export-bom", help="Export and verify schematic BOM consistency")
    eda_bom.add_argument("project", type=Path)
    eda_bom.add_argument("--out-dir", type=Path, required=True)

    eda_case_b = eda_sub.add_parser(
        "case-b",
        help="Run Case B fault injection, diagnosis, copy repair and paired re-verification",
    )
    eda_case_b.add_argument("--baseline", type=Path, default=None)
    eda_case_b.add_argument(
        "--fault", choices=("high_esr", "low_cout", "low_inductance"), default="high_esr"
    )
    eda_case_b.add_argument("--out-dir", type=Path, default=None)

    bench = commands.add_parser(
        "bench", help="Validate real oscilloscope captures and align against open-loop simulation"
    )
    bench_sub = bench.add_subparsers(dest="bench_command")
    bench_val = bench_sub.add_parser("validate", help="Validate a bench capture folder")
    bench_val.add_argument("--dir", dest="capture_dir", type=Path, required=True)
    bench_align = bench_sub.add_parser(
        "align", help="Align a validated bench capture with matched open-loop simulation"
    )
    bench_align.add_argument("--dir", dest="capture_dir", type=Path, required=True)
    bench_align.add_argument("--out-dir", type=Path, default=None)
    return parser


def _run_design_command(args: Namespace) -> int:
    from powerpilot.design import (
        BuckDesignSpec,
        design_buck,
        load_catalog_from_json,
        load_default_catalog,
        write_design_report,
    )

    try:
        raw_spec: dict[str, Any] = {}
        if args.spec_json is not None:
            loaded = json.loads(args.spec_json.read_text(encoding="utf-8"))
            if not isinstance(loaded, dict):
                raise ValueError("--spec-json must contain a JSON object")
            raw_spec.update(loaded)
        spec_json_keys = set(raw_spec.keys())

        cli_scalar_overrides = (
            ("vin_min_v", args.vin_min),
            ("vin_nom_v", args.vin_nom),
            ("vin_max_v", args.vin_max),
            ("vout_v", args.vout),
            ("fsw_hz", args.fsw),
            ("vout_ripple_max_v", args.vout_ripple),
        )
        for field_name, value in cli_scalar_overrides:
            if value is not None:
                raw_spec[field_name] = value

        if args.iout is not None:
            raw_spec["iout_max_a"] = args.iout
            if args.iout > 0.0:
                if "iout_step_high_a" not in spec_json_keys:
                    raw_spec["iout_step_high_a"] = args.iout
                if "iout_step_low_a" not in spec_json_keys:
                    raw_spec["iout_step_low_a"] = min(1.0, args.iout / 3.0)
                if "iout_min_a" not in spec_json_keys:
                    raw_spec["iout_min_a"] = min(0.3, 0.1 * args.iout)

        spec = BuckDesignSpec.model_validate(raw_spec)
        catalog = (
            load_catalog_from_json(args.catalog_json, merge_with_default=True)
            if args.catalog_json is not None
            else load_default_catalog()
        )
        result = design_buck(spec=spec, catalog=catalog)
        out_dir = (
            args.out_dir
            if args.out_dir is not None
            else Path("runs/phase2_design") / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        )
        json_path, md_path = write_design_report(result, out_dir)
    except (OSError, ValueError, KeyError, ValidationError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    nom = result.operating_points.nominal_point
    ind = result.inductor
    cout = result.output_capacitor
    cin = result.input_capacitor
    mos = result.mosfets
    loss = result.losses
    audit = result.margins

    print(
        f"Spec:   Vin={spec.vin_min_v:.3g}..{spec.vin_max_v:.3g} V (nom {spec.vin_nom_v:.3g} V) "
        f"-> Vout={spec.vout_v:.3g} V / {spec.iout_max_a:.3g} A @ {spec.fsw_hz / 1e3:.1f} kHz"
    )
    print(
        f"Duty:   D_ideal={nom.duty_ideal:.5f} | D_loss={nom.duty_loss:.5f} | "
        f"dIL_nom={nom.il_ripple_a:.4f} A ({nom.il_ripple_ratio * 100.0:.2f}%)"
    )
    print(
        f"L:      {ind.selected.part_id} ({ind.selected.inductance_h * 1e6:.3g} uH, "
        f"DCR {ind.selected.dcr_ohm * 1e3:.1f} mOhm, {ind.selected.data_origin})"
    )
    print(
        f"Cout:   {cout.n_parallel}x {cout.selected.part_id} "
        f"(Ceff={cout.c_eff_total_f * 1e6:.2f} uF, "
        f"Vrip_exact={cout.v_ripple_exact_rc_v * 1e3:.2f} mV / "
        f"upper={cout.v_ripple_sum_upper_v * 1e3:.2f} mV)"
    )
    print(
        f"Cin:    {cin.n_parallel}x {cin.selected.part_id} "
        f"(Irms_worst={cin.i_cin_rms_worst_a:.3f} A @ {cin.i_cin_rms_worst_vin_v:.2f} V, "
        f"D0.5={cin.worst_case_includes_d05})"
    )
    print(
        f"MOSFET: HS={mos.high_side.selected.part_id} | LS={mos.low_side.selected.part_id} "
        f"(Vds_ring={mos.v_ds_with_ringing_v:.2f} V)"
    )
    print(
        f"Eff:    nom={loss.nominal_efficiency_modeled * 100.0:.2f}% | "
        f"worst={loss.worst_efficiency_modeled * 100.0:.2f}% @ {loss.worst_efficiency_vin_v:.3g} V "
        f"(modeled upper bound; gate ref={loss.p_gate_drive_ref_w * 1e3:.2f} mW excluded)"
    )
    print(
        f"Audit:  overall={audit.overall_status} (electrical={audit.overall_electrical_status}) | "
        f"PASS={audit.pass_count} WARN={audit.warn_count} FAIL={audit.fail_count}"
    )
    print(f"JSON:   {json_path}")
    print(f"Report: {md_path}")
    return 0


def _run_simulate_command(args: Namespace) -> int:
    from powerpilot.design import BuckDesignResult, BuckDesignSpec, design_buck
    from powerpilot.simulation.report import default_output_dir, run_simulation_suite

    out = args.out_dir or default_output_dir()
    try:
        fields = {
            "vin_min_v": args.vin_min,
            "vin_nom_v": args.vin_nom,
            "vin_max_v": args.vin_max,
            "vout_v": args.vout,
            "iout_max_a": args.iout,
            "fsw_hz": args.fsw,
        }
        overrides = {k: v for k, v in fields.items() if v is not None}
        if args.design_json is not None:
            if overrides:
                raise ValueError("--design-json cannot be combined with design overrides")
            design = BuckDesignResult.model_validate_json(args.design_json.read_bytes())
        else:
            if args.iout is not None:
                overrides.update(
                    iout_step_high_a=args.iout,
                    iout_step_low_a=min(1.0, args.iout / 3),
                    iout_min_a=min(0.3, 0.1 * args.iout),
                )
            design = design_buck(BuckDesignSpec.model_validate(overrides))
        report = run_simulation_suite(
            design,
            out,
            suite=args.suite,
            skip_ltspice=args.skip_ltspice,
            design_source=args.design_json.name if args.design_json else "design_buck()",
        )
    except (OSError, ValueError, LookupError, RuntimeError, ArithmeticError) as exc:
        print(f"Simulation error: {exc}", file=sys.stderr)
        return 2
    print(
        f"{args.suite} / open_loop: {report.success_count} successful, {report.failed_count} failed"
    )
    for record in (report.ideal, report.parasitic):
        if record and record.window:
            w = record.window
            print(
                f"{record.inputs.model_fidelity}: Vout={w.vout_avg_v:.5f} V, "
                f"ripple={w.vout_ripple_pp_v * 1e3:.3f} mV ({record.attribution.ripple_dominant_cause}), "
                f"dIL={w.il_ripple_pp_a:.4f} A"
            )
    for sweep in (report.vin_sweep, report.load_sweep):
        if sweep:
            for key, point in sweep.worst_cases.items():
                if point:
                    print(
                        f"{sweep.axis} worst {key}={point.value:.6g} @ {point.vin_v:g} V / {point.iout_a:g} A"
                    )
            for p in sweep.points:
                if p.stress_flags and p.stress_flags.get("ls_vds_v") == "FAIL":
                    print(f"WARNING: {p.vin_v:g} V ls_vds_v FAIL ({p.v_sw_max_v:.3f} V)")
    if report.load_step:
        for step in (report.load_step.step_up, report.load_step.step_down):
            if step:
                time = (
                    "not recovered"
                    if step.recovery_time_s is None
                    else f"{step.recovery_time_s * 1e6:.2f} us"
                )
                print(f"{step.direction}: {time}, recovery_spec_pass={step.recovery_spec_pass}")
    if report.soft_start and report.soft_start.soft_start:
        soft = report.soft_start.soft_start
        print(
            f"Soft start: peak {soft.vout_startup_peak_v:.4f} V, inrush {soft.il_inrush_peak_a:.4f} A"
        )
    cross = report.cross_verify
    if cross:
        if cross.ltspice_skipped:
            print("LTspice skipped; agreement not assessed")
        else:
            print(
                "ngspice vs LTspice: "
                + ", ".join(
                    f"{k}={r.ng_vs_lt_pct:.4f}%"
                    for k, r in cross.comparisons.items()
                    if r.ng_vs_lt_pct is not None
                )
            )
            print(f"agreement_pass={cross.agreement_pass}")
    for name in ("sim_report.json", "sim_report.md"):
        print(out / name)
    for case in report.evidence:
        if case.status == "failed":
            print(
                f"{case.run_id}: {case.error_code.value} {case.error_message} ({case.stderr_log})",
                file=sys.stderr,
            )
    if cross and cross.agreement_pass is False:
        print("Cross verification failed. See sim_report.md for details.", file=sys.stderr)
        return 1
    return 1 if report.failed_count else 0


def _run_eda_command(args: Namespace) -> int:
    from powerpilot.eda import (
        DEFAULT_BASELINE_TEMPLATE,
        default_case_b_dir,
        export_bom,
        extract_buck_netlist,
        identify_buck_topology,
        read_schematic,
        run_case_b_workflow,
        verify_bom_consistency,
    )

    try:
        if args.eda_command == "inspect":
            graph = read_schematic(args.project)
            topo = identify_buck_topology(graph)
            print(
                f"Project: {graph.project_name} | components={len(graph.components)} | "
                f"nets={len(graph.nets)} | complete_sync_buck={topo.is_complete_sync_buck}"
            )
            if topo.missing_roles:
                print("Missing:", ", ".join(topo.missing_roles))
            return 0
        if args.eda_command == "extract-netlist":
            res = extract_buck_netlist(
                args.project,
                vin_v=args.vin,
                vout_target_v=args.vout,
                iout_a=args.iout,
                fsw_hz=args.fsw,
            )
            written = res.bundle.write(args.out)
            print(f"Extracted {len(res.designator_to_spice_instance)} devices -> {written}")
            return 0
        if args.eda_command == "export-bom":
            bom = export_bom(args.project, args.out_dir)
            check = verify_bom_consistency(args.project, bom.csv_path)
            print(f"BOM rows={bom.row_count} | consistent={check.ok} | {bom.csv_path}")
            return 0 if check.ok else 1
        if args.eda_command == "case-b":
            out = args.out_dir or default_case_b_dir()
            report = run_case_b_workflow(
                baseline_project=args.baseline or DEFAULT_BASELINE_TEMPLATE,
                out_dir=out,
                fault_kind=args.fault,
            )
            print(
                f"Case B ({report.fault_kind}): verdict={report.verdict} | "
                f"baseline_untouched={report.baseline_untouched} | "
                f"cli_ok={report.fault_cli_ok and report.repaired_cli_ok} | "
                f"bom_ok={report.fault_bom_check.ok and report.repaired_bom_check.ok}"
            )
            for row in report.paired_matrix:
                print(
                    f"  Vin={row.vin_v:g}V: {row.fault_vout_ripple_mv:.2f} -> "
                    f"{row.repaired_vout_ripple_mv:.2f} mV pp ({row.fault_cause} -> {row.repaired_cause})"
                )
            print(out / "case_b_report.md")
            return 0 if report.verdict == "修复通过" else 1
    except (OSError, ValueError, RuntimeError, ValidationError) as exc:
        print(f"EDA error: {exc}", file=sys.stderr)
        return 2
    print("Usage: powerpilot eda {inspect|extract-netlist|export-bom|case-b}", file=sys.stderr)
    return 2


def _run_bench_command(args: Namespace) -> int:
    from powerpilot.analysis.measurement import (
        align_bench_with_simulation,
        default_bench_dir,
        validate_bench_capture,
    )

    try:
        if args.bench_command == "validate":
            rep = validate_bench_capture(args.capture_dir)
            print(
                f"Bench validate ({rep.capture_id}): ok={rep.ok} | "
                f"evidence={rep.evidence_status} | warnings={len(rep.warnings)}"
            )
            for w in rep.warnings:
                print(f"  WARN: {w}")
            return 0 if rep.ok else 1
        if args.bench_command == "align":
            out = args.out_dir or default_bench_dir(args.capture_dir.name)
            rep = align_bench_with_simulation(args.capture_dir, out)
            print(
                f"Bench align ({rep.capture_id} / open_loop): evidence={rep.evidence_status} | "
                f"closed_loop_pass={rep.can_claim_closed_loop_pass}"
            )
            for d in rep.deviations:
                if d.measured is not None and d.simulated is not None:
                    print(
                        f"  {d.metric}: meas={d.measured:.4f} vs sim={d.simulated:.4f} {d.unit} "
                        f"({d.rel_diff_pct:.2f}%)"
                    )
            print(out / "bench_alignment.md")
            return 0
    except (OSError, ValueError, RuntimeError, ValidationError) as exc:
        print(f"Bench error: {exc}", file=sys.stderr)
        return 2
    print("Usage: powerpilot bench {validate|align} --dir <capture_dir>", file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "demo-buck":
        from powerpilot.demo import demo_buck

        demo_buck()
        return 0
    if args.command == "design":
        return _run_design_command(args)
    if args.command == "simulate":
        return _run_simulate_command(args)
    if args.command == "eda":
        return _run_eda_command(args)
    if args.command == "bench":
        return _run_bench_command(args)
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
