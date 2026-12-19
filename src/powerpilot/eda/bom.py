"""BOM export and schematic-to-BOM consistency verification."""

import csv
import json
from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from .schematic import read_schematic


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class BomRow(_Model):
    designator: str
    value: str | None = None
    lcsc: str | None = None
    footprint: str | None = None
    manufacturer_part: str | None = None
    esr: str | None = None
    dcr: str | None = None
    data_origin: str = "schematic"


class BomExportResult(_Model):
    project_name: str
    row_count: int
    rows: list[BomRow]
    csv_path: Path | None = None
    json_path: Path | None = None


class BomConsistencyReport(_Model):
    ok: bool
    schematic_count: int
    bom_count: int
    missing_in_bom: list[str] = Field(default_factory=list)
    extra_in_bom: list[str] = Field(default_factory=list)
    mismatches: list[str] = Field(default_factory=list)


_CSV_FIELDS = (
    "designator",
    "value",
    "lcsc",
    "footprint",
    "manufacturer_part",
    "esr",
    "dcr",
    "data_origin",
)


def _rows_from_project(project_dir: Path) -> tuple[str, list[BomRow]]:
    graph = read_schematic(project_dir)
    rows: list[BomRow] = []
    for c in sorted(graph.components, key=lambda item: item.designator):
        attrs = c.attributes
        rows.append(
            BomRow(
                designator=c.designator,
                value=c.value,
                lcsc=c.lcsc,
                footprint=c.footprint,
                manufacturer_part=c.manufacturer_part,
                esr=attrs.get("PP_ESR") or attrs.get("ESR"),
                dcr=attrs.get("PP_DCR") or attrs.get("DCR") or attrs.get("DC Resistance(DCR)"),
                data_origin=attrs.get("PP_DataOrigin") or "schematic",
            )
        )
    return graph.project_name, rows


def export_bom(
    project_dir: Path,
    out_dir: Path | None = None,
    *,
    stem: str = "bom",
) -> BomExportResult:
    """Export per-designator BOM rows to CSV and JSON without fabricating missing LCSC codes."""
    name, rows = _rows_from_project(Path(project_dir))
    csv_path: Path | None = None
    json_path: Path | None = None
    if out_dir is not None:
        target = Path(out_dir)
        target.mkdir(parents=True, exist_ok=True)
        csv_path = target / f"{stem}.csv"
        with csv_path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=_CSV_FIELDS)
            writer.writeheader()
            for row in rows:
                writer.writerow({k: (getattr(row, k) or "") for k in _CSV_FIELDS})
        json_path = target / f"{stem}.json"
        json_path.write_text(
            json.dumps(
                {"project_name": name, "rows": [r.model_dump() for r in rows]},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    return BomExportResult(
        project_name=name, row_count=len(rows), rows=rows, csv_path=csv_path, json_path=json_path
    )


def _load_bom_rows(source: Path | Sequence[BomRow]) -> list[BomRow]:
    if not isinstance(source, (str, Path)):
        return list(source)
    path = Path(source)
    if path.suffix.lower() == ".json":
        payload = json.loads(path.read_text(encoding="utf-8"))
        return [BomRow.model_validate(item) for item in payload["rows"]]
    with path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        return [
            BomRow(
                designator=row["designator"],
                value=row["value"] or None,
                lcsc=row["lcsc"] or None,
                footprint=row["footprint"] or None,
                manufacturer_part=row["manufacturer_part"] or None,
                esr=row["esr"] or None,
                dcr=row["dcr"] or None,
                data_origin=row.get("data_origin") or "schematic",
            )
            for row in reader
        ]


def verify_bom_consistency(
    project_dir: Path, bom_source: Path | Sequence[BomRow]
) -> BomConsistencyReport:
    """Re-read the .eprj3 schematic and check designator, value, LCSC and footprint equality."""
    _, expected_rows = _rows_from_project(Path(project_dir))
    actual_rows = _load_bom_rows(bom_source)
    exp_map = {r.designator: r for r in expected_rows}
    act_map = {r.designator: r for r in actual_rows}
    missing = sorted(set(exp_map) - set(act_map))
    extra = sorted(set(act_map) - set(exp_map))
    mismatches: list[str] = []
    for ref in sorted(set(exp_map) & set(act_map)):
        e, a = exp_map[ref], act_map[ref]
        for field in ("value", "lcsc", "footprint", "esr", "dcr"):
            if getattr(e, field) != getattr(a, field):
                mismatches.append(
                    f"{ref}.{field}: sch={getattr(e, field)!r} vs bom={getattr(a, field)!r}"
                )
    return BomConsistencyReport(
        ok=not (missing or extra or mismatches),
        schematic_count=len(expected_rows),
        bom_count=len(actual_rows),
        missing_in_bom=missing,
        extra_in_bom=extra,
        mismatches=mismatches,
    )
