"""Generate an editable, CLI-validated synchronous Buck .eprj3 baseline template."""

import hashlib
import json
from pathlib import Path

from .cli_bridge import validate_eprj3_project

_SAMPLE_DIR = Path(__file__).resolve().parents[3] / "templates/sample_test"
_SAMPLE_PAGE = _SAMPLE_DIR / "sch/Schematic1_1/P1.esch2"

# Verified official JLCEDA Pro 4.1.128 SYMBOL/DEVICE/PART IDs embedded in sample_test.
_LIB = {
    "frame": ("8663370cfd9f2b92", "4f3c59365928fa55", "pid8a0e77bacb214e"),
    "inductor": ("397d94849f265ff1", "6f663d961c187c29", "FNR6045S100MT.1"),
    "capacitor": ("4680bc887a010841", "39979dbd808d3a9d", "CL21A226MAQNNNE.1"),
    "mosfet": ("f2072a66dc0d6ed4", "78f208b6cda20a06", "AO3400A_C700953.1"),
    "resistor": ("8fa4289267693bd5", "0384a7a1065f20d6", "0603WAF1002T5E.1"),
    "power": ("2d3d34360cef75be", "a3d7e86bea312d35", "pid8a0e77bacb214e"),
    "ground": ("a1d9217728d72ca4", "98bb8e6fcadfddd0", "pid8a0e77bacb214e"),
    "connector": ("02aee8c659873678", "a89cdaad663fec6a", "MTP125-1102S1.1"),
}


def _hex16(seed: str) -> str:
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]


def _extract_library_prefix() -> list[str]:
    """Copy the validated SYMBOL/FOOTPRINT/DEVICE/BLOB documents before SCH_PAGE."""
    lines = _SAMPLE_PAGE.read_text(encoding="utf-8").splitlines()
    prefix: list[str] = []
    for line in lines:
        head_s, _, body_s = line.partition("||")
        hdr = json.loads(head_s)
        if hdr.get("type") == "DOCHEAD":
            data = json.loads(body_s.removesuffix("|"))
            if data.get("docType") == "SCH_PAGE":
                break
        prefix.append(line if line.endswith("|") else line + "|")
    return prefix


def _dump(head: dict, body: dict, *, trailing_pipe: bool = True) -> str:
    suffix = "|" if trailing_pipe else ""
    return (
        f"{json.dumps(head, ensure_ascii=False, separators=(',', ':'))}||"
        f"{json.dumps(body, ensure_ascii=False, separators=(',', ':'))}{suffix}"
    )


