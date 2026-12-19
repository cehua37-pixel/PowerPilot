"""Real read-only fixture and synthetic record streams isolated under tmp_path."""

import json
from pathlib import Path

import pytest

from powerpilot.eda import (
    identify_buck_topology,
    parse_engineering_value,
    read_schematic,
    snapshot_project_hashes,
    verify_project_hashes,
)

PROJECT = Path(__file__).resolve().parents[1] / "templates/sample_test"


@pytest.mark.parametrize(
    "raw,value",
    [
        ("62mΩ", 0.062),
        ("1MegOhm", 1e6),
        ("10kΩ", 1e4),
        ("5ohm", 5),
        ("1pF", 1e-12),
        ("10nF", 1e-8),
        ("22uF", 22e-6),
        ("1mF", 0.001),
        ("2µH", 2e-6),
        ("2μH", 2e-6),
        ("10nH", 1e-8),
        ("3mH", 0.003),
        ("4.5V", 4.5),
        ("250mA", 0.25),
        ("500 kHz", 500000),
        ("±20%", 0.2),
    ],
)
def test_units(raw, value):
    result = parse_engineering_value(raw)
    assert result.status == "ok" and result.value_si == pytest.approx(value, abs=1e-18)


@pytest.mark.parametrize(
    "raw,status",
    [
        (None, "missing"),
        ("", "missing"),
        ("22", "unit_missing"),
        ("10", "unit_missing"),
        ("={Value}", "unparseable"),
        ("1V/2V", "ambiguous"),
        ("1e999F", "unparseable"),
    ],
)
def test_no_guessed_units(raw, status):
    result = parse_engineering_value(raw)
    assert result.status == status and result.value_si is None and result.note


def test_real_sample():
    before = snapshot_project_hashes(PROJECT)
    try:
        graph = read_schematic(PROJECT)
        assert graph == read_schematic(PROJECT / "sample_test.eprj3")
        assert len(graph.components) == 7 and len(graph.net_flags) == 5
        assert len(graph.nets) == 5 and not graph.warnings
        assert {n.net_name for n in graph.nets} == {"SW", "VOUT", "GND", "LOAD_EN", "DRAIN"}
        parts = {c.designator: c for c in graph.components}
        assert {ref: {p.pin_number: p.net_name for p in c.pins} for ref, c in parts.items()} == {
            "L1": {"1": "SW", "2": "VOUT"},
            "C1": {"1": "GND", "2": "VOUT"},
            "R1": {"1": "GND", "2": "VOUT"},
            "R2": {"1": "DRAIN", "2": "VOUT"},
            "R3": {"1": "GND", "2": "LOAD_EN"},
            "J1": {"1": "SW", "2": "GND"},
            "Q1": {"1": "LOAD_EN", "2": "GND", "3": "DRAIN"},
        }
        assert sum(len(n.pins) for n in graph.nets) == 15
        assert sum(p.connected for c in [*graph.components, *graph.net_flags] for p in c.pins) == 20
        assert {p.pin_name: p.net_name for p in parts["Q1"].pins} == {
            "G": "LOAD_EN",
            "D": "DRAIN",
            "S": "GND",
        }
        assert parts["L1"].parasitics["DCR"].value_si == pytest.approx(0.062)
        rds = parts["Q1"].parasitics["RDS(on)"]
        assert rds.test_condition == "4.5V" and rds.value_si == pytest.approx(0.027)
        assert "ESR" in parts["C1"].missing_parasitics
        assert parts["C1"].parasitics["ESR"].value_si is None
        assert parts["C1"].parasitics["Voltage"].value_si == 25
        report = identify_buck_topology(graph)
        assert not report.is_complete_sync_buck
        assert {"VIN", "high_side_switch", "low_side_switch"} <= set(report.missing_roles)
        assert report.power_inductors == ["L1"] and report.output_capacitors == ["C1"]
        assert set(report.load_elements) == {"R1", "R2", "Q1"}
        assert not report.compensation_present
    finally:
        assert verify_project_hashes(PROJECT, before)


