"""Unit tests for E24 helpers and provenance-tracked power component catalog."""

from __future__ import annotations

import json
import math
from itertools import pairwise
from pathlib import Path

import pytest
from pydantic import ValidationError

from powerpilot.design import (
    E24_MANTISSAS,
    CapacitorSpec,
    ComponentCatalog,
    InductorSpec,
    MosfetSpec,
    e24_candidates_in_range,
    load_catalog_from_json,
    load_default_catalog,
    nearest_e24,
    next_e24_up,
)
from powerpilot.eda.eprj3_reader import read_eprj3

ROOT = Path(__file__).resolve().parents[1]


def test_e24_series_and_rounding_helpers():
    assert len(E24_MANTISSAS) == 24
    assert list(E24_MANTISSAS) == sorted(E24_MANTISSAS)
    assert E24_MANTISSAS[0] == 1.0
    assert E24_MANTISSAS[-1] == 9.1

    assert nearest_e24(16.2037e-6) == pytest.approx(16e-6)
    assert next_e24_up(16.2037e-6) == pytest.approx(18e-6)
    assert next_e24_up(16e-6) == pytest.approx(16e-6)

    # Decade wrap-around
    assert nearest_e24(9.6e-6) == pytest.approx(10e-6)
    assert next_e24_up(9.5e-6) == pytest.approx(10e-6)

    in_range = e24_candidates_in_range(13.9e-6, 19.4e-6)
    assert in_range == pytest.approx([15e-6, 16e-6, 18e-6])

    for bad in (0.0, -1e-6, math.nan, math.inf, -math.inf, True):
        with pytest.raises(ValueError):
            nearest_e24(bad)
        with pytest.raises(ValueError):
            next_e24_up(bad)
        with pytest.raises(ValueError):
            e24_candidates_in_range(bad, 10e-6)

    with pytest.raises(ValueError):
        e24_candidates_in_range(20e-6, 10e-6)


def test_default_catalog_coverage_and_anti_fabrication_invariants():
    catalog = load_default_catalog()

    # Coverage across inductors, capacitors, and MOSFETs
    assert len(catalog.inductors) >= 10
    assert len(catalog.capacitors) >= 12
    assert len(catalog.mosfets) >= 6

    ind_values_uh = {round(ind.inductance_h * 1e6, 2) for ind in catalog.inductors}
    assert {4.7, 6.8, 10.0, 15.0, 16.0, 18.0, 22.0, 33.0, 47.0} <= ind_values_uh

    dielectrics = {cap.dielectric_type for cap in catalog.capacitors}
    assert dielectrics == {"MLCC_X7R", "MLCC_X5R", "POLYMER", "AL_ELEC"}

    mos_vds_tiers = {mos.v_ds_max_v for mos in catalog.mosfets}
    assert {30.0, 40.0, 60.0} <= mos_vds_tiers

    # Anti-fabrication invariants across every single entry
    for part in catalog.all_parts():
        if part.data_origin == "template_estimate":
            assert part.lcsc is None
            assert len(part.estimated_fields) > 0
        if part.lcsc is not None:
            assert part.data_origin in ("verified_eprj3", "verified_datasheet")
            assert part.source_note.strip() != ""
        model_field_names = set(type(part).model_fields.keys())
        for est_field in part.estimated_fields:
            assert est_field in model_field_names

    # Strict JSON serializability with allow_nan=False
    serialized = json.dumps(catalog.model_dump(mode="json"), allow_nan=False)
    assert len(json.loads(serialized)["inductors"]) == len(catalog.inductors)


