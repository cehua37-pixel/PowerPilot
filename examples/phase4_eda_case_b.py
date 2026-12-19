"""Run the Phase 4 Case B end-to-end EDA fault diagnosis and paired repair loop."""

from powerpilot.eda import run_case_b_workflow


def main() -> None:
    report = run_case_b_workflow(fault_kind="high_esr")
    print(f"Verdict: {report.verdict} (baseline untouched={report.baseline_untouched})")
    for row in report.paired_matrix:
        print(
            f"Vin={row.vin_v:g} V: {row.fault_vout_ripple_mv:.2f} -> "
            f"{row.repaired_vout_ripple_mv:.2f} mV pp ({row.fault_cause} -> {row.repaired_cause})"
        )


if __name__ == "__main__":
    main()
