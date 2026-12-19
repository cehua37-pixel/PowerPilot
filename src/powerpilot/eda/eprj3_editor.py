"""Copy-only JLCEDA .eprj3 parameter editor with CLI validation and readback diff."""

import hashlib
import json
import re
from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .cli_bridge import (
    ProjectValidationReport,
    copy_eprj3_project,
    snapshot_project_hashes,
    validate_eprj3_project,
    verify_project_hashes,
)
from .diff import ProjectDiffReport, diff_eprj3_projects
from .eprj3_reader import _project_index, _read_manifest
from .model_mapping import build_spice_model_map
from .schematic import _CUSTOM, _PARASITICS, _PASSIVES, read_schematic
from .topology import identify_buck_topology
from .units import parse_engineering_value

_PROTECTED_KEYS = frozenset({"Symbol", "Device", "Unique ID", "Designator", "Net", "NET"})
_BOM_KEYS = frozenset(
    {"Supplier", "Supplier Part", "Manufacturer Part", "Footprint", "Supplier Footprint"}
)
_LCSC_RE = re.compile(r"^C[0-9]+$")


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class ComponentParamEdit(_Model):
    """Single-component copy edit; BOM identity changes require explicit opt-in."""

    designator: str = Field(min_length=1)
    value: str | None = None
    attributes: dict[str, str | None] = Field(default_factory=dict)
    lcsc: str | None = None
    manufacturer_part: str | None = None
    footprint: str | None = None
    allow_bom_part_change: bool = False
    reason: str = ""

    @model_validator(mode="after")
    def _check_policy(self):
        protected = _PROTECTED_KEYS & set(self.attributes)
        if protected:
            raise ValueError(f"Cannot edit protected schematic attributes: {sorted(protected)}")
        bom_touched = (
            self.lcsc is not None
            or self.manufacturer_part is not None
            or self.footprint is not None
            or bool(_BOM_KEYS & set(self.attributes))
        )
        if bom_touched and not self.allow_bom_part_change:
            raise ValueError(
                f"{self.designator}: BOM/part identity edits require allow_bom_part_change=True"
            )
        if self.lcsc is not None and self.lcsc != "" and not _LCSC_RE.fullmatch(self.lcsc):
            raise ValueError(f"{self.designator}: invalid LCSC part number {self.lcsc!r}")
        return self

    def resolved_attr_updates(self) -> dict[str, str | None]:
        updates = dict(self.attributes)
        if self.value is not None:
            updates["Value"] = self.value
        if self.lcsc is not None:
            updates["Supplier Part"] = self.lcsc or None
            updates["Supplier"] = "LCSC" if self.lcsc else None
        if self.manufacturer_part is not None:
            updates["Manufacturer Part"] = self.manufacturer_part
        if self.footprint is not None:
            updates["Supplier Footprint"] = self.footprint
        return updates


class EditExecutionResult(_Model):
    copy_dir: Path
    index_path: Path
    applied_edits: list[ComponentParamEdit]
    diff: ProjectDiffReport
    validation: ProjectValidationReport
    readback_verified: bool
    diff_json_path: Path | None = None


def _validate_edit_values(designator: str, updates: dict[str, str | None]) -> None:
    kind = designator[0].upper()
    for key, raw in updates.items():
        if raw is None:
            continue
        if key == "Value" and kind in _PASSIVES:
            parsed = parse_engineering_value(raw, _PASSIVES[kind])
            if parsed.status != "ok" or parsed.value_si is None or parsed.value_si <= 0:
                raise ValueError(
                    f"{designator}.Value={raw!r} rejected ({parsed.status}: {parsed.note})"
                )
        elif key == "PP_DC_BIAS_FACTOR":
            try:
                factor = float(raw)
            except ValueError as exc:
                raise ValueError(f"{designator}.{key}={raw!r} must be a number in (0, 1]") from exc
            if not 0 < factor <= 1:
                raise ValueError(f"{designator}.{key}={raw!r} must be in (0, 1]")
        elif key in _PARASITICS or (key.startswith("PP_") and key[3:] in _CUSTOM):
            quantity = _PARASITICS.get(key) or _CUSTOM[key[3:]]
            parsed = parse_engineering_value(raw, quantity)
            if parsed.status != "ok" or parsed.value_si is None or parsed.value_si < 0:
                raise ValueError(
                    f"{designator}.{key}={raw!r} rejected ({parsed.status}: {parsed.note})"
                )


