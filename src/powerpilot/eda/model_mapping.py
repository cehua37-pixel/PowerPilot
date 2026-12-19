"""Resolve schematic parameters with field-level provenance and explicit omissions."""

import json
import math
import re
from collections import Counter
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from powerpilot.design.catalog import ComponentCatalog, load_default_catalog

from .schematic import SchematicGraph
from .topology import BuckTopologyReport


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class ResolvedParam(_Model):
    name: str
    value_si: float | None
    source: Literal[
        "schematic_attr",
        "catalog_verified",
        "catalog_template_estimate",
        "traceable_default",
        "missing",
    ]
    source_detail: str
    raw_text: str | None = None


class PinMapping(_Model):
    spice_port: str
    schematic_pin_number: str | None
    schematic_pin_name: str | None
    net_name: str


class MissingAttributeNotice(_Model):
    designator: str
    attribute_name: str
    fallback_value_si: float | None
    fallback_source: str
    severity: Literal["WARN", "BLOCKER"]
    reason: str


class MappingBlocker(_Model):
    designator: str
    code: str
    message: str
    action_required: str


class MappedComponent(_Model):
    designator: str
    role: str
    spice_kind: Literal["X", "R", "L", "C"]
    subckt_name: str | None
    pin_mappings: list[PinMapping]
    params: dict[str, ResolvedParam]
    lcsc: str | None
    data_origin: str
    missing_attributes: list[MissingAttributeNotice]


class SchematicModelMap(_Model):
    model_library: str
    model_version: str
    components: list[MappedComponent]
    missing_attributes: list[MissingAttributeNotice]
    blockers: list[MappingBlocker]
    auto_writeback_allowed: bool
    can_simulate: bool


class NodeVerificationReport(_Model):
    ok: bool
    nodes: dict[str, str]
    errors: list[str]


def verify_key_nodes(topology: BuckTopologyReport) -> NodeVerificationReport:
    nodes = topology.net_roles
    errors = []
    seen = {}
    for key in ("VIN", "GND", "SW", "VOUT", "FB", "COMP", "GATE_HS", "GATE_LS"):
        name = nodes.get(key)
        if not name:
            if key in ("VIN", "GND", "SW", "VOUT") or (
                key == "FB" and (topology.fb_top_resistor or topology.fb_bottom_resistor)
            ):
                errors.append(f"Missing node {key}")
        elif name.casefold() in seen:
            errors.append(f"Short: {key} and {seen[name.casefold()]}")
        else:
            seen[name.casefold()] = key
    for key in (
        "input_capacitors",
        "high_side_switch",
        "low_side_switch",
        "power_inductors",
        "output_capacitors",
    ):
        if not getattr(topology, key):
            errors.append(
                f"Missing {key}"
                + {"high_side_switch": " (HS)", "low_side_switch": " (LS)"}.get(key, "")
            )
    errors.extend(f"Ambiguous {r}" for r in topology.ambiguous_roles)
    return NodeVerificationReport(ok=not errors, nodes=nodes, errors=errors)


_FIELDS = {
    "DCR": "dcr_ohm",
    "ESR": "esr_ohm",
    "RON": "r_ds_on_ohm",
    "QG": "q_g_c",
    "VF": "v_f_diode_v",
}
_MACROS = {"L": "pp_inductor", "C": "pp_capacitor", "Q": "pp_mosfet_sw", "M": "pp_mosfet_sw"}


def _roles(t):
    result = {}
    for key in (
        "input_capacitors",
        "output_capacitors",
        "power_inductors",
        "load_elements",
        "compensation_elements",
    ):
        result.update(dict.fromkeys(getattr(t, key), key))
    for key in ("high_side_switch", "low_side_switch", "fb_top_resistor", "fb_bottom_resistor"):
        if ref := getattr(t, key):
            result[ref] = key
    return result


def _pins(c, ports):
    pins = c.pins
    if ports == ["d", "g", "s"]:
        aliases = {"drain": "d", "gate": "g", "source": "s"}
        names = [(p.pin_name or "").strip().lower() for p in pins]
        by_name = {aliases.get(k, k): p for k, p in zip(names, pins, strict=True)}
        if len(pins) != 3 or set(by_name) != set(ports):
            return []
        pins = [by_name[k] for k in ports]
    if (
        len(pins) != len(ports)
        or len({p.net_name for p in pins}) != len(ports)
        or any(not p.connected or not p.net_name for p in pins)
    ):
        return []
    return [
        PinMapping(
            spice_port=port,
            schematic_pin_number=p.pin_number,
            schematic_pin_name=p.pin_name,
            net_name=p.net_name,
        )
        for port, p in zip(ports, pins, strict=True)
    ]


