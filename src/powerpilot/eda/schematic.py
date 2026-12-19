"""Electrical connectivity of indexed JLCEDA folder schematics."""

import math
from collections import defaultdict
from itertools import combinations, count
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from .eprj3_reader import Component, _project_index, _read_manifest, iter_records
from .units import ParsedEngineeringValue, parse_engineering_value


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class PinConnection(_Model):
    pin_number: str | None
    pin_name: str | None
    pin_type: str | None
    world_x: float
    world_y: float
    net_name: str | None = None
    connected: bool = False


class SchematicComponent(Component):
    symbol_uuid: str | None
    manufacturer_part: str | None
    parsed_value: ParsedEngineeringValue
    parasitics: dict[str, ParsedEngineeringValue]
    missing_parasitics: list[str]
    pins: list[PinConnection]


class NetFlagInfo(_Model):
    component_id: str
    symbol_uuid: str | None
    sheet: str
    name: str | None
    doc_type: int | str
    pins: list[PinConnection]


class SchematicNet(_Model):
    net_name: str
    canonical_role: str | None
    pins: list[tuple[str, str | None]]
    wire_ids: list[str]
    flag_names: list[str]


class SchematicGraph(_Model):
    project_name: str
    sheets: list[str]
    components: list[SchematicComponent]
    net_flags: list[NetFlagInfo]
    nets: list[SchematicNet]
    warnings: list[str] = Field(default_factory=list)


_ROLES = {
    name: role
    for role, names in {
        "VIN": ["VIN", "V_IN", "VINPUT"],
        "GND": ["GND", "PGND", "AGND", "0"],
        "SW": ["SW", "PHASE", "LX"],
        "VOUT": ["VOUT", "V_OUT"],
        "FB": ["FB", "VFB"],
        "COMP": ["COMP"],
        "GATE_HS": ["GATE_HS", "GH", "HG", "HO", "HDRV", "HGATE"],
        "GATE_LS": ["GATE_LS", "GL", "LG", "LO", "LDRV", "LGATE"],
    }.items()
    for name in names
}

_PARASITICS = {
    "ESR": "resistance",
    "DCR": "resistance",
    "ESL": "inductance",
    "RDS(on)": "resistance",
    "Tolerance": "tolerance",
    "Voltage": "voltage",
}
_ALIASES = {
    "DCR": ["DC Resistance(DCR)"],
    "Voltage": ["Voltage Rating", "Voltage Rating (Max)", "Drain to Source Voltage"],
}
_EXPECTED = {
    "C": ["ESR", "ESL", "Voltage", "Tolerance"],
    "L": ["DCR", "Tolerance"],
    "Q": ["RDS(on)", "Voltage"],
    "R": ["Tolerance"],
}
_PASSIVES = {"C": "capacitance", "L": "inductance", "R": "resistance"}
_CUSTOM = {
    **_PARASITICS,
    "RON": "resistance",
    "QG": "charge",
    "VF": "voltage",
    "C_EFF": "capacitance",
    "TR": "time",
    "TF": "time",
    "RCORE": "resistance",
    "CPAR": "capacitance",
    "RLEAK": "resistance",
    "ROFF": "resistance",
    "VTH": "voltage",
    "VDRIVE": "voltage",
    "RG": "resistance",
    "RDS_BODY": "resistance",
    "CDS": "capacitance",
    "LPKG": "inductance",
}


