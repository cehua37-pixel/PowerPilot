"""Synthetic folder project plus real model-library and simulator integration."""

import json
import math
from pathlib import Path

import pytest
from test_eda_schematic_topology import SyntheticSheet

from powerpilot.analysis.attribution import analyze_ripple, analyze_switch_node, classify_conduction
from powerpilot.analysis.metrics import compute_efficiency
from powerpilot.analysis.waveform import extract_steady_window, read_raw
from powerpilot.eda import (
    build_spice_model_map,
    extract_buck_netlist,
    identify_buck_topology,
    parse_engineering_value,
    read_schematic,
    validate_eprj3_project,
)
from powerpilot.simulation import run_ltspice_checked, run_ngspice_checked


def mapping(graph, **kwargs):
    return build_spice_model_map(graph, identify_buck_topology(graph), **kwargs)


def test_real_mapping_and_refusal():
    graph = read_schematic(Path(__file__).resolve().parents[1] / "templates/sample_test")
    m = mapping(graph)
    parts = {c.designator: c for c in m.components}
    assert parts["L1"].params["DCR"].value_si == pytest.approx(0.062)
    assert parts["Q1"].params["RON"].value_si == pytest.approx(0.027)
    assert parts["Q1"].params["QG"].source == "catalog_verified"
    assert [(p.spice_port, p.net_name) for p in parts["Q1"].pin_mappings] == [
        ("d", "DRAIN"),
        ("g", "LOAD_EN"),
        ("s", "GND"),
    ]
    esr = parts["C1"].params["ESR"]
    assert esr.source == "traceable_default" and esr.value_si == 0.012
    assert any(
        n.designator == "C1" and n.attribute_name == "ESR" and n.fallback_value_si == 0.012
        for n in m.missing_attributes
    )
    strict = mapping(graph, allow_traceable_defaults=False)
    assert any(
        n.designator == "C1"
        and n.attribute_name == "ESR"
        and n.severity == "BLOCKER"
        and n.fallback_value_si is None
        for n in strict.missing_attributes
    )
    assert not m.can_simulate and not m.auto_writeback_allowed
    with pytest.raises(ValueError, match="VIN.*HS.*LS"):
        extract_buck_netlist(graph)


class BuckSheet(SyntheticSheet):
    """Add the editor's required record fields to the synthetic geometry."""

    def add(self, kind, key, /, **body):
        ticket = len(self.rows) + 1
        head = {"type": kind, "ticket": ticket}
        if kind == "DOCHEAD":
            body.update(
                client="synthetic", updateTime=1, version="1", editVersion="4.1.128", user={}
            )
        else:
            head["id"] = key
        if kind in ("PIN", "COMPONENT", "LINE", "ATTR"):
            body["yAxisDirection"] = "up"
        if kind in ("WIRE", "PIN", "ATTR"):
            body.update(locked=False, zIndex=ticket)
        if kind == "COMPONENT":
            body.update(rotation=0, isMirror=False, attrs={}, zIndex=ticket)
        if kind == "PIN":
            body.update(display=True, length=2, rotation=0, color=None, pinShape="NONE")
        if kind == "ATTR":
            body.update(x=0, y=0, rotation=0, keyVisible=False, valueVisible=False)
            body.update(
                color=None,
                fillColor=None,
                fontFamily=None,
                fontSize=None,
                underline=None,
                italic=None,
                fontWeight=None,
                align="CENTER_MIDDLE",
            )
        if kind == "LINE":
            body.update(
                strokeColor=None, strokeStyle=None, strokeWidth=None, fillColor=None, fillStyle=None
            )
        if kind == "META":
            body.update(title="Synthetic", description="", tags=[], source="")
        if self.rows:
            self.rows[-1] += "|"
        self.rows.append(json.dumps(head) + "||" + json.dumps(body))

    def symbol(self, uid, names):
        self.add("DOCHEAD", uid, uuid=uid, docType="SYMBOL")
        self.add("META", "META", docType=2)
        self.add("PART", "A", BBOX=[0, 0, 20, 10], title="")
        for i, name in enumerate(names):
            pid = f"p{i}"
            self.add("PIN", pid, partId="A", x=10 * i, y=0)
            self.attr(pid, "Pin Name", name)
            self.attr(pid, "Pin Number", str(i + 1))
            self.attr(pid, "Pin Type", "Undefined")


