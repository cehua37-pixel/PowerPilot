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


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "demo-buck":
        from powerpilot.demo import demo_buck

        demo_buck()
        return 0
    if args.command == "design":
        return _run_design_command(args)
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