def _component(graph, sheet, schematic, cid, attrs, pins):
    ref = attrs["Designator"]
    kind = ref[0].upper()
    parsed = parse_engineering_value(attrs.get("Value"), _PASSIVES.get(kind))
    parasitics = {}
    for key, quantity in _PARASITICS.items():
        sources = [a for a in [key, *_ALIASES.get(key, [])] if attrs.get(a)]
        if sources or key in _EXPECTED.get(kind, []) or key in attrs:
            if len({attrs[a] for a in sources}) > 1:
                parasitics[key] = ParsedEngineeringValue(
                    raw=None, status="ambiguous", note=f"Conflicting attributes: {sources}"
                )
            else:
                parasitics[key] = parse_engineering_value(
                    attrs.get(sources[0] if sources else key), quantity
                )
    for key, raw in attrs.items():
        if key == "PP_DC_BIAS_FACTOR":
            try:
                factor = float(raw or "")
            except ValueError:
                factor = None
            valid = factor is not None and 0 < factor <= 1
            parasitics[key] = ParsedEngineeringValue(
                raw=raw,
                quantity="dimensionless",
                value_si=factor if valid else None,
                status="ok" if valid else "unparseable",
                note=None if valid else "Expected a DC bias factor in (0, 1]",
            )
        elif key.startswith("PP_") and key[3:] in _CUSTOM:
            parasitics[key] = parse_engineering_value(raw, _CUSTOM[key[3:]])
    for key, item in {"Value": parsed, **parasitics}.items():
        if key == "Value" and kind not in _PASSIVES:
            continue
        if item.status not in ("missing", "ok"):
            graph.warnings.append(f"{ref}.{key}: {item.status}")
    graph.components.append(
        SchematicComponent(
            sheet=sheet,
            schematic=schematic,
            component_id=cid,
            symbol_uuid=attrs.get("Symbol"),
            designator=ref,
            value=attrs.get("Value"),
            parsed_value=parsed,
            attributes=attrs,
            lcsc=attrs.get("Supplier Part") if attrs.get("Supplier") == "LCSC" else None,
            footprint=attrs.get("Supplier Footprint"),
            manufacturer_part=attrs.get("Manufacturer Part"),
            pins=pins,
            parasitics=parasitics,
            missing_parasitics=[k for k, v in parasitics.items() if v.status == "missing"],
        )
    )


def _documents(path):
    docs = {}
    current = None
    for line, head, data in iter_records(path):
        kind = head["type"]
        if kind == "DOCHEAD":
            current = None
            if data and data["docType"] in ("SYMBOL", "SCH_PAGE"):
                current = docs.setdefault((data["docType"], data["uuid"]), defaultdict(dict))
        elif current is not None and kind in {
            "META",
            "PIN",
            "COMPONENT",
            "ATTR",
            "WIRE",
            "LINE",
            "NETLABEL",
            "PORT",
        }:
            key = head.get("id", "META" if kind == "META" else None)
            if key is None:
                raise ValueError(f"{path}:{line}: missing {kind} id")
            if data is None:
                current[kind].pop(key, None)
            else:
                current[kind][key] = data
    for doc in docs.values():
        attrs = defaultdict(dict)
        for a in doc["ATTR"].values():
            attrs[a["parentId"]][a["key"]] = a["value"]
        doc["attributes"] = attrs
    return docs


def _pin(instance, local, attrs):
    x, y = local["x"], local["y"]
    if instance.get("isMirror"):
        x = -x
    angle = math.radians(instance.get("rotation") or 0)
    c, s = math.cos(angle), math.sin(angle)
    return PinConnection(
        pin_number=attrs.get("Pin Number"),
        pin_name=attrs.get("Pin Name"),
        pin_type=attrs.get("Pin Type"),
        world_x=instance["x"] + x * c - y * s,
        world_y=instance["y"] + x * s + y * c,
    )


_EPS = 1e-3


def _touches(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    squared = dx * dx + dy * dy
    if not squared:
        return math.dist(p, a) <= _EPS
    t = max(0, min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / squared))
    return math.dist(p, (a[0] + t * dx, a[1] + t * dy)) <= _EPS