def generate_sync_buck_template(
    dest_dir: Path,
    *,
    project_name: str = "sync_buck_baseline",
    validate: bool = True,
) -> Path:
    """Write a complete, editable 12 V -> 5 V / 3 A / 200 kHz sync Buck .eprj3 project."""
    root = Path(dest_dir)
    root.mkdir(parents=True, exist_ok=True)
    sch_name = "SyncBuck"
    sheet_title = "P1"
    board_uuid = _hex16(f"{project_name}:board")
    sch_uuid = _hex16(f"{project_name}:sch")
    sheet_uuid = _hex16(f"{project_name}:sheet")
    owner_uuid = "0819f05c4eef4c71ace90d822a990e87"

    manifest = {
        "name": project_name,
        "owner_uuid": owner_uuid,
        "creator_uuid": owner_uuid,
        "created_at": "2026-12-19 00:00:00",
        "updated_at": "2026-12-19 00:00:00",
        "modifier_uuid": owner_uuid,
        "content": "PowerPilot | Synchronous Buck 12V to 5V 3A 200kHz baseline template",
        "archive": False,
        "cbb_project": 0,
        "thumb": "",
        "ticket": 1,
        "g_ticket": 1,
        "boards": [],
        "block_symbol_attrs_groups": {},
        "default_sheet": sheet_uuid,
        "branch_uuid": "",
        "pcb_count": 0,
        "format": "folder",
        "profile": {
            "boards": {board_uuid: {"uuid": board_uuid, "title": "Board1", "zIndex": 1}},
            "schematics": {
                sch_uuid: {
                    "uuid": sch_uuid,
                    "name": sch_name,
                    "board": board_uuid,
                    "source": "",
                    "version": "1",
                    "updateTime": 1797523018483,
                }
            },
            "sheets": {
                sheet_uuid: {
                    "uuid": sheet_uuid,
                    "title": sheet_title,
                    "schematic_uuid": sch_uuid,
                    "zIndex": 1,
                    "source": "",
                    "version": "1",
                    "updateTime": 1797523018483,
                }
            },
            "pcbs": {},
            "panels": {},
            "blockSymbols": {},
            "owner": {"uuid": owner_uuid},
            "simSchematics": {},
            "simulations": {},
        },
        "config": {
            "defaultSheet": sheet_uuid,
            "settings": {
                "UNIVERSAL": {
                    "dataType": "UNIVERSAL",
                    "data": {
                        "allowLibRename": True,
                        "defaultNetName": True,
                        "wireMultipleNet": True,
                        "netFlagCrossLayerConnection": True,
                        "netLabelCrossPageConnection": True,
                        "busGenerateNetClass": True,
                        "relevanceDisplayRow": "SINGLE",
                        "relevanceBelongSchPage": "NAME",
                        "relevanceLocation": "ZONE",
                        "multipartCrossLayer": True,
                        "nonElectronicAddIntoBom": False,
                        "nonElectronicUpdatePcb": False,
                    },
                }
            },
        },
    }
    index_path = root / f"{project_name}.eprj3"
    index_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    sch_dir = root / "sch" / sch_name
    sch_dir.mkdir(parents=True, exist_ok=True)
    ecfg_lines = [
        _dump(
            {"type": "DOCHEAD", "ticket": 1},
            {
                "docType": "SCH",
                "client": "powerpilot",
                "uuid": sch_uuid,
                "updateTime": 1797523018483,
                "version": "1",
                "editVersion": "4.1.128",
                "user": {},
            },
        ),
        _dump(
            {"type": "META", "ticket": 1, "id": "META"},
            {"title": sch_name, "source": "", "board": board_uuid, "zIndex": None},
            trailing_pipe=False,
        ),
    ]
    (sch_dir / f"{sch_name}.ecfg").write_text("\n".join(ecfg_lines), encoding="utf-8")

    page_lines = _extract_library_prefix()
    ticket = 10
    z_index = 10

    def next_ids(tag: str) -> tuple[str, int, int]:
        nonlocal ticket, z_index
        ticket += 1
        z_index += 1
        return _hex16(f"{project_name}:{tag}:{ticket}"), ticket, z_index

    page_lines.append(
        _dump(
            {"type": "DOCHEAD", "ticket": 1000},
            {
                "docType": "SCH_PAGE",
                "client": "powerpilot",
                "uuid": sheet_uuid,
                "updateTime": 1797523018483,
                "version": "1",
                "editVersion": "4.1.128",
                "user": {},
            },
        )
    )
    page_lines.append(
        _dump(
            {"type": "META", "ticket": 2, "id": "META"},
            {"title": sheet_title, "schematic": sch_uuid, "source": "", "zIndex": 1},
        )
    )

    def add_attr(parent_id: str, key: str, value: str | None, *, visible: bool = False) -> None:
        aid, t, z = next_ids(f"attr:{parent_id}:{key}")
        page_lines.append(
            _dump(
                {"type": "ATTR", "ticket": t, "id": aid},
                {
                    "x": None,
                    "y": None,
                    "rotation": 0,
                    "color": None,
                    "fontFamily": None,
                    "fontSize": None,
                    "fontWeight": None,
                    "italic": None,
                    "underline": None,
                    "align": None,
                    "value": value,
                    "keyVisible": False,
                    "valueVisible": visible,
                    "key": key,
                    "fillColor": None,
                    "parentId": parent_id,
                    "zIndex": z,
                    "locked": False,
                    "yAxisDirection": "up",
                },
            )
        )

    def add_component(
        lib_key: str,
        tag: str,
        x: float,
        y: float,
        *,
        rotation: int = 0,
        mirror: bool = False,
        designator: str | None = None,
        attrs: dict[str, str | None] | None = None,
    ) -> None:
        sym_uuid, dev_uuid, part_id = _LIB[lib_key]
        cid, t, z = next_ids(f"comp:{tag}")
        page_lines.append(
            _dump(
                {"type": "COMPONENT", "ticket": t, "id": cid},
                {
                    "partId": part_id,
                    "x": x,
                    "y": y,
                    "rotation": rotation,
                    "isMirror": mirror,
                    "attrs": {
                        "Footprints": "[]",
                        "Devices": "[]",
                        "DeviceName": json.dumps({"name": "", "source": "", "uuid": dev_uuid}),
                        "FootprintName": None,
                        "Symbols": "[]",
                    },
                    "zIndex": z,
                    "yAxisDirection": "up",
                },
            )
        )
        add_attr(cid, "Symbol", sym_uuid)
        add_attr(cid, "Device", "")
        add_attr(cid, "Unique ID", f"pp_{tag}")
        add_attr(cid, "Footprint", None)
        if designator is not None:
            add_attr(cid, "Designator", designator, visible=True)
            add_attr(cid, "Supplier", None)
            add_attr(cid, "Supplier Part", None)
            add_attr(cid, "PP_DataOrigin", "template_estimate")
        for k, v in (attrs or {}).items():
            add_attr(cid, k, v, visible=(k in ("Value", "Name")))

    def add_wire(net: str, segments: list[tuple[float, float, float, float]]) -> None:
        wid, t, z = next_ids(f"wire:{net}")
        page_lines.append(
            _dump(
                {"type": "WIRE", "ticket": t, "id": wid},
                {"groupId": "", "locked": False, "zIndex": z},
            )
        )
        for idx, (x1, y1, x2, y2) in enumerate(segments):
            lid, lt, lz = next_ids(f"line:{net}:{idx}")
            page_lines.append(
                _dump(
                    {"type": "LINE", "ticket": lt, "id": lid},
                    {
                        "lineGroup": wid,
                        "startX": x1,
                        "startY": y1,
                        "endX": x2,
                        "endY": y2,
                        "strokeColor": None,
                        "strokeStyle": None,
                        "strokeWidth": None,
                        "fillColor": None,
                        "fillStyle": None,
                        "zIndex": lz,
                        "yAxisDirection": "up",
                    },
                )
            )
        add_attr(wid, "NET", net)

    # Drawing border
    add_component("frame", "frame", 0, 0, attrs={"@Project Name": project_name})

    # Power stage + feedback divider (all template_estimate, lcsc=None, zero fabricated LCSC)
    add_component(
        "connector",
        "J_IN",
        120,
        595,
        mirror=True,
        designator="J_IN",
        attrs={"Value": "VIN_IN", "Supplier Footprint": "HDR-2P"},
    )
    add_component(
        "connector",
        "J_OUT",
        1000,
        595,
        designator="J_OUT",
        attrs={"Value": "VOUT_LOAD", "Supplier Footprint": "HDR-2P"},
    )
    for ref, x in (("CIN1", 220), ("CIN2", 280)):
        add_component(
            "capacitor",
            ref,
            x,
            460,
            rotation=90,
            designator=ref,
            attrs={
                "Value": "22uF",
                "ESR": "4mΩ",
                "PP_C_EFF": "16.5uF",
                "Voltage": "25V",
                "Supplier Footprint": "1210",
                "Manufacturer Part": "CAP-MLCC-22U-25V-1210-X7R",
            },
        )
    add_component(
        "mosfet",
        "Q1",
        420,
        560,
        designator="Q1",
        attrs={
            "Value": "MOS-N-30V-10M",
            "RDS(on)": "10mΩ@5V",
            "PP_QG": "10nC",
            "PP_VF": "0.7V",
            "Voltage": "30V",
            "Supplier Footprint": "PDFN3x3",
            "Manufacturer Part": "MOS-N-30V-10M-PDFN3X3",
        },
    )
    add_component(
        "mosfet",
        "Q2",
        420,
        440,
        designator="Q2",
        attrs={
            "Value": "MOS-N-30V-6M",
            "RDS(on)": "6mΩ@5V",
            "PP_QG": "14nC",
            "PP_VF": "0.7V",
            "Voltage": "30V",
            "Supplier Footprint": "PDFN5x6",
            "Manufacturer Part": "MOS-N-30V-6M-PDFN5X6",
        },
    )
    add_component(
        "inductor",
        "L1",
        540,
        520,
        designator="L1",
        attrs={
            "Value": "16uH",
            "DCR": "20mΩ",
            "PP_CPAR": "1fF",
            "Supplier Footprint": "SMD-10x10",
            "Manufacturer Part": "IND-E24-16U-8A",
        },
    )
    for ref, x in (("COUT1", 680), ("COUT2", 740)):
        add_component(
            "capacitor",
            ref,
            x,
            460,
            rotation=90,
            designator=ref,
            attrs={
                "Value": "22uF",
                "ESR": "4mΩ",
                "PP_C_EFF": "20.46uF",
                "Voltage": "25V",
                "Supplier Footprint": "1210",
                "Manufacturer Part": "CAP-MLCC-22U-25V-1210-X7R",
            },
        )
    add_component(
        "resistor",
        "RFB1",
        860,
        540,
        rotation=90,
        designator="RFB1",
        attrs={"Value": "40kΩ", "Tolerance": "±1%", "Supplier Footprint": "0603"},
    )
    add_component(
        "resistor",
        "RFB2",
        860,
        460,
        rotation=90,
        designator="RFB2",
        attrs={"Value": "10kΩ", "Tolerance": "±1%", "Supplier Footprint": "0603"},
    )

    # Power/Ground NetFlags (META.docType == 18)
    for tag, lib_key, x, y, net_name in (
        ("flag_vin", "power", 180, 600, "VIN"),
        ("flag_sw", "power", 470, 520, "SW"),
        ("flag_vout", "power", 620, 600, "VOUT"),
        ("flag_fb", "power", 900, 500, "FB"),
        ("flag_gh", "power", 350, 560, "GATE_HS"),
        ("flag_gl", "power", 350, 440, "GATE_LS"),
        ("flag_gnd", "ground", 540, 380, "GND"),
    ):
        add_component(lib_key, tag, x, y, attrs={"Name": net_name})

    # Non-overlapping orthogonal wiring connecting every pin cleanly
    add_wire(
        "VIN",
        [
            (140, 600, 180, 600),
            (180, 600, 220, 600),
            (220, 600, 280, 600),
            (280, 600, 420, 600),
            (220, 600, 220, 480),
            (280, 600, 280, 480),
            (420, 600, 420, 580),
        ],
    )
    add_wire(
        "SW",
        [
            (420, 540, 420, 520),
            (420, 520, 420, 460),
            (420, 520, 470, 520),
            (470, 520, 520, 520),
        ],
    )
    add_wire(
        "VOUT",
        [
            (560, 520, 620, 520),
            (620, 520, 620, 600),
            (620, 600, 680, 600),
            (680, 600, 740, 600),
            (740, 600, 860, 600),
            (860, 600, 980, 600),
            (680, 600, 680, 480),
            (740, 600, 740, 480),
            (860, 600, 860, 560),
        ],
    )
    add_wire("FB", [(860, 520, 860, 500), (860, 500, 860, 480), (860, 500, 900, 500)])
    add_wire("GATE_HS", [(350, 560, 400, 560)])
    add_wire("GATE_LS", [(350, 440, 400, 440)])
    add_wire(
        "GND",
        [
            (140, 590, 140, 380),
            (140, 380, 220, 380),
            (220, 380, 280, 380),
            (280, 380, 420, 380),
            (420, 380, 540, 380),
            (540, 380, 680, 380),
            (680, 380, 740, 380),
            (740, 380, 860, 380),
            (860, 380, 980, 380),
            (980, 380, 980, 590),
            (220, 380, 220, 440),
            (280, 380, 280, 440),
            (420, 380, 420, 420),
            (680, 380, 680, 440),
            (740, 380, 740, 440),
            (860, 380, 860, 440),
        ],
    )

    page_lines[-1] = page_lines[-1].removesuffix("|")
    (sch_dir / f"{sheet_title}.esch2").write_text("\n".join(page_lines), encoding="utf-8")

    if validate:
        report = validate_eprj3_project(root)
        if not report.ok or report.error_count != 0:
            raise RuntimeError(
                f"Generated sync Buck template failed format validate: {report.model_dump()}"
            )
    return root