def test_verified_sample_test_parts_match_eprj3_with_zero_drift():
    catalog = load_default_catalog()
    eprj3_parts = {comp.lcsc: comp for comp in read_eprj3(ROOT / "templates/sample_test")}

    # 1. Inductor C168076 (FNR6045S100MT)
    ind = catalog.get_inductor("LCSC-C168076")
    raw_ind = eprj3_parts["C168076"]
    assert ind.data_origin == "verified_eprj3"
    assert ind.lcsc == raw_ind.lcsc == "C168076"
    assert ind.footprint == raw_ind.footprint == "SMD,6x6mm"
    assert ind.manufacturer == raw_ind.attributes["Manufacturer"]
    assert ind.mpn == raw_ind.attributes["Manufacturer Part"] == "FNR6045S100MT"
    assert raw_ind.value == "10uH" and ind.inductance_h == pytest.approx(10e-6)
    assert raw_ind.attributes["Tolerance"] == "±20%" and ind.tolerance_ratio == pytest.approx(0.20)
    assert raw_ind.attributes["DC Resistance(DCR)"] == "62mΩ" and ind.dcr_ohm == pytest.approx(
        0.062
    )
    assert raw_ind.attributes["Current - Saturation(Isat)"] == "3.5A" and (
        ind.i_sat_a == pytest.approx(3.5)
    )
    assert raw_ind.attributes["Current Rating"] == "2.7A" and ind.i_rms_a == pytest.approx(2.7)
    assert ind.estimated_fields == []

    # 2. Capacitor C45783 (CL21A226MAQNNNE)
    cap = catalog.get_capacitor("LCSC-C45783")
    raw_cap = eprj3_parts["C45783"]
    assert cap.data_origin == "verified_eprj3"
    assert cap.lcsc == raw_cap.lcsc == "C45783"
    assert cap.footprint == raw_cap.footprint == "0805"
    assert cap.manufacturer == raw_cap.attributes["Manufacturer"]
    assert cap.mpn == raw_cap.attributes["Manufacturer Part"] == "CL21A226MAQNNNE"
    assert raw_cap.value == "22uF" and cap.capacitance_f == pytest.approx(22e-6)
    assert raw_cap.attributes["Tolerance"] == "±20%" and cap.tolerance_ratio == pytest.approx(0.20)
    assert raw_cap.attributes["Voltage Rating"] == "25V" and (
        cap.voltage_rated_v == pytest.approx(25.0)
    )
    assert raw_cap.attributes["Temperature Coefficient"] == "X5R" and (
        cap.dielectric_type == "MLCC_X5R"
    )
    assert {"esr_ohm", "i_rms_rated_a", "dc_bias_table"} <= set(cap.estimated_fields)

    # 3. MOSFET C700953 (AO3400A)
    mos = catalog.get_mosfet("LCSC-C700953")
    raw_mos = eprj3_parts["C700953"]
    assert mos.data_origin == "verified_eprj3"
    assert mos.lcsc == raw_mos.lcsc == "C700953"
    assert mos.footprint == raw_mos.footprint == "SOT-23"
    assert mos.manufacturer == raw_mos.attributes["Manufacturer"]
    assert mos.mpn == raw_mos.attributes["Manufacturer Part"] == "AO3400A"
    assert raw_mos.attributes["Drain to Source Voltage"] == "30V" and (
        mos.v_ds_max_v == pytest.approx(30.0)
    )
    assert raw_mos.attributes["Current - Continuous Drain(Id)"] == "5.2A" and (
        mos.i_d_cont_a == pytest.approx(5.2)
    )
    assert raw_mos.attributes["RDS(on)"] == "27mΩ@4.5V"
    assert mos.r_ds_on_ohm == pytest.approx(0.027)
    assert mos.r_ds_on_vgs_v == pytest.approx(4.5)
    assert raw_mos.attributes["Gate Charge(Qg)"] == "11.7nC@4.5V" and (
        mos.q_g_c == pytest.approx(11.7e-9)
    )
    assert raw_mos.attributes["Vgs"] == "±12V" and mos.v_gs_max_v == pytest.approx(12.0)
    assert raw_mos.attributes["Pd - Power Dissipation"] == "1W" and (
        mos.p_d_max_w == pytest.approx(1.0)
    )
    assert {"v_f_diode_v", "t_r_s", "t_f_s"} <= set(mos.estimated_fields)


