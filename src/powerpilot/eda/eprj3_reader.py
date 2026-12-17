"""Read indexed schematic pages without launching or modifying the editor."""

import json
from pathlib import Path

from pydantic import BaseModel


class Component(BaseModel):
    schematic: str
    sheet: str
    component_id: str
    designator: str
    value: str | None
    lcsc: str | None
    footprint: str | None
    attributes: dict[str, str | None]


def _page_attributes(path: Path, sheet_id: str) -> dict[str, dict]:
    components = {}
    attributes = {}
    in_page = False
    found = False
    lines = path.read_text(encoding="utf-8").splitlines()
    for number, line in enumerate(lines, 1):
        head, sep, body = line.partition("||")
        if not sep or (number < len(lines) and not body.endswith("|")):
            raise ValueError(f"{path}:{number}: invalid record delimiter")
        try:
            header = json.loads(head)
            kind = header["type"]
            data = None if body == "|" else json.loads(body.removesuffix("|"))
            if body != "|" and not isinstance(data, dict):
                raise ValueError("expected a JSON object as the record body")
            if kind == "DOCHEAD":
                in_page = data["docType"] == "SCH_PAGE" and data["uuid"] == sheet_id
                found |= in_page
            elif in_page and kind in ("COMPONENT", "ATTR"):
                records = components if kind == "COMPONENT" else attributes
                record_id = header["id"]
                if data is None:
                    records.pop(record_id, None)
                else:
                    records[record_id] = (number, data)
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError(f"{path}:{number}: {exc}") from exc

    if not found:
        raise ValueError(f"{path}: missing SCH_PAGE {sheet_id}")
    by_id = {key: {} for key in components}
    for number, attr in attributes.values():
        if not {"parentId", "key", "value"} <= attr.keys():
            raise ValueError(f"{path}:{number}: incomplete ATTR record")
        parent = attr["parentId"]
        if parent in by_id:
            by_id[parent][attr["key"]] = attr["value"]
    return by_id


def read_eprj3(project: str | Path) -> list[Component]:
    """Read live, designated components in index and page order."""
    index = Path(project)
    if index.is_dir():
        index = index / f"{index.name}.eprj3"
    try:
        manifest = json.loads(index.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{index}: {exc}") from exc
    if manifest["format"] != "folder":
        raise ValueError(f"{index}: expected folder format")
    profile = manifest["profile"]
    result = []
    for sheet_id, sheet in profile["sheets"].items():
        schematic = profile["schematics"][sheet["schematic_uuid"]]["name"]
        title = sheet["title"]
        if any(Path(name).name != name or name == ".." for name in (schematic, title)):
            raise ValueError(f"{index}: invalid schematic or sheet name")
        page = index.parent / "sch" / schematic / f"{title}.esch2"
        for component_id, attrs in _page_attributes(page, sheet_id).items():
            if not attrs.get("Designator"):
                continue
            result.append(
                Component(
                    schematic=schematic,
                    sheet=title,
                    component_id=component_id,
                    designator=attrs["Designator"],
                    value=attrs.get("Value"),
                    lcsc=attrs.get("Supplier Part") if attrs.get("Supplier") == "LCSC" else None,
                    footprint=attrs.get("Supplier Footprint"),
                    attributes=attrs,
                )
            )
    return result
