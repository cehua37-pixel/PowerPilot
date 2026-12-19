"""Recognize synchronous Buck stages using terminal connectivity."""

from collections import Counter, defaultdict
from itertools import permutations

from pydantic import BaseModel, ConfigDict, Field

from .schematic import _ROLES, SchematicGraph


class BuckTopologyReport(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    net_roles: dict[str, str] = Field(default_factory=dict)
    input_capacitors: list[str] = Field(default_factory=list)
    high_side_switch: str | None = None
    low_side_switch: str | None = None
    power_inductors: list[str] = Field(default_factory=list)
    output_capacitors: list[str] = Field(default_factory=list)
    load_elements: list[str] = Field(default_factory=list)
    fb_top_resistor: str | None = None
    fb_bottom_resistor: str | None = None
    feedback_ratio: float | None = None
    compensation_elements: list[str] = Field(default_factory=list)
    compensation_present: bool = False
    is_complete_sync_buck: bool = False
    missing_roles: list[str] = Field(default_factory=list)
    ambiguous_roles: list[str] = Field(default_factory=list)
    diagnostics: list[str] = Field(default_factory=list)


def _terminals(component):
    aliases = {"DRAIN": "D", "GATE": "G", "SOURCE": "S"}
    terminals = {}
    for pin in component.pins:
        name = (pin.pin_name or "").strip().upper()
        key = aliases.get(name, name)
        if key in terminals or not pin.connected:
            return None
        terminals[key] = pin.net_name
    if set(terminals) == {"D", "G", "S"} and len(set(terminals.values())) == 3:
        return terminals
    return None


def identify_buck_topology(graph: SchematicGraph) -> BuckTopologyReport:
    report = BuckTopologyReport(diagnostics=list(graph.warnings))
    roles = report.net_roles

    def ambiguous(key, reason):
        if key not in report.ambiguous_roles:
            report.ambiguous_roles.append(key)
        report.diagnostics.append(f"{key}: {reason}")

    def assign(role, net):
        if role in report.ambiguous_roles:
            return
        if role in roles and roles[role] != net:
            ambiguous(role, f"conflicting nets {roles.pop(role)} and {net}")
        elif net in roles.values() and role not in roles:
            ambiguous(role, f"{net} already has another role")
        else:
            roles[role] = net

    for net in graph.nets:
        if net.canonical_role:
            assign(net.canonical_role, net.net_name)
    if any(w.startswith("Conflicting net names") for w in graph.warnings):
        ambiguous("nets", "inconsistent explicit names")
    counts = Counter(c.designator for c in graph.components)
    passive = defaultdict(dict)
    switches = {}
    for c in graph.components:
        ref = c.designator
        if counts[ref] > 1:
            ambiguous(ref, "duplicate designator")
            continue
        if not c.pins:
            ambiguous(ref, "no matched symbol pins")
        for pin in c.pins:
            role = _ROLES.get((pin.pin_name or "").strip().upper())
            if role and pin.connected and pin.net_name:
                assign(role, pin.net_name)
        nets = {p.net_name for p in c.pins if p.connected}
        kind = {"capacitance": "C", "resistance": "R", "inductance": "L"}.get(
            c.parsed_value.quantity, ref[0].upper()
        )
        if len(c.pins) == 2 and len(nets) == 2 and kind in ("R", "L", "C"):
            passive[kind][ref] = nets
        terminals = _terminals(c)
        if terminals:
            switches[ref] = terminals
        elif ref.upper().startswith(("Q", "M")) or "RDS(on)" in c.attributes:
            ambiguous(ref, "cannot uniquely resolve connected MOSFET D/G/S pins")
        for key, item in {"Value": c.parsed_value, **c.parasitics}.items():
            if key == "Value" and ref[0].upper() not in ("R", "L", "C"):
                continue
            if item.status in ("unit_missing", "ambiguous", "unparseable"):
                ambiguous(f"{ref}.{key}", item.status)

    # Infer unnamed rails only from a consistent half bridge plus LC output path.
    candidates = []
    for hi, lo in permutations(switches.values(), 2):
        sw = hi["S"]
        if sw != lo["D"]:
            continue
        for pair in passive["L"].values():
            if sw not in pair:
                continue
            out = next(iter(pair - {sw}))
            mapping = {
                "SW": sw,
                "VIN": hi["D"],
                "GND": lo["S"],
                "VOUT": out,
                "GATE_HS": hi["G"],
                "GATE_LS": lo["G"],
            }
            if len(set(mapping.values())) != 6 or {out, lo["S"]} not in passive["C"].values():
                continue
            if all(roles.get(k, v) == v for k, v in mapping.items()) and mapping not in candidates:
                candidates.append(mapping)
    if len(candidates) == 1:
        for key, value in candidates[0].items():
            assign(key, value)
    elif candidates:
        ambiguous("power_stage", "multiple half bridge paths")

    def across(kind, a, b):
        if a not in roles or b not in roles:
            return []
        return [ref for ref, pair in passive[kind].items() if pair == {roles[a], roles[b]}]

    def unique(key, refs):
        if len(refs) > 1:
            ambiguous(key, str(refs))
        elif refs:
            return refs[0]
        return None

    for key, d, s, gate in (
        ("high_side_switch", "VIN", "SW", "GATE_HS"),
        ("low_side_switch", "SW", "GND", "GATE_LS"),
    ):
        matches = [
            ref for ref, t in switches.items() if t["D"] == roles.get(d) and t["S"] == roles.get(s)
        ]
        selected = unique(key, matches)
        if selected:
            setattr(report, key, selected)
            assign(gate, switches[selected]["G"])
    report.input_capacitors = across("C", "VIN", "GND")
    report.output_capacitors = across("C", "VOUT", "GND")
    report.power_inductors = across("L", "SW", "VOUT")
    report.load_elements = across("R", "VOUT", "GND")
    for ref, t in switches.items():
        if t["S"] == roles.get("GND") and ref != report.low_side_switch:
            for resistor, pair in passive["R"].items():
                if pair == {roles.get("VOUT"), t["D"]}:
                    report.load_elements.append(resistor)
                    if ref not in report.load_elements:
                        report.load_elements.append(ref)

    top = report.fb_top_resistor = unique("fb_top_resistor", across("R", "VOUT", "FB"))
    bottom = report.fb_bottom_resistor = unique("fb_bottom_resistor", across("R", "FB", "GND"))
    if top and bottom:
        values = {c.designator: c.parsed_value.value_si for c in graph.components}
        a, b = values[top], values[bottom]
        if a and b and a > 0 and b > 0:
            report.feedback_ratio = b / (a + b)
        else:
            ambiguous("feedback_ratio", f"check values of {top} and {bottom}")
    control = {roles[k] for k in ("FB", "COMP") if k in roles}
    divider = set(across("R", "VOUT", "FB") + across("R", "FB", "GND"))
    report.compensation_elements = [
        ref
        for kind in ("R", "C")
        for ref, pair in passive[kind].items()
        if ref not in divider and pair & control
    ]
    report.compensation_present = bool(report.compensation_elements)
    for key in ("VIN", "GND", "SW", "VOUT", "GATE_HS", "GATE_LS", "FB"):
        if key not in roles:
            report.missing_roles.append(key)
    for key in (
        "input_capacitors",
        "high_side_switch",
        "low_side_switch",
        "power_inductors",
        "output_capacitors",
        "fb_top_resistor",
        "fb_bottom_resistor",
    ):
        if not getattr(report, key):
            report.missing_roles.append(key)
    report.is_complete_sync_buck = not report.missing_roles and not report.ambiguous_roles
    if report.missing_roles:
        report.diagnostics.append("Missing: " + ", ".join(report.missing_roles))
    if not report.compensation_present:
        report.diagnostics.append("No external compensation identified")
    return report