def test_capacitor_dc_bias_derating_behavior():
    catalog = load_default_catalog()

    # MLCC with explicit dc_bias_table: 1.0 at 0 V, monotonically non-increasing
    mlcc = catalog.get_capacitor("CAP-MLCC-22U-25V-1210-X7R")
    c0, f0 = mlcc.effective_capacitance_f(0.0)
    assert f0 == pytest.approx(1.0)
    assert c0 == pytest.approx(mlcc.capacitance_f)

    voltages = [0.0, 2.5, 5.0, 10.0, 15.0, 20.0, 25.0, 30.0]
    factors = [mlcc.effective_capacitance_f(v)[1] for v in voltages]
    assert all(b <= a for a, b in pairwise(factors))
    assert factors[3] < 1.0  # 10 V on 25 V MLCC derates noticeably
    assert factors[-1] == pytest.approx(factors[-2])  # clamped at Vrated

    # MLCC using default dielectric fallback curve (dc_bias_table=None)
    mlcc_default = CapacitorSpec(
        part_id="TEST-MLCC-DEFAULT-CURVE",
        name="Test X7R Default Curve",
        lcsc=None,
        footprint="1206",
        data_origin="template_estimate",
        source_note="Unit test template",
        estimated_fields=["esr_ohm", "dc_bias_table"],
        capacitance_f=10e-6,
        tolerance_ratio=0.1,
        voltage_rated_v=25.0,
        esr_ohm=0.005,
        i_rms_rated_a=3.0,
        dielectric_type="MLCC_X7R",
        dc_bias_table=None,
    )
    c_half, f_half = mlcc_default.effective_capacitance_f(12.5)
    assert 0.5 < f_half < 0.9
    assert c_half == pytest.approx(10e-6 * f_half)

    # Polymer and Aluminum Electrolytic remain flat at 1.0 across DC bias
    for pid in ("CAP-POLY-100U-25V-SMD", "CAP-ALEC-220U-35V-SMD"):
        bulk = catalog.get_capacitor(pid)
        for v in (0.0, 5.0, 12.0, bulk.voltage_rated_v):
            c_eff, fac = bulk.effective_capacitance_f(v)
            assert fac == pytest.approx(1.0)
            assert c_eff == pytest.approx(bulk.capacitance_f)

    for bad_v in (-1.0, math.nan, math.inf, True):
        with pytest.raises(ValueError):
            mlcc.effective_capacitance_f(bad_v)


def test_provenance_and_schema_guardrails_reject_bad_entries():
    # 1. Fabricating LCSC code on template_estimate must fail
    with pytest.raises(ValidationError, match="lcsc=None"):
        InductorSpec(
            part_id="BAD-IND-LCSC",
            name="Bad Template With LCSC",
            lcsc="C999999",
            footprint="SMD-1040",
            data_origin="template_estimate",
            source_note="Not verified",
            estimated_fields=["dcr_ohm"],
            inductance_h=16e-6,
            tolerance_ratio=0.2,
            dcr_ohm=0.02,
            i_sat_a=6.0,
            i_rms_a=5.0,
            core_type="molded",
        )

    # 2. template_estimate with empty estimated_fields must fail
    with pytest.raises(ValidationError, match="non-empty estimated_fields"):
        InductorSpec(
            part_id="BAD-IND-EMPTY-EST",
            name="Bad Template Empty Est",
            lcsc=None,
            footprint="SMD-1040",
            data_origin="template_estimate",
            source_note="Not verified",
            estimated_fields=[],
            inductance_h=16e-6,
            tolerance_ratio=0.2,
            dcr_ohm=0.02,
            i_sat_a=6.0,
            i_rms_a=5.0,
            core_type="molded",
        )

    # 3. Typo in estimated_fields must fail
    with pytest.raises(ValidationError, match="invalid field name"):
        InductorSpec(
            part_id="BAD-IND-TYPO",
            name="Bad Estimated Field",
            lcsc=None,
            footprint="SMD-1040",
            data_origin="template_estimate",
            source_note="Not verified",
            estimated_fields=["dcr_ohms_typo"],
            inductance_h=16e-6,
            tolerance_ratio=0.2,
            dcr_ohm=0.02,
            i_sat_a=6.0,
            i_rms_a=5.0,
            core_type="molded",
        )

    # 4. Non-monotonic dc_bias_table must fail
    with pytest.raises(ValidationError, match="monotonically non-increasing"):
        CapacitorSpec(
            part_id="BAD-CAP-BIAS",
            name="Bad Non-Monotonic Curve",
            lcsc=None,
            footprint="1206",
            data_origin="template_estimate",
            source_note="Unit test",
            estimated_fields=["dc_bias_table"],
            capacitance_f=10e-6,
            tolerance_ratio=0.1,
            voltage_rated_v=25.0,
            esr_ohm=0.005,
            i_rms_rated_a=3.0,
            dielectric_type="MLCC_X7R",
            dc_bias_table=[(0.0, 1.0), (0.5, 0.7), (1.0, 0.8)],
        )

    # 5. MOSFET r_ds_on_vgs_v > v_gs_max_v must fail
    with pytest.raises(ValidationError, match="r_ds_on_vgs_v"):
        MosfetSpec(
            part_id="BAD-MOS-VGS",
            name="Bad Vgs Rating",
            lcsc=None,
            footprint="PDFN3x3",
            data_origin="template_estimate",
            source_note="Unit test",
            estimated_fields=["r_ds_on_ohm"],
            v_ds_max_v=30.0,
            i_d_cont_a=20.0,
            r_ds_on_ohm=0.01,
            r_ds_on_vgs_v=15.0,
            q_g_c=15e-9,
            v_gs_max_v=12.0,
            v_f_diode_v=0.8,
            t_r_s=10e-9,
            t_f_s=10e-9,
            p_d_max_w=2.0,
        )

    # 6. Duplicate part_id across catalog fails
    base = load_default_catalog()
    with pytest.raises(ValidationError, match="Duplicate part_id"):
        ComponentCatalog(inductors=[base.inductors[0], base.inductors[0]])