class _Connectivity:
    """DSU with project-wide names and page-local geometric contacts."""

    def __init__(self):
        self.parent = []
        self.names = {}
        self.wires = {}
        self.pins = {}

    def node(self, name=None):
        i = len(self.parent)
        self.parent.append(i)
        if name and name.strip():
            self.union(i, self.names.setdefault(name.strip(), i))
        return i

    def root(self, i):
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def union(self, a, b):
        a, b = self.root(a), self.root(b)
        self.parent[max(a, b)] = min(a, b)

    def connect_page(self, lines, points):
        for (i, a, b), (j, c, d) in combinations(lines, 2):
            if i != j and (
                _touches(a, c, d) or _touches(b, c, d) or _touches(c, a, b) or _touches(d, a, b)
            ):
                self.union(i, j)
        for i, p in points:
            for j, a, b in lines:
                if _touches(p, a, b):
                    self.union(i, j)
        for (i, p), (j, q) in combinations(points, 2):
            if math.dist(p, q) <= _EPS:
                self.union(i, j)

    def emit(self, graph):
        groups = defaultdict(list)
        labels = defaultdict(list)
        for i in range(len(self.parent)):
            groups[self.root(i)].append(i)
        for name, i in self.names.items():
            labels[self.root(i)].append(name)
        anonymous = (f"NET_{n:03d}" for n in count(1) if f"NET_{n:03d}" not in self.names)
        for root, nodes in groups.items():
            names = labels[root]
            if len(names) > 1:
                graph.warnings.append(f"Conflicting net names: {names}")
            if len(nodes) == 1 and not names and root not in self.wires:
                continue
            name = names[0] if names else next(anonymous)
            refs = []
            flags = []
            for i in nodes:
                if i in self.pins:
                    ref, pin, flag = self.pins[i]
                    pin.net_name = name
                    pin.connected = True
                    if ref:
                        refs.append((ref, pin.pin_number))
                    elif flag:
                        flags.append(flag)
            graph.nets.append(
                SchematicNet(
                    net_name=name,
                    canonical_role=_ROLES.get(name.upper()) if len(names) <= 1 else None,
                    pins=refs,
                    wire_ids=[self.wires[i] for i in nodes if i in self.wires],
                    flag_names=flags,
                )
            )


def _page(graph, dsu, docs, schematic, title, page):
    attrs = page["attributes"]
    wires = {wid: dsu.node(attrs[wid].get("NET")) for wid in page["WIRE"]}
    dsu.wires.update({node: wid for wid, node in wires.items()})
    lines = [
        (wires[d["lineGroup"]], (d["startX"], d["startY"]), (d["endX"], d["endY"]))
        for d in page["LINE"].values()
        if d.get("lineGroup") in wires
    ]
    points = []
    for kind in ("COMPONENT", "NETLABEL", "PORT"):
        for cid, item in page[kind].items():
            a = attrs[cid]
            ref = a.get("Designator") if kind == "COMPONENT" else None
            uid = a.get("Symbol") or item.get("symbolUuid")
            pins = []
            name = None
            if kind == "COMPONENT":
                symbol = docs.get(("SYMBOL", uid))
                dtype = next(iter(symbol["META"].values()), {}).get("docType") if symbol else None
                if not ref and dtype not in (18, 19):
                    continue
                if symbol:
                    pins = [
                        _pin(item, p, symbol["attributes"][pid])
                        for pid, p in symbol["PIN"].items()
                        if p.get("partId") == item.get("partId")
                    ]
                if not pins:
                    graph.warnings.append(f"{ref or cid}: no matching SYMBOL pins for partId")
            else:
                dtype = kind
                pins = [_pin(item, {"x": 0, "y": 0}, {})]
            if ref:
                _component(graph, title, schematic, cid, a, pins)
            else:
                name = (
                    a.get("Name")
                    or a.get("NET")
                    or item.get("name")
                    or item.get("netName")
                    or item.get("net")
                    or item.get("text")
                )
                graph.net_flags.append(
                    NetFlagInfo(
                        component_id=cid,
                        symbol_uuid=uid,
                        sheet=title,
                        name=name,
                        doc_type=dtype,
                        pins=pins,
                    )
                )
            for pin in pins:
                i = dsu.node(name)
                dsu.pins[i] = (ref, pin, name)
                points.append((i, (pin.world_x, pin.world_y)))
    dsu.connect_page(lines, points)


def read_schematic(project: str | Path) -> SchematicGraph:
    index = _project_index(Path(project))
    manifest, pages = _read_manifest(index)
    graph = SchematicGraph(
        project_name=manifest.get("name", index.stem),
        sheets=[],
        components=[],
        nets=[],
        net_flags=[],
    )
    dsu = _Connectivity()
    for sheet_id, schematic, title in pages:
        path = index.parent / "sch" / schematic / f"{title}.esch2"
        docs = _documents(path)
        if ("SCH_PAGE", sheet_id) not in docs:
            raise ValueError(f"{path}: missing SCH_PAGE {sheet_id}")
        graph.sheets.append(title)
        _page(graph, dsu, docs, schematic, title, docs["SCH_PAGE", sheet_id])
    dsu.emit(graph)
    return graph