class SyntheticSheet:
    def __init__(self):
        self.rows = []

    def add(self, kind, key, /, **body):
        self.rows.append(json.dumps({"type": kind, "id": key}) + "||" + json.dumps(body) + "|")

    def attr(self, parent, key, value):
        self.add("ATTR", f"a{len(self.rows)}", parentId=parent, key=key, value=value)

    def symbol(self, uid, names, dtype=2):
        self.add("DOCHEAD", uid, uuid=uid, docType="SYMBOL")
        self.add("META", "META", docType=dtype)
        for i, name in enumerate(names):
            pid = f"p{i}"
            self.add("PIN", pid, partId="A", x=10 * i, y=0)
            self.attr(pid, "Pin Name", name)
            self.attr(pid, "Pin Number", str(i + 1))
        self.add("PIN", "other", partId="B", x=0, y=0)

    def page(self):
        self.add("DOCHEAD", "p", uuid="p", docType="SCH_PAGE")

    def wire(self, group, x, y, u, v):
        self.add("WIRE", group)
        self.add(
            "LINE", f"seg{len(self.rows)}", lineGroup=group, startX=x, startY=y, endX=u, endY=v
        )

    def read(self, tmp_path):
        index = tmp_path / "synthetic.eprj3"
        index.write_text(
            json.dumps(
                {
                    "name": "synthetic",
                    "format": "folder",
                    "profile": {
                        "sheets": {"p": {"title": "P", "schematic_uuid": "s"}},
                        "schematics": {"s": {"name": "S"}},
                    },
                }
            ),
            encoding="utf8",
        )
        page = tmp_path / "sch/S/P.esch2"
        page.parent.mkdir(parents=True)
        page.write_text("\n".join(self.rows), encoding="utf8")
        return read_schematic(index)


def test_crossing_tee_bus_and_flags(tmp_path):
    s = SyntheticSheet()
    s.symbol("port", ["P"], 19)
    s.page()
    s.wire("h", -10, 0, 10, 0)
    s.wire("v", 0, -10, 0, 10)
    s.wire("tee", 5, 0.0005, 5, 5)
    s.add("BUS", "bus")
    s.add("LINE", "b", lineGroup="bus", startX=-10, startY=0, endX=0, endY=10)
    s.add("COMPONENT", "port", x=5, y=5, partId="A")
    s.attr("port", "Symbol", "port")
    s.attr("port", "Name", "H")
    s.add("NETLABEL", "label", x=0, y=10, name="V")
    s.add("PORT", "named", x=100, y=0, name="V")
    s.wire("remote", 100, 0, 110, 0)
    s.wire("anon", 200, 0, 210, 0)
    graph = s.read(tmp_path)
    assert {n.net_name: set(n.wire_ids) for n in graph.nets} == {
        "V": {"v", "remote"},
        "H": {"h", "tee"},
        "NET_001": {"anon"},
    }


def test_mirror_then_rotate_pin_contacts(tmp_path):
    s = SyntheticSheet()
    s.symbol("r", ["1", "2"])
    s.page()
    for ref, y in [("R1", 40), ("R2", 30)]:
        s.add("COMPONENT", ref, x=20, y=y, rotation=90, isMirror=True, partId="A")
        s.attr(ref, "Designator", ref)
        s.attr(ref, "Symbol", "r")
    s.wire("middle", 10, 40, 30, 40)
    first, second = s.read(tmp_path).components
    a, b = first.pins
    assert a.connected and (b.world_x, b.world_y) == pytest.approx((20, 30))
    assert b.net_name == second.pins[0].net_name and b.connected
    assert not second.pins[1].connected