def test_external_json_catalog_override_and_standalone_load(tmp_path: Path):
    base = load_default_catalog()
    custom_payload = {
        "schema_version": "1.0",
        "inductors": [
            {
                "part_id": "IND-E24-16U-6A",
                "name": "User Verified 16uH Inductor Override",
                "manufacturer": "UserLab",
                "mpn": "UL-16U-6A",
                "lcsc": "C123456",
                "footprint": "SMD-1040,10x10mm",
                "data_origin": "verified_datasheet",
                "source_note": "Local lab datasheet PDF rev 1.2 (test fixture)",
                "estimated_fields": [],
                "inductance_h": 16e-6,
                "tolerance_ratio": 0.1,
                "dcr_ohm": 0.019,
                "i_sat_a": 8.2,
                "i_rms_a": 6.5,
                "core_type": "molded_metal_alloy",
            },
            {
                "part_id": "IND-CUSTOM-12U-7A",
                "name": "User Added 12uH Inductor",
                "manufacturer": "UserLab",
                "mpn": "UL-12U-7A",
                "lcsc": None,
                "footprint": "SMD-1040,10x10mm",
                "data_origin": "verified_datasheet",
                "source_note": "Local lab datasheet PDF rev 1.0 (test fixture)",
                "estimated_fields": [],
                "inductance_h": 12e-6,
                "tolerance_ratio": 0.15,
                "dcr_ohm": 0.017,
                "i_sat_a": 8.5,
                "i_rms_a": 7.0,
                "core_type": "molded_metal_alloy",
            },
        ],
        "capacitors": [],
        "mosfets": [],
    }
    json_path = tmp_path / "verified_override.json"
    json_path.write_text(json.dumps(custom_payload, indent=2), encoding="utf-8")

    # Merged mode: overrides IND-E24-16U-6A in place and appends IND-CUSTOM-12U-7A
    merged = load_catalog_from_json(json_path, merge_with_default=True)
    assert len(merged.inductors) == len(base.inductors) + 1
    assert len(merged.capacitors) == len(base.capacitors)
    assert len(merged.mosfets) == len(base.mosfets)

    overridden = merged.get_inductor("IND-E24-16U-6A")
    assert overridden.data_origin == "verified_datasheet"
    assert overridden.lcsc == "C123456"
    assert overridden.dcr_ohm == pytest.approx(0.019)
    assert overridden.estimated_fields == []

    added = merged.get_inductor("IND-CUSTOM-12U-7A")
    assert added.inductance_h == pytest.approx(12e-6)

    # Standalone mode: only custom parts
    standalone = load_catalog_from_json(json_path, merge_with_default=False)
    assert len(standalone.inductors) == 2
    assert len(standalone.capacitors) == 0
    assert len(standalone.mosfets) == 0

    # Cross-category part_id collision during merge raises ValueError
    collision_path = tmp_path / "collision.json"
    collision_payload = {
        "schema_version": "1.0",
        "inductors": [],
        "capacitors": [
            {
                "part_id": "LCSC-C168076",
                "name": "Wrong Category Collision",
                "lcsc": None,
                "footprint": "1206",
                "data_origin": "template_estimate",
                "source_note": "Collision test",
                "estimated_fields": ["esr_ohm"],
                "capacitance_f": 10e-6,
                "tolerance_ratio": 0.1,
                "voltage_rated_v": 25.0,
                "esr_ohm": 0.005,
                "i_rms_rated_a": 2.0,
                "dielectric_type": "MLCC_X7R",
            }
        ],
        "mosfets": [],
    }
    collision_path.write_text(json.dumps(collision_payload), encoding="utf-8")
    with pytest.raises(ValueError, match="already exists in inductors"):
        load_catalog_from_json(collision_path, merge_with_default=True)
