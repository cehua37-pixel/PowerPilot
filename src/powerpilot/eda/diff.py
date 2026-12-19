"""Structured component and net diffs between two JLCEDA folder projects."""

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .cli_bridge import snapshot_project_hashes
from .schematic import read_schematic


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class AttributeChange(_Model):
    key: str
    before: str | None
    after: str | None
    change_type: Literal["added", "removed", "modified"]


class ComponentDiff(_Model):
    designator: str
    component_id: str
    value_before: str | None
    value_after: str | None
    lcsc_before: str | None
    lcsc_after: str | None
    footprint_before: str | None
    footprint_after: str | None
    attribute_changes: list[AttributeChange] = Field(default_factory=list)
    internal_ids_preserved: bool


class NetDiff(_Model):
    net_name: str
    added_pins: list[tuple[str, str | None]] = Field(default_factory=list)
    removed_pins: list[tuple[str, str | None]] = Field(default_factory=list)


class ProjectDiffReport(_Model):
    source_project: str
    target_project: str
    source_hashes_before: dict[str, str]
    source_hashes_after: dict[str, str]
    source_untouched: bool
    component_diffs: list[ComponentDiff] = Field(default_factory=list)
    net_diffs: list[NetDiff] = Field(default_factory=list)
    unchanged_component_count: int
    net_topology_changed: bool


def diff_eprj3_projects(
    before_project: Path,
    after_project: Path,
    *,
    source_hashes_before: dict[str, str] | None = None,
) -> ProjectDiffReport:
    """Compare components, attributes, internal IDs and net connectivity across two projects."""
    before_dir = Path(before_project).resolve()
    after_dir = Path(after_project).resolve()
    hashes_before = (
        dict(source_hashes_before)
        if source_hashes_before is not None
        else snapshot_project_hashes(before_dir)
    )
    g_before = read_schematic(before_dir)
    g_after = read_schematic(after_dir)
    hashes_after = snapshot_project_hashes(before_dir)

    by_ref_before = {c.designator: c for c in g_before.components}
    by_ref_after = {c.designator: c for c in g_after.components}

    component_diffs: list[ComponentDiff] = []
    unchanged = 0
    for ref in sorted(set(by_ref_before) | set(by_ref_after)):
        cb = by_ref_before.get(ref)
        ca = by_ref_after.get(ref)
        if cb is None or ca is None:
            comp = ca or cb
            assert comp is not None
            component_diffs.append(
                ComponentDiff(
                    designator=ref,
                    component_id=comp.component_id,
                    value_before=cb.value if cb else None,
                    value_after=ca.value if ca else None,
                    lcsc_before=cb.lcsc if cb else None,
                    lcsc_after=ca.lcsc if ca else None,
                    footprint_before=cb.footprint if cb else None,
                    footprint_after=ca.footprint if ca else None,
                    internal_ids_preserved=False,
                )
            )
            continue
        attr_changes: list[AttributeChange] = []
        for key in sorted(set(cb.attributes) | set(ca.attributes)):
            in_b = key in cb.attributes
            in_a = key in ca.attributes
            vb = cb.attributes.get(key)
            va = ca.attributes.get(key)
            if not in_b and in_a:
                attr_changes.append(
                    AttributeChange(key=key, before=None, after=va, change_type="added")
                )
            elif in_b and not in_a:
                attr_changes.append(
                    AttributeChange(key=key, before=vb, after=None, change_type="removed")
                )
            elif vb != va:
                attr_changes.append(
                    AttributeChange(key=key, before=vb, after=va, change_type="modified")
                )
        ids_ok = cb.component_id == ca.component_id and cb.symbol_uuid == ca.symbol_uuid
        if attr_changes or not ids_ok:
            component_diffs.append(
                ComponentDiff(
                    designator=ref,
                    component_id=ca.component_id,
                    value_before=cb.value,
                    value_after=ca.value,
                    lcsc_before=cb.lcsc,
                    lcsc_after=ca.lcsc,
                    footprint_before=cb.footprint,
                    footprint_after=ca.footprint,
                    attribute_changes=attr_changes,
                    internal_ids_preserved=ids_ok,
                )
            )
        else:
            unchanged += 1

    nets_before = {n.net_name: set(n.pins) for n in g_before.nets}
    nets_after = {n.net_name: set(n.pins) for n in g_after.nets}
    net_diffs: list[NetDiff] = []
    for net_name in sorted(set(nets_before) | set(nets_after)):
        pb = nets_before.get(net_name, set())
        pa = nets_after.get(net_name, set())
        if pb != pa:
            net_diffs.append(
                NetDiff(
                    net_name=net_name,
                    added_pins=sorted(pa - pb),
                    removed_pins=sorted(pb - pa),
                )
            )

    return ProjectDiffReport(
        source_project=before_dir.name,
        target_project=after_dir.name,
        source_hashes_before=hashes_before,
        source_hashes_after=hashes_after,
        source_untouched=hashes_before == hashes_after,
        component_diffs=component_diffs,
        net_diffs=net_diffs,
        unchanged_component_count=unchanged,
        net_topology_changed=bool(net_diffs),
    )