def test_complete_buck_and_blockers(tmp_path):
    s = SyntheticSheet()
    s.symbol("passive", ["1", "2"])
    s.symbol("mos", ["G", "D", "S"])
    s.page()
    for row, (ref, value, nets) in enumerate(
        [
            ("C8", "10uF", ["VIN", "GND"]),
            ("Q8", None, ["GATE_HS", "VIN", "SW"]),
            ("Q3", None, ["GATE_LS", "SW", "GND"]),
            ("L7", "10uH", ["SW", "VOUT"]),
            ("C4", "22uF", ["VOUT", "GND"]),
            ("R9", "90kΩ", ["VOUT", "FB"]),
            ("R5", "10kΩ", ["FB", "GND"]),
            ("C6", "22pF", ["COMP", "FB"]),
            ("R7", "1kΩ", ["COMP", "FB"]),
            ("R8", "2Ω", ["VOUT", "GND"]),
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
    s.attr("C4", "PP_ESR", "10mΩ")
    graph = s.read(tmp_path)
    report = identify_buck_topology(graph)
    assert report.is_complete_sync_buck and not report.ambiguous_roles and not report.missing_roles
    assert report.input_capacitors == ["C8"] and report.output_capacitors == ["C4"]
    assert report.power_inductors == ["L7"] and report.load_elements == ["R8"]
    assert (report.high_side_switch, report.low_side_switch) == ("Q8", "Q3")
    assert (report.fb_top_resistor, report.fb_bottom_resistor) == ("R9", "R5")
    assert report.feedback_ratio == pytest.approx(0.1)
    assert report.compensation_present and set(report.compensation_elements) == {"R7", "C6"}
    assert len(report.net_roles) == 8
    for net in graph.nets:
        if net.net_name not in ("FB", "COMP"):
            net.canonical_role = None
    assert identify_buck_topology(graph).net_roles == report.net_roles
    parts = {c.designator: c for c in graph.components}
    assert parts["C4"].parasitics["PP_ESR"].value_si == pytest.approx(0.01)
    parts["C4"].parsed_value = parse_engineering_value("22")
    parts["Q8"].pins[1].pin_name = "?"
    blocked = identify_buck_topology(graph)
    assert not blocked.is_complete_sync_buck and blocked.high_side_switch is None
    assert {"C4.Value", "Q8"} <= set(blocked.ambiguous_roles)


def test_missing_units_and_conflicting_names_block_mapping(tmp_path):
    s = SyntheticSheet()
    s.symbol("cap", ["1", "2"])
    s.page()
    s.add("COMPONENT", "cap", partId="A", x=0, y=0)
    for key, value in {"Designator": "C4", "Symbol": "cap", "Value": "22", "ESR": "10"}.items():
        s.attr("cap", key, value)
    s.wire("w", 0, 0, 2, 0)
    s.attr("w", "NET", "VIN")
    s.add("LINE", "segment", lineGroup="w", startX=90, startY=0, endX=100, endY=0)
    s.add("PORT", "port", x=100, y=0, name="SW")
    graph = s.read(tmp_path)
    [part] = graph.components
    for item in (part.parsed_value, part.parasitics["ESR"]):
        assert item.status == "unit_missing" and item.value_si is None
    assert len(graph.nets) == 1 and graph.nets[0].canonical_role is None
    report = identify_buck_topology(graph)
    assert {"C4.Value", "C4.ESR", "nets"} <= set(report.ambiguous_roles)


def test_pages_only_share_explicit_names(tmp_path):
    s = SyntheticSheet()
    s.page()
    s.wire("local", 0, 0, 10, 0)
    s.wire("global", 0, 5, 10, 5)
    s.attr("global", "NET", "VOUT")
    s.read(tmp_path)
    index = tmp_path / "synthetic.eprj3"
    manifest = json.loads(index.read_text(encoding="utf8"))
    manifest["profile"]["sheets"]["second"] = {"title": "P2", "schematic_uuid": "s"}
    index.write_text(json.dumps(manifest), encoding="utf8")
    s2 = SyntheticSheet()
    s2.add("DOCHEAD", "second", uuid="second", docType="SCH_PAGE")
    s2.wire("local", 0, 0, 10, 0)
    s2.wire("second_wire", 0, 50, 10, 50)
    s2.attr("second_wire", "NET", "VOUT")
    (tmp_path / "sch/S/P2.esch2").write_text("\n".join(s2.rows), encoding="utf8")
    graph = read_schematic(index)
    assert graph.sheets == ["P", "P2"]
    assert {n.net_name: n.wire_ids for n in graph.nets} == {
        "NET_001": ["local"],
        "NET_002": ["local"],
        "VOUT": ["global", "second_wire"],
    }