def synthetic_project(root):
    root.mkdir(exist_ok=True)
    s = BuckSheet()
    s.symbol("passive", ["1", "2"])
    s.symbol("mos", ["G", "D", "S"])
    s.page()
    s.add("META", "META", schematic="s", zIndex=1)
    for row, (ref, value, nets) in enumerate(
        [
            ("CIN", "47uF", ["VIN", "AGND"]),
            ("QH", "AO3400A", ["GH", "VIN", "SW"]),
            ("QL", "AO3400A", ["GL", "SW", "AGND"]),
            ("L1", "16uH", ["SW", "VOUT"]),
            ("COUT1", "47uF", ["VOUT", "AGND"]),
            ("COUT2", "47uF", ["AGND", "VOUT"]),
            ("RFB1", "90kΩ", ["VOUT", "FB"]),
            ("RFB2", "10kΩ", ["FB", "AGND"]),
            ("RCOMP", "1kΩ", ["FB", "COMP"]),
            ("CCOMP", "1nF", ["COMP", "AGND"]),
        ]
    ):
        s.add("COMPONENT", ref, x=0, y=row * 10, partId="A")
        s.attr(ref, "Designator", ref)
        s.attr(ref, "Symbol", "mos" if len(nets) == 3 else "passive")
        s.attr(ref, "Value", value)
        for i, net in enumerate(nets):
            wire = f"{ref}.{i}"
            s.wire(wire, i * 10, row * 10, i * 10 + 2, row * 10)
            s.attr(wire, "NET", net)
    for ref in ("COUT1", "COUT2"):
        s.attr(ref, "PP_ESR", "20mΩ")
        s.attr(ref, "PP_DC_BIAS_FACTOR", "0.8")
    s.attr("QH", "PP_QG", "10nC")
    s.attr("QL", "PP_TR", "5ns")
    s.attr("QH", "PP_DataOrigin", "template_estimate")
    s.attr("L1", "PP_DCR", "25mΩ")
    return s.read(root)


def test_mapping_blockers(tmp_path):
    g = synthetic_project(tmp_path)
    parts = {c.designator: c for c in g.components}
    assert parts["QL"].parasitics["PP_TR"].value_si == pytest.approx(5e-9)
    parts["COUT1"].parsed_value = parse_engineering_value("22")
    parts["QH"].pins[1].pin_name = None
    parts["L1"].parasitics["PP_DCR"] = parse_engineering_value("-1mΩ")
    m = mapping(g)
    assert not m.auto_writeback_allowed and not m.can_simulate
    assert {"COUT1", "QH", "L1"} <= {b.designator for b in m.blockers}


@pytest.mark.parametrize("runner", [run_ngspice_checked, run_ltspice_checked])
def test_extracted_buck(tmp_path, runner):
    project = tmp_path / "synthetic"
    synthetic_project(project)
    report = validate_eprj3_project(project)
    assert report.ok, report.error_count
    result = extract_buck_netlist(project)
    assert result.node_check.ok and result.model_map.can_simulate
    assert all(c.lcsc is None for c in result.model_map.components)
    bundle = result.bundle
    assert "X_COUT1 cap 0" in bundle.netlist_text and "X_COUT2 0 cap" in bundle.netlist_text
    assert bundle.netlist_text.count("Vsense_cout out cap 0") == 1
    deck = bundle.write(tmp_path / "buck.cir")
    run = runner(deck, tmp_path / "sim", expected_stop_s=bundle.expected_stop_s, timeout=90)
    assert run.ok, run
    w = extract_steady_window(read_raw(run.waveform), bundle.params_snapshot.fsw_hz)
    ripple = analyze_ripple(w)
    fb = w.mean(w.wave["v(fb)"])
    assert w.steady_converged
    assert w.vout_avg_v == pytest.approx(5, abs=0.08)
    assert fb == pytest.approx(w.vout_avg_v * 0.1, rel=0.002)
    # LTspice adds a 1 mOhm default Rser per inductor (Llead in pp_capacitor):
    # (20 + 1) mOhm // (20 + 1) mOhm = 10.5 mOhm vs 10.0 mOhm in ngspice.
    expected_esr = 0.0105 if runner is run_ltspice_checked else 0.01
    assert ripple.esr_est_ohm == pytest.approx(expected_esr, rel=0.02)
    # At 200 kHz, 0.5 nH parallel ESL partially cancels 75.2 uF reactance:
    # C_apparent = C / (1 - (2*pi*f)^2 * ESL * C) ~= 79.95 uF.
    fsw = bundle.params_snapshot.fsw_hz
    c_apparent = 75.2e-6 / (1 - (2 * math.pi * fsw) ** 2 * 0.5e-9 * 75.2e-6)
    assert ripple.c_eff_est_f == pytest.approx(c_apparent, rel=0.02)
    assert classify_conduction(w) and analyze_switch_node(w)
    assert 0 < compute_efficiency(w, bundle, 0.9).efficiency_sim < 1
