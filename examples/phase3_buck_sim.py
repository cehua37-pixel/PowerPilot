"""Run the full open-loop Buck suite from the project root."""

from powerpilot.design import design_buck
from powerpilot.simulation.report import default_output_dir, run_simulation_suite

if __name__ == "__main__":
    out = default_output_dir()
    report = run_simulation_suite(design_buck(), out)
    print(out / "sim_report.md")
    print(out / "sim_report.json")
    if report.failed_count or not report.cross_verify.agreement_pass:
        raise SystemExit(1)
