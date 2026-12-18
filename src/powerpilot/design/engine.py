"""Top-level deterministic synchronous Buck power-stage design orchestration engine."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from powerpilot.design.catalog import ComponentCatalog, load_default_catalog
from powerpilot.design.losses import LossAnalysisResult, analyze_losses
from powerpilot.design.margins import MarginAuditResult, audit_design_margins
from powerpilot.design.operating_point import MultiPointOperatingSummary, ParasiticDrops
from powerpilot.design.schema import BuckDesignSpec
from powerpilot.design.sizing import (
    ComponentSelectionOverride,
    InductorSizingResult,
    InputCapSizingResult,
    MosfetSizingResult,
    OutputCapSizingResult,
    size_inductor,
    size_input_capacitor,
    size_mosfets,
    size_output_capacitor,
)

_MAX_COUPLED_ITERATIONS = 2


class BuckDesignResult(BaseModel):
    """Complete self-consistent synchronous Buck power-stage calculation result."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    schema_version: str = "1.0"
    spec: BuckDesignSpec
    operating_points: MultiPointOperatingSummary
    inductor: InductorSizingResult
    output_capacitor: OutputCapSizingResult
    input_capacitor: InputCapSizingResult
    mosfets: MosfetSizingResult
    losses: LossAnalysisResult
    margins: MarginAuditResult


def design_buck(
    spec: BuckDesignSpec | None = None,
    catalog: ComponentCatalog | None = None,
    overrides: ComponentSelectionOverride | None = None,
) -> BuckDesignResult:
    """Run the full deterministic Buck power-stage calculation, selection, loss, and margin flow.

    Performs an initial inductor + MOSFET selection followed by up to two coupled re-evaluations
    using the selected inductor DCR and hot MOSFET Rds(on) values, then sizes Cout/Cin and runs
    loss/margin analysis on the exact same converged ``MultiPointOperatingSummary`` so that duty
    cycles, inductor ripple currents, stresses, and losses remain bitwise consistent.
    """
    eff_spec = spec if spec is not None else BuckDesignSpec()
    eff_catalog = catalog if catalog is not None else load_default_catalog()
    temp_factor = eff_spec.assumptions.rds_on_temp_factor

    # Initial pass: candidate DCR included, MOSFET Rds(on) initialized to 0 ohm
    ind_res = size_inductor(eff_spec, eff_catalog, parasitics=None, override=overrides)
    mos_res = size_mosfets(eff_spec, ind_res, eff_catalog, override=overrides)
    prev_signature = (
        ind_res.selected.part_id,
        mos_res.high_side.selected.part_id,
        mos_res.low_side.selected.part_id,
    )

    # Coupled convergence passes (up to 2) feeding back selected DCR and hot Rds(on)
    for _ in range(_MAX_COUPLED_ITERATIONS):
        coupled_parasitics = ParasiticDrops(
            r_dcr_ohm=ind_res.selected.dcr_ohm,
            r_ds_on_hs_ohm=mos_res.high_side.selected.r_ds_on_ohm * temp_factor,
            r_ds_on_ls_ohm=mos_res.low_side.selected.r_ds_on_ohm * temp_factor,
        )
        ind_res = size_inductor(
            eff_spec,
            eff_catalog,
            parasitics=coupled_parasitics,
            override=overrides,
        )
        mos_res = size_mosfets(eff_spec, ind_res, eff_catalog, override=overrides)
        curr_signature = (
            ind_res.selected.part_id,
            mos_res.high_side.selected.part_id,
            mos_res.low_side.selected.part_id,
        )
        if curr_signature == prev_signature:
            break
        prev_signature = curr_signature

    # Guarantee final operating_summary matches the final selected (L, DCR, R_hs_hot, R_ls_hot)
    # even in a rare case where the second pass switched MOSFETs at the final iteration.
    final_parasitics = ParasiticDrops(
        r_dcr_ohm=ind_res.selected.dcr_ohm,
        r_ds_on_hs_ohm=mos_res.high_side.selected.r_ds_on_ohm * temp_factor,
        r_ds_on_ls_ohm=mos_res.low_side.selected.r_ds_on_ohm * temp_factor,
    )
    if ind_res.operating_summary.parasitics != final_parasitics:
        locked_ind_override = ComponentSelectionOverride(
            inductor_part_id=ind_res.selected.part_id,
            cout_part_id=overrides.cout_part_id if overrides is not None else None,
            cout_parallel=overrides.cout_parallel if overrides is not None else None,
            cin_part_id=overrides.cin_part_id if overrides is not None else None,
            cin_parallel=overrides.cin_parallel if overrides is not None else None,
            mosfet_hs_part_id=mos_res.high_side.selected.part_id,
            mosfet_ls_part_id=mos_res.low_side.selected.part_id,
        )
        aligned_ind = size_inductor(
            eff_spec,
            eff_catalog,
            parasitics=final_parasitics,
            override=locked_ind_override,
        )
        ind_res = aligned_ind.model_copy(
            update={
                "selection_source": ind_res.selection_source,
                "selection_notes": ind_res.selection_notes,
            }
        )
        aligned_mos = size_mosfets(eff_spec, ind_res, eff_catalog, override=locked_ind_override)
        mos_res = aligned_mos.model_copy(
            update={
                "high_side": aligned_mos.high_side.model_copy(
                    update={
                        "selection_source": mos_res.high_side.selection_source,
                        "selection_notes": mos_res.high_side.selection_notes,
                    }
                ),
                "low_side": aligned_mos.low_side.model_copy(
                    update={
                        "selection_source": mos_res.low_side.selection_source,
                        "selection_notes": mos_res.low_side.selection_notes,
                    }
                ),
            }
        )

    cout_res = size_output_capacitor(eff_spec, ind_res, eff_catalog, override=overrides)
    cin_res = size_input_capacitor(eff_spec, ind_res, eff_catalog, override=overrides)
    operating_points = ind_res.operating_summary
    loss_res = analyze_losses(
        eff_spec,
        ind_res,
        cout_res,
        cin_res,
        mos_res,
        operating_summary=operating_points,
    )
    margin_res = audit_design_margins(eff_spec, ind_res, cout_res, cin_res, mos_res, loss_res)

    return BuckDesignResult(
        spec=eff_spec,
        operating_points=operating_points,
        inductor=ind_res,
        output_capacitor=cout_res,
        input_capacitor=cin_res,
        mosfets=mos_res,
        losses=loss_res,
        margins=margin_res,
    )
