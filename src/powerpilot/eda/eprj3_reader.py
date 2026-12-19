"""Read indexed schematic pages without launching or modifying the editor."""

import json
from collections.abc import Iterator
from pathlib import Path

from pydantic import BaseModel, ConfigDict


class Component(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    schematic: str
    sheet: str
    component_id: str
    designator: str
    value: str | None
    lcsc: str | None
    footprint: str | None
    attributes: dict[str, str | None]


def iter_records(path: Path) -> Iterator[tuple[int, dict, dict | None]]:
    """Yield line number, header and body in file order, including deletion markers."""
    lines = path.read_text(encoding="utf-8").splitlines()
    for number, line in enumerate(lines, 1):
        head, sep, body = line.partition("||")
        if not sep or (number < len(lines) and not body.endswith("|")):
            raise ValueError(f"{path}:{number}: invalid record delimiter")
        try:
            header = json.loads(head)
            if not isinstance(header["type"], str):
                raise TypeError("expected a record type")
            empty = body in ("", "|")
            data = None if empty else json.loads(body.removesuffix("|"))
            if not empty and not isinstance(data, dict):
                raise ValueError("expected a JSON object as the record body")
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError(f"{path}:{number}: {exc}") from exc
        yield number, header, data


def _page_attributes(path: Path, sheet_id: str) -> dict[str, dict]:
    components = {}
    attributes = {}
    in_page = False
    found = False
    for number, header, data in iter_records(path):
        kind = header["type"]
        try:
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


def _project_index(project: Path) -> Path:
    if not project.is_dir():
        return project
    named = project / f"{project.name}.eprj3"
    if named.is_file():
        return named
    candidates = list(project.glob("*.eprj3"))
    return candidates[0] if len(candidates) == 1 else named


def _read_manifest(index: Path) -> tuple[dict, list[tuple[str, str, str]]]:
    """Validate the folder index and resolve sheet references without opening the pages."""
    try:
        manifest = json.loads(index.read_text(encoding="utf-8"))
        if manifest["format"] != "folder":
            raise ValueError("expected folder format")
        profile = manifest["profile"]
        sheets, schematics = profile["sheets"], profile["schematics"]
        if not isinstance(sheets, dict) or not isinstance(schematics, dict):
            raise TypeError("sheets and schematics must be objects")
        pages = []
        for sheet_id, sheet in sheets.items():
            schematic = schematics[sheet["schematic_uuid"]]["name"]
            title = sheet["title"]
            for name in (schematic, title):
                if not isinstance(name, str) or not name or Path(name).name != name or name == "..":
                    raise ValueError("invalid schematic or sheet name")
            pages.append((sheet_id, schematic, title))
        return manifest, pages
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"{index}: {exc}") from exc


def read_eprj3(project: str | Path) -> list[Component]:
    """Read live, designated components in index and page order."""
    index = _project_index(Path(project))
    _, pages = _read_manifest(index)
    result = []
    for sheet_id, schematic, title in pages:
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