def _fresh_hex_id(existing_ids: set[str], seed: str) -> str:
    counter = 0
    while True:
        candidate = hashlib.sha256(f"{seed}:{counter}".encode()).hexdigest()[:16]
        if candidate not in existing_ids:
            existing_ids.add(candidate)
            return candidate
        counter += 1


def _patch_esch2_page(
    page_path: Path,
    sheet_id: str,
    updates_by_cid: dict[str, dict[str, str | None]],
) -> None:
    """Update existing ATTR values in place or append valid TSchAttr lines for new keys."""
    raw_text = page_path.read_text(encoding="utf-8")
    had_trailing_nl = raw_text.endswith("\n")
    lines = raw_text.splitlines()
    last_had_pipe = bool(lines and lines[-1].endswith("|"))

    in_page = False
    page_end_idx = len(lines)
    existing_ids: set[str] = set()
    max_ticket = 0
    max_z = 0
    comp_part_ids: dict[str, str | None] = {}
    # Track the latest active line index for each (parentId, key) inside the target SCH_PAGE.
    attr_line_idx: dict[tuple[str, str], int] = {}

    for idx, line in enumerate(lines):
        head_s, sep, body_s = line.partition("||")
        if not sep:
            raise ValueError(f"{page_path}:{idx + 1}: invalid record delimiter")
        header = json.loads(head_s)
        empty = body_s in ("", "|")
        data = None if empty else json.loads(body_s.removesuffix("|"))
        kind = header["type"]
        if kind == "DOCHEAD":
            if in_page:
                page_end_idx = idx
                in_page = False
            if data and data.get("docType") == "SCH_PAGE" and data.get("uuid") == sheet_id:
                in_page = True
        if not in_page:
            continue
        if "id" in header:
            existing_ids.add(str(header["id"]))
        if isinstance(header.get("ticket"), int):
            max_ticket = max(max_ticket, header["ticket"])
        if data is None:
            if kind == "ATTR":
                rid = header.get("id")
                for pair, line_no in list(attr_line_idx.items()):
                    if json.loads(lines[line_no].partition("||")[0]).get("id") == rid:
                        attr_line_idx.pop(pair, None)
            continue
        if isinstance(data.get("zIndex"), int):
            max_z = max(max_z, data["zIndex"])
        if kind == "COMPONENT":
            comp_part_ids[header["id"]] = data.get("partId")
        elif kind == "ATTR" and data.get("parentId") in updates_by_cid:
            attr_line_idx[(data["parentId"], data["key"])] = idx

    appended: list[str] = []
    for cid, kv in updates_by_cid.items():
        if cid not in comp_part_ids:
            raise ValueError(f"{page_path}: component {cid} not found in SCH_PAGE {sheet_id}")
        for key, new_val in kv.items():
            if (cid, key) in attr_line_idx:
                idx = attr_line_idx[(cid, key)]
                head_s, _, body_s = lines[idx].partition("||")
                has_pipe = body_s.endswith("|")
                data = json.loads(body_s.removesuffix("|"))
                data["value"] = new_val
                suffix = "|" if has_pipe else ""
                lines[idx] = (
                    f"{head_s}||{json.dumps(data, ensure_ascii=False, separators=(',', ':'))}"
                    f"{suffix}"
                )
            else:
                max_ticket += 1
                max_z += 1
                new_id = _fresh_hex_id(existing_ids, f"{sheet_id}:{cid}:{key}")
                head_obj = {"type": "ATTR", "ticket": max_ticket, "id": new_id}
                body_obj = {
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
                    "value": new_val,
                    "keyVisible": False,
                    "valueVisible": False,
                    "key": key,
                    "fillColor": None,
                    "parentId": cid,
                    "zIndex": max_z,
                    "locked": False,
                    "yAxisDirection": "up",
                }
                appended.append(
                    f"{json.dumps(head_obj, ensure_ascii=False, separators=(',', ':'))}||"
                    f"{json.dumps(body_obj, ensure_ascii=False, separators=(',', ':'))}|"
                )

    if appended:
        if page_end_idx > 0 and not lines[page_end_idx - 1].endswith("|"):
            lines[page_end_idx - 1] += "|"
        lines[page_end_idx:page_end_idx] = appended
        if not last_had_pipe and lines[-1].endswith("|"):
            lines[-1] = lines[-1].removesuffix("|")

    out = "\n".join(lines) + ("\n" if had_trailing_nl else "")
    page_path.write_text(out, encoding="utf-8")


