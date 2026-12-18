"""Example script: run synchronous Buck design calculation and write JSON/Markdown reports."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from powerpilot.design import design_buck, write_design_report

ROOT = Path(__file__).resolve().parents[1]


def main() -> tuple[Path, Path]:
    result = design_buck()
    out_dir = ROOT / "runs/phase2_design" / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    json_path, md_path = write_design_report(result, out_dir)
    nom = result.operating_points.nominal_point
    print(
        f"Nominal D_loss={nom.duty_loss:.5f} | L={result.inductor.selected.part_id} | "
        f"Eff_worst={result.losses.worst_efficiency_modeled * 100.0:.2f}% | "
        f"Audit={result.margins.overall_status} "
        f"(P={result.margins.pass_count}/W={result.margins.warn_count}/F={result.margins.fail_count})"
    )
    print(json_path)
    print(md_path)
    return json_path, md_path


if __name__ == "__main__":
    main()
