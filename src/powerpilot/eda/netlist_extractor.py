"""Build a steady open-loop testbench around the mapped schematic devices."""

from pathlib import Path

from pydantic import BaseModel, ConfigDict

from powerpilot.design.operating_point import ParasiticDrops, _compute_lossy_duty
from powerpilot.simulation.netlist_builder import (
    BuckSimParams,
    SimNetlistBundle,
    _drive,
    _load,
    estimate_settling_time_s,
)

from .model_mapping import (
    NodeVerificationReport,
    SchematicModelMap,
    build_spice_model_map,
    verify_key_nodes,
)
from .schematic import SchematicGraph, read_schematic
from .topology import BuckTopologyReport, identify_buck_topology


class ExtractedNetlistResult(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    bundle: SimNetlistBundle
    model_map: SchematicModelMap
    topology: BuckTopologyReport
    node_check: NodeVerificationReport
    designator_to_spice_instance: dict[str, str]


def _parallel(values):
    return 1 / sum(1 / max(v, 1e-15) for v in values)


def _render(mapping, t, p, *, include_sw_snubber: bool = True):
    roles = {
        "VIN": "vin_bus",
        "GND": "0",
        "SW": "sw",
        "VOUT": "out",
        "FB": "fb",
        "COMP": "comp",
        "GATE_HS": "gh",
        "GATE_LS": "gate_ls",
    }
    nodes = {name: roles[k] for k, name in t.net_roles.items()}
    lines = [
        "* PowerPilot extracted Buck - steady open loop",
        f'.include "{Path(mapping.model_library).name}"',
        f"Vinput source 0 {p.vin_v}",
        "Vsense_in source vin 0",
        f"Rfeed vin vin_bus {p.r_feed_ohm}",
        _drive(p),
        "Elevel gh sw gate_hs 0 1",
        "Vsense_hs vin_bus hs_d 0",
        "Vsense_ls sw ls_d 0",
        "Vsense_l sw winding 0",
        "Vsense_cout out cap 0",
        "Vsense_load out load 0",
    ]
    instances = {}
    taps = {
        "high_side_switch": ("vin_bus", "hs_d"),
        "low_side_switch": ("sw", "ls_d"),
        "power_inductors": ("sw", "winding"),
        "output_capacitors": ("out", "cap"),
        "load_elements": ("out", "load"),
    }
    for c in mapping.components:
        ref = c.designator
        name = f"{c.spice_kind}_{ref}"
        instances[ref] = name
        ports = [nodes.setdefault(pin.net_name, f"n_{len(nodes)}") for pin in c.pin_mappings]
        if c.role in taps:
            original, tap = taps[c.role]
            ports = [tap if n == original else n for n in ports]
        if c.subckt_name:
            values = " ".join(f"{k}={v.value_si}" for k, v in c.params.items())
            tail = f"{c.subckt_name} {values}"
        else:
            tail = str(c.params[c.spice_kind].value_si)
        lines.append(f"{name} {' '.join(ports)} {tail}")
    if not t.load_elements:
        lines.append(_load(p))
    if include_sw_snubber:
        lines.extend([f"Rsnub sw snub {p.r_snub_ohm}", f"Csnub snub 0 {p.c_snub_f}"])
    saves = "".join(f" V({node})" for node in ("fb", "comp") if node in nodes.values())
    lines.extend(
        [
            f".save V(vin) V(vin_bus) V(sw) V(out) V(gate_hs) V(gate_ls){saves}",
            "+ I(Vsense_in) I(Vsense_l) I(Vsense_hs) I(Vsense_ls) I(Vsense_cout) I(Vsense_load)",
            f".tran {p.max_step_s} {p.expected_stop_s} {p.save_start_s} {p.max_step_s}",
            ".end",
            "",
        ]
    )
    losses = [
        "feed resistance",
        "channel conduction",
        "winding DCR",
        "capacitor ESR",
        "body diode conduction",
        "CDS commutation",
    ]
    if include_sw_snubber:
        losses.append("RC snubber")
    return SimNetlistBundle(
        netlist_text="\n".join(lines),
        params_snapshot=p,
        included_losses=losses,
        excluded_losses=[
            "external gate drive power",
            "controller power",
            "reverse recovery",
            "thermal effects",
        ],
        current_directions={
            "in": "source -> vin",
            "hs": "vin_bus -> sw",
            "ls": "sw -> ground",
            "l": "sw -> out",
            "cout": "out -> Cout",
            "load": "out -> load",
        },
    ), instances


def extract_buck_netlist(
    project_or_graph: str | Path | SchematicGraph,
    *,
    vin_v: float = 12.0,
    vout_target_v: float = 5.0,
    iout_a: float = 3.0,
    fsw_hz: float = 200e3,
    duty: float | None = None,
    dead_time_hl_s: float = 50e-9,
    dead_time_lh_s: float = 50e-9,
    vdrive_v: float = 5.0,
    synchronous_forced_pwm: bool = True,
    allow_traceable_defaults: bool = True,
    include_sw_snubber: bool = True,
) -> ExtractedNetlistResult:
    graph = (
        project_or_graph
        if isinstance(project_or_graph, SchematicGraph)
        else read_schematic(project_or_graph)
    )
    t = identify_buck_topology(graph)
    check = verify_key_nodes(t)
    mapping = build_spice_model_map(graph, t, allow_traceable_defaults=allow_traceable_defaults)
    if not check.ok or not mapping.can_simulate:
        raise ValueError(
            "Cannot extract Buck: "
            + "; ".join(f"{b.designator}: {b.message}" for b in mapping.blockers)
        )
    if not 0 < vout_target_v < vin_v or fsw_hz <= 0 or iout_a < 0:
        raise ValueError("Invalid Buck operating point")
    parts = {c.designator: c for c in mapping.components}

    def value(ref, key):
        return parts[ref].params[key].value_si

    def bank(refs, key):
        values = [value(ref, key) for ref in refs]
        if key in ("C", "CPAR"):
            return sum(values)
        floor = 1e-9 if key in ("ESR", "DCR") else 1e-15
        return _parallel(max(floor, v) for v in values)

    hs, ls = t.high_side_switch, t.low_side_switch
    for ref in (hs, ls):
        drive = parts[ref].params["VDRIVE"]
        if drive.source == "traceable_default" and drive.value_si != vdrive_v:
            drive.value_si = vdrive_v
            drive.source_detail = "extract_buck_netlist.vdrive_v"
            for n in parts[ref].missing_attributes:
                if n.attribute_name == "VDRIVE":
                    n.fallback_value_si = vdrive_v
                    n.fallback_source = drive.source_detail
    rh, rl = value(hs, "RON"), value(ls, "RON")
    cin, cout, ind = t.input_capacitors, t.output_capacitors, t.power_inductors
    l, dcr, c = bank(ind, "L"), bank(ind, "DCR"), bank(cout, "C")
    if duty is None:
        # In positive-current CCM the LS diode replaces the LS channel during blanking.
        blank = (dead_time_hl_s + dead_time_lh_s) * fsw_hz
        correction = blank * (value(ls, "VF") - iout_a * rl)
        drops = ParasiticDrops(r_dcr_ohm=dcr, r_ds_on_hs_ohm=rh, r_ds_on_ls_ohm=rl)
        duty, _ = _compute_lossy_duty(vin_v, vout_target_v + correction, iout_a, drops)
    settle = estimate_settling_time_s(
        l, c, dcr + min(rh, rl), fsw_hz, vout_target_v / iout_a if iout_a else None
    )
    p = BuckSimParams(
        model_fidelity="parasitic",
        mode="steady",
        vin_v=vin_v,
        vout_v=vout_target_v,
        iout_a=iout_a,
        fsw_hz=fsw_hz,
        duty=duty,
        synchronous_forced_pwm=synchronous_forced_pwm,
        vdrive_v=vdrive_v,
        dead_time_hl_s=dead_time_hl_s,
        dead_time_lh_s=dead_time_lh_s,
        inductance_h=l,
        dcr_ohm=dcr,
        cpar_f=bank(ind, "CPAR"),
        cin_f=bank(cin, "C"),
        cout_f=c,
        esr_in_ohm=bank(cin, "ESR"),
        esr_out_ohm=bank(cout, "ESR"),
        esl_in_h=bank(cin, "ESL"),
        esl_out_h=bank(cout, "ESL"),
        ron_hs_ohm=rh,
        ron_ls_ohm=rl,
        qg_hs_c=value(hs, "QG"),
        qg_ls_c=value(ls, "QG"),
        vf_hs_v=value(hs, "VF"),
        vf_ls_v=value(ls, "VF"),
        l_sw_par_h=value(hs, "LPKG") + value(ls, "LPKG"),
        cds_f=value(hs, "CDS"),
        rg_ohm=value(hs, "RG"),
        expected_stop_s=settle + 30 / fsw_hz,
        save_start_s=settle,
        max_step_s=1 / (200 * fsw_hz),
        soft_start_s=1e-4,
        step_start_s=settle,
        step_interval_s=60 / fsw_hz,
        step_low_a=0,
        step_high_a=max(1, iout_a),
        step_edge_s=1e-6,
        step_direction="up",
    )
    bundle, instances = _render(mapping, t, p, include_sw_snubber=include_sw_snubber)
    return ExtractedNetlistResult(
        bundle=bundle,
        model_map=mapping,
        topology=t,
        node_check=check,
        designator_to_spice_instance=instances,
    )