def edit_eprj3_copy(
    source_project: Path,
    dest_project: Path,
    edits: Sequence[ComponentParamEdit],
    *,
    new_project_name: str | None = None,
    verify_mapping_guard: bool = True,
    write_diff_json: Path | None = None,
) -> EditExecutionResult:
    """Copy a folder project, patch parameters safely, run lceda-pro validate and diff readback."""
    src = Path(source_project).resolve(strict=True)
    dst = Path(dest_project).resolve()
    source_hashes_before = snapshot_project_hashes(src)
    try:
        graph = read_schematic(src)
        by_ref = {c.designator: c for c in graph.components}
        targets = [e.designator for e in edits]
        missing_refs = [ref for ref in targets if ref not in by_ref]
        if missing_refs:
            raise ValueError(f"Unknown designator(s) in {src.name}: {missing_refs}")

        if verify_mapping_guard:
            topo = identify_buck_topology(graph)
            model_map = build_spice_model_map(graph, topo)
            target_set = set(targets)
            blocking = [
                f"{b.designator}: {b.message}"
                for b in model_map.blockers
                if b.designator in target_set
                or any(b.message.startswith(f"Ambiguous {r}") for r in ("nets", *target_set))
            ]
            if blocking:
                raise ValueError(
                    "Auto-writeback blocked by schematic ambiguity/missing units: "
                    + "; ".join(blocking)
                )

        per_sheet_updates: dict[tuple[str, str], dict[str, dict[str, str | None]]] = {}
        for edit in edits:
            updates = edit.resolved_attr_updates()
            _validate_edit_values(edit.designator, updates)
            comp = by_ref[edit.designator]
            per_sheet_updates.setdefault((comp.schematic, comp.sheet), {}).setdefault(
                comp.component_id, {}
            ).update(updates)

        copy_res = copy_eprj3_project(src, dst, new_name=new_project_name)
        _, pages = _read_manifest(_project_index(copy_res.project_dir))
        sheet_ids = {(schematic, title): sid for sid, schematic, title in pages}

        for (schematic, title), cid_updates in per_sheet_updates.items():
            page_path = copy_res.project_dir / "sch" / schematic / f"{title}.esch2"
            _patch_esch2_page(page_path, sheet_ids[(schematic, title)], cid_updates)

        validation = validate_eprj3_project(copy_res.project_dir)
        if not validation.ok or validation.error_count != 0:
            problems = [
                p for f in validation.files for p in f.problems if p.get("severity") == "error"
            ]
            raise ValueError(
                f"Edited copy failed lceda-pro format validate ({validation.error_count} errors): "
                f"{problems[:5]}"
            )

        after_graph = read_schematic(copy_res.project_dir)
        after_by_ref = {c.designator: c for c in after_graph.components}
        readback_ok = True
        for edit in edits:
            comp = after_by_ref.get(edit.designator)
            if comp is None:
                readback_ok = False
                break
            for key, expected in edit.resolved_attr_updates().items():
                if comp.attributes.get(key) != expected:
                    readback_ok = False
                    break
        if not readback_ok:
            raise RuntimeError("Readback verification failed after editing copy")

        diff = diff_eprj3_projects(
            src, copy_res.project_dir, source_hashes_before=source_hashes_before
        )
        if not diff.source_untouched:
            raise RuntimeError("Source project SHA-256 changed during copy edit")

        diff_path: Path | None = None
        if write_diff_json is not None:
            diff_path = Path(write_diff_json)
            diff_path.parent.mkdir(parents=True, exist_ok=True)
            diff_path.write_text(diff.model_dump_json(indent=2), encoding="utf-8")

        return EditExecutionResult(
            copy_dir=copy_res.project_dir,
            index_path=copy_res.index_path,
            applied_edits=list(edits),
            diff=diff,
            validation=validation,
            readback_verified=readback_ok,
            diff_json_path=diff_path,
        )
    finally:
        if not verify_project_hashes(src, source_hashes_before):
            raise RuntimeError("Source project SHA-256 snapshot changed")