def _resolve(c, key, definition, part, defaults):
    ref = c.designator
    if key in ("L", "C", "R"):
        v = c.parsed_value
        if v.status != "ok":
            return ResolvedParam(
                name=key,
                value_si=None,
                source="missing",
                raw_text=v.raw,
                source_detail=f"{ref}.Value: {v.status}",
            )
        value = v.value_si
        detail = f"{ref}.Value"
        if key == "C" and value > 0:
            effective = c.parasitics.get("PP_C_EFF")
            bias = c.parasitics.get("PP_DC_BIAS_FACTOR")
            if effective and effective.status != "missing":
                value = effective.value_si
                detail = f"{ref}.PP_C_EFF"
                v = effective
            elif bias and bias.status != "missing":
                value = value * bias.value_si if bias.value_si else None
                detail += f" * PP_DC_BIAS_FACTOR={bias.raw}"
        return ResolvedParam(
            name=key, value_si=value, source="schematic_attr", source_detail=detail, raw_text=v.raw
        )
    for attr in (f"PP_{key}", "RDS(on)" if key == "RON" else key):
        item = c.parasitics.get(attr)
        if item and item.status != "missing":
            if attr == "DCR" and not c.attributes.get("DCR"):
                attr = "DC Resistance(DCR)"
            return ResolvedParam(
                name=key,
                value_si=item.value_si,
                source="schematic_attr",
                source_detail=f"{ref}.{attr}: {item.status}",
                raw_text=item.raw,
            )
    field = _FIELDS.get(key)
    if part and field and hasattr(part, field) and field not in part.estimated_fields:
        return ResolvedParam(
            name=key,
            value_si=getattr(part, field),
            source="catalog_verified",
            source_detail=f"{part.part_id}.{field} ({part.data_origin})",
        )
    return ResolvedParam(
        name=key,
        value_si=definition["default"] if defaults else None,
        source="traceable_default" if defaults else "missing",
        source_detail=f"models/manifest.json: {_MACROS[ref[0].upper()]}.{key}"
        if defaults
        else f"{ref}.{key} missing, defaults disabled",
    )


def build_spice_model_map(
    graph: SchematicGraph,
    topology: BuckTopologyReport,
    *,
    catalog: ComponentCatalog | None = None,
    allow_traceable_defaults: bool = True,
) -> SchematicModelMap:
    manifest = json.loads(
        (Path(__file__).resolve().parents[3] / "models/manifest.json").read_text(encoding="utf8")
    )
    parts = {
        p.lcsc: p
        for p in (catalog or load_default_catalog()).all_parts()
        if p.lcsc and p.data_origin in ("verified_eprj3", "verified_datasheet")
    }
    roles = _roles(topology)
    counts = Counter(c.designator.casefold() for c in graph.components)
    components = []
    blockers = []

    def block(ref, code, message, action="Check schematic attributes and connectivity"):
        blockers.append(
            MappingBlocker(designator=ref, code=code, message=message, action_required=action)
        )

    for error in verify_key_nodes(topology).errors:
        block("project", "topology", error)
    for c in graph.components:
        ref = c.designator
        kind = ref[0].upper()
        role = roles.get(ref, "auxiliary")
        if counts[ref.casefold()] > 1 or not re.fullmatch("[A-Za-z][A-Za-z0-9_]*", ref):
            block(ref, "designator", "Duplicate or invalid SPICE designator")
        if kind == "J":
            continue
        if kind not in ("R", "C", "L", "Q", "M"):
            block(ref, "unsupported", f"No explicit model for {ref}")
            continue
        macro = _MACROS.get(kind)
        if (
            kind in ("C", "L")
            and role in ("auxiliary", "compensation_elements")
            and not any(
                k in c.attributes
                for k in (
                    "DCR",
                    "DC Resistance(DCR)",
                    "ESR",
                    "ESL",
                    "PP_ESR",
                    "PP_ESL",
                    "PP_DCR",
                    "PP_C_EFF",
                    "PP_DC_BIAS_FACTOR",
                )
            )
        ):
            macro = None
        model = (
            manifest["subcircuits"][macro]
            if macro
            else {"ports": ["p", "n"], "parameters": {kind: {}}}
        )
        pins = _pins(c, model["ports"])
        if not pins:
            block(
                ref,
                "pin_mapping",
                "Ambiguous, floating or shorted pins",
                "Confirm D/G/S or both passive terminals",
            )
        part = parts.get(c.lcsc)
        if part:
            nominal = getattr(part, {"L": "inductance_h", "C": "capacitance_f"}.get(kind, ""), None)
            if (
                nominal
                and c.parsed_value.value_si
                and not math.isclose(nominal, c.parsed_value.value_si)
            ) or (c.manufacturer_part and c.manufacturer_part != part.mpn):
                part = None
        params = {}
        notices = []
        for key, definition in model["parameters"].items():
            param = _resolve(c, key, definition, part, allow_traceable_defaults)
            params[key] = param
            value = param.value_si
            if param.source in ("missing", "traceable_default", "catalog_verified"):
                notices.append(
                    MissingAttributeNotice(
                        designator=ref,
                        attribute_name=key,
                        fallback_value_si=value,
                        fallback_source=param.source_detail,
                        severity="BLOCKER" if value is None else "WARN",
                        reason=f"{ref}: no usable schematic {key}",
                    )
                )
            if value is None:
                block(ref, "missing_parameter", param.source_detail)
            elif value < 0 or (value == 0 and key not in ("ESR", "DCR", "ESL")):
                block(ref, "nonphysical", f"{ref}.{key} invalid: {value}")
        for key, item in c.parasitics.items():
            if (
                key.startswith("PP_")
                and item.status != "missing"
                and (item.value_si is None or item.value_si < 0)
            ):
                block(ref, "invalid_attribute", f"{ref}.{key}: {item.raw}")
        origin = c.attributes.get("PP_DataOrigin") or (part.data_origin if part else "schematic")
        components.append(
            MappedComponent(
                designator=ref,
                role=role,
                spice_kind="X" if macro else kind,
                subckt_name=macro,
                pin_mappings=pins,
                params=params,
                lcsc=None if origin == "template_estimate" else c.lcsc,
                data_origin=origin,
                missing_attributes=notices,
            )
        )
    return SchematicModelMap(
        model_library="models/" + manifest["file"],
        model_version=manifest["version"],
        components=components,
        missing_attributes=[n for c in components for n in c.missing_attributes],
        blockers=blockers,
        auto_writeback_allowed=not blockers,
        can_simulate=not blockers,
    )
