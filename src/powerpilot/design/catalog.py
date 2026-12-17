"""Provenance-tracked power component catalog and IEC 60063 E24 sizing helpers."""

from __future__ import annotations

import json
import math
import re
from importlib import resources
from itertools import pairwise
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

E24_MANTISSAS: tuple[float, ...] = (
    1.0,
    1.1,
    1.2,
    1.3,
    1.5,
    1.6,
    1.8,
    2.0,
    2.2,
    2.4,
    2.7,
    3.0,
    3.3,
    3.6,
    3.9,
    4.3,
    4.7,
    5.1,
    5.6,
    6.2,
    6.8,
    7.5,
    8.2,
    9.1,
)

DataOrigin = Literal["verified_eprj3", "verified_datasheet", "template_estimate"]
DielectricType = Literal["MLCC_X7R", "MLCC_X5R", "POLYMER", "AL_ELEC"]

_LCSC_PATTERN = re.compile(r"^C[0-9]+$")
_E24_REL_TOL = 1e-12
_PROVENANCE_FIELDS = frozenset(
    {
        "part_id",
        "name",
        "manufacturer",
        "mpn",
        "lcsc",
        "footprint",
        "data_origin",
        "source_note",
        "estimated_fields",
    }
)

# Conservative default DC-bias derating tables: (Vdc / Vrated, C_eff / C_nom).
_DEFAULT_DC_BIAS_TABLES: dict[DielectricType, tuple[tuple[float, float], ...]] = {
    "MLCC_X7R": (
        (0.0, 1.00),
        (0.2, 0.92),
        (0.4, 0.80),
        (0.6, 0.65),
        (0.8, 0.50),
        (1.0, 0.38),
    ),
    "MLCC_X5R": (
        (0.0, 1.00),
        (0.2, 0.84),
        (0.4, 0.64),
        (0.6, 0.45),
        (0.8, 0.32),
        (1.0, 0.22),
    ),
    "POLYMER": ((0.0, 1.00), (1.0, 1.00)),
    "AL_ELEC": ((0.0, 1.00), (1.0, 1.00)),
}


def _validate_positive_finite(value: float, name: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0.0
    ):
        raise ValueError(f"{name} must be a positive finite number, got {value!r}")
    return float(value)


def _e24_value(mantissa: float, decade: int) -> float:
    return float(f"{mantissa:.1f}e{decade}")


def nearest_e24(value: float) -> float:
    """Return the E24 preferred value closest to value in logarithmic ratio."""
    val = _validate_positive_finite(value, "value")
    decade = math.floor(math.log10(val))
    candidates = [_e24_value(m, d) for d in (decade - 1, decade, decade + 1) for m in E24_MANTISSAS]
    return min(candidates, key=lambda c: (abs(math.log(c / val)), c))


def next_e24_up(value: float) -> float:
    """Return the smallest E24 preferred value >= value (within 1e-12 relative tolerance)."""
    val = _validate_positive_finite(value, "value")
    decade = math.floor(math.log10(val))
    for d in (decade - 1, decade, decade + 1):
        for m in E24_MANTISSAS:
            cand = _e24_value(m, d)
            if cand >= val or math.isclose(cand, val, rel_tol=_E24_REL_TOL, abs_tol=0.0):
                return cand
    raise RuntimeError(f"Failed to locate next E24 value for {val!r}")  # pragma: no cover


def e24_candidates_in_range(low: float, high: float) -> list[float]:
    """Return all ascending E24 preferred values within [low, high]."""
    lo = _validate_positive_finite(low, "low")
    hi = _validate_positive_finite(high, "high")
    if lo > hi:
        raise ValueError(f"low ({lo}) must be <= high ({hi})")
    d_min = math.floor(math.log10(lo)) - 1
    d_max = math.floor(math.log10(hi)) + 1
    result: list[float] = []
    for d in range(d_min, d_max + 1):
        for m in E24_MANTISSAS:
            cand = _e24_value(m, d)
            ge_lo = cand >= lo or math.isclose(cand, lo, rel_tol=_E24_REL_TOL, abs_tol=0.0)
            le_hi = cand <= hi or math.isclose(cand, hi, rel_tol=_E24_REL_TOL, abs_tol=0.0)
            if ge_lo and le_hi:
                result.append(cand)
    return result


class CatalogComponentBase(BaseModel):
    """Common provenance metadata and anti-fabrication guardrails for all catalog components."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    part_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    manufacturer: str | None = None
    mpn: str | None = None
    lcsc: str | None = None
    footprint: str = Field(min_length=1)
    data_origin: DataOrigin
    source_note: str = Field(min_length=1)
    estimated_fields: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_provenance_invariants(self) -> CatalogComponentBase:
        for attr in ("part_id", "name", "footprint", "source_note"):
            if not getattr(self, attr).strip():
                raise ValueError(f"{attr} must not be blank")

        if self.lcsc is not None:
            if not _LCSC_PATTERN.match(self.lcsc):
                raise ValueError(
                    f"lcsc ({self.lcsc!r}) must match LCSC format 'C<digits>', e.g. 'C168076'"
                )
            if self.data_origin == "template_estimate":
                raise ValueError(
                    f"{self.part_id}: template_estimate entries must set lcsc=None "
                    "(do not assign unverified LCSC part numbers)"
                )

        if self.data_origin == "template_estimate" and len(self.estimated_fields) == 0:
            raise ValueError(
                f"{self.part_id}: template_estimate entries must declare non-empty estimated_fields"
            )

        if len(set(self.estimated_fields)) != len(self.estimated_fields):
            raise ValueError(f"{self.part_id}: estimated_fields contains duplicate entries")

        valid_param_fields = set(type(self).model_fields.keys()) - _PROVENANCE_FIELDS
        unknown = [f for f in self.estimated_fields if f not in valid_param_fields]
        if unknown:
            raise ValueError(
                f"{self.part_id}: estimated_fields contains invalid field name(s) {unknown}; "
                f"allowed parameter fields are {sorted(valid_param_fields)}"
            )
        return self


class InductorSpec(CatalogComponentBase):
    """Power inductor catalog entry in SI base units."""

    inductance_h: float = Field(gt=0.0)
    tolerance_ratio: float = Field(gt=0.0, lt=1.0)
    dcr_ohm: float = Field(ge=0.0)
    i_sat_a: float = Field(gt=0.0)
    i_rms_a: float = Field(gt=0.0)
    core_type: str = Field(min_length=1)


class CapacitorSpec(CatalogComponentBase):
    """Input/output capacitor catalog entry with DC-bias capacitance derating."""

    capacitance_f: float = Field(gt=0.0)
    tolerance_ratio: float = Field(gt=0.0, lt=1.0)
    voltage_rated_v: float = Field(gt=0.0)
    esr_ohm: float = Field(ge=0.0)
    i_rms_rated_a: float = Field(gt=0.0)
    dielectric_type: DielectricType
    dc_bias_table: list[tuple[float, float]] | None = None

    @model_validator(mode="after")
    def _validate_dc_bias_table(self) -> CapacitorSpec:
        if self.dc_bias_table is None:
            return self
        if len(self.dc_bias_table) < 2:
            raise ValueError(f"{self.part_id}: dc_bias_table must contain at least 2 points")

        first_ratio, first_factor = self.dc_bias_table[0]
        last_ratio, _ = self.dc_bias_table[-1]
        if not math.isclose(first_ratio, 0.0, abs_tol=1e-12) or not math.isclose(
            first_factor, 1.0, abs_tol=1e-12
        ):
            raise ValueError(f"{self.part_id}: dc_bias_table must start at (0.0, 1.0)")
        if not math.isclose(last_ratio, 1.0, abs_tol=1e-12):
            raise ValueError(f"{self.part_id}: dc_bias_table must end at voltage ratio 1.0")

        prev_ratio = -1.0
        prev_factor = 1.0
        for ratio, factor in self.dc_bias_table:
            if not (0.0 <= ratio <= 1.0):
                raise ValueError(
                    f"{self.part_id}: dc_bias_table voltage ratio {ratio} must be within [0, 1]"
                )
            if ratio <= prev_ratio:
                raise ValueError(
                    f"{self.part_id}: dc_bias_table voltage ratios must be strictly increasing"
                )
            if not (0.0 < factor <= 1.0):
                raise ValueError(
                    f"{self.part_id}: dc_bias_table factor {factor} must be within (0, 1]"
                )
            if factor > prev_factor + 1e-12:
                raise ValueError(
                    f"{self.part_id}: dc_bias_table factors must be monotonically non-increasing"
                )
            prev_ratio = ratio
            prev_factor = factor
        return self

    def effective_capacitance_f(self, v_dc_v: float) -> tuple[float, float]:
        """Return (c_eff_f, dc_bias_factor) at DC bias voltage v_dc_v >= 0."""
        if (
            isinstance(v_dc_v, bool)
            or not isinstance(v_dc_v, (int, float))
            or not math.isfinite(v_dc_v)
            or v_dc_v < 0.0
        ):
            raise ValueError(f"v_dc_v must be a finite non-negative number, got {v_dc_v!r}")

        table: tuple[tuple[float, float], ...] | list[tuple[float, float]] = (
            self.dc_bias_table
            if self.dc_bias_table is not None
            else _DEFAULT_DC_BIAS_TABLES[self.dielectric_type]
        )
        ratio = float(v_dc_v) / self.voltage_rated_v
        if ratio <= 0.0:
            factor = float(table[0][1])
        elif ratio >= table[-1][0]:
            factor = float(table[-1][1])
        else:
            factor = float(table[-1][1])
            for (r0, f0), (r1, f1) in pairwise(table):
                if r0 <= ratio <= r1:
                    t = (ratio - r0) / (r1 - r0)
                    factor = float(f0 + (f1 - f0) * t)
                    break
        return float(self.capacitance_f * factor), factor


class MosfetSpec(CatalogComponentBase):
    """N-channel power MOSFET catalog entry in SI base units."""

    v_ds_max_v: float = Field(gt=0.0)
    i_d_cont_a: float = Field(gt=0.0)
    r_ds_on_ohm: float = Field(gt=0.0)
    r_ds_on_vgs_v: float = Field(gt=0.0)
    q_g_c: float = Field(gt=0.0)
    v_gs_max_v: float = Field(gt=0.0)
    v_f_diode_v: float = Field(gt=0.0)
    t_r_s: float = Field(ge=0.0)
    t_f_s: float = Field(ge=0.0)
    p_d_max_w: float = Field(gt=0.0)

    @model_validator(mode="after")
    def _validate_gate_rating(self) -> MosfetSpec:
        if self.r_ds_on_vgs_v > self.v_gs_max_v:
            raise ValueError(
                f"{self.part_id}: r_ds_on_vgs_v ({self.r_ds_on_vgs_v} V) cannot exceed "
                f"v_gs_max_v ({self.v_gs_max_v} V)"
            )
        return self


class ComponentCatalog(BaseModel):
    """Container of provenance-tracked inductors, capacitors, and MOSFETs."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    schema_version: str = "1.0"
    inductors: list[InductorSpec] = Field(default_factory=list)
    capacitors: list[CapacitorSpec] = Field(default_factory=list)
    mosfets: list[MosfetSpec] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_unique_part_ids(self) -> ComponentCatalog:
        seen: set[str] = set()
        for part in self.all_parts():
            if part.part_id in seen:
                raise ValueError(f"Duplicate part_id in ComponentCatalog: {part.part_id!r}")
            seen.add(part.part_id)
        return self

    def all_parts(self) -> list[CatalogComponentBase]:
        """Return every component in deterministic category order."""
        return [*self.inductors, *self.capacitors, *self.mosfets]

    def get_inductor(self, part_id: str) -> InductorSpec:
        for item in self.inductors:
            if item.part_id == part_id:
                return item
        raise KeyError(f"Inductor part_id not found: {part_id!r}")

    def get_capacitor(self, part_id: str) -> CapacitorSpec:
        for item in self.capacitors:
            if item.part_id == part_id:
                return item
        raise KeyError(f"Capacitor part_id not found: {part_id!r}")

    def get_mosfet(self, part_id: str) -> MosfetSpec:
        for item in self.mosfets:
            if item.part_id == part_id:
                return item
        raise KeyError(f"MOSFET part_id not found: {part_id!r}")


def load_default_catalog() -> ComponentCatalog:
    """Load the packaged default catalog from powerpilot.design.data/default_catalog.json."""
    resource = resources.files("powerpilot.design.data").joinpath("default_catalog.json")
    raw = json.loads(resource.read_text(encoding="utf-8"))
    return ComponentCatalog.model_validate(raw)


def _merge_category(base_items: list, override_items: list) -> list:
    merged = list(base_items)
    index_by_id = {item.part_id: idx for idx, item in enumerate(merged)}
    for item in override_items:
        if item.part_id in index_by_id:
            merged[index_by_id[item.part_id]] = item
        else:
            index_by_id[item.part_id] = len(merged)
            merged.append(item)
    return merged


def load_catalog_from_json(
    path: str | Path,
    merge_with_default: bool = True,
) -> ComponentCatalog:
    """Load a user-supplied JSON catalog, optionally overriding/appending onto the default."""
    catalog_path = Path(path)
    raw = json.loads(catalog_path.read_text(encoding="utf-8"))
    custom = ComponentCatalog.model_validate(raw)
    if not merge_with_default:
        return custom

    base = load_default_catalog()
    base_cat_by_id: dict[str, str] = {}
    for item in base.inductors:
        base_cat_by_id[item.part_id] = "inductors"
    for item in base.capacitors:
        base_cat_by_id[item.part_id] = "capacitors"
    for item in base.mosfets:
        base_cat_by_id[item.part_id] = "mosfets"

    for cat_name, items in (
        ("inductors", custom.inductors),
        ("capacitors", custom.capacitors),
        ("mosfets", custom.mosfets),
    ):
        for item in items:
            prev_cat = base_cat_by_id.get(item.part_id)
            if prev_cat is not None and prev_cat != cat_name:
                raise ValueError(
                    f"Cannot merge part_id {item.part_id!r} into {cat_name}: "
                    f"already exists in {prev_cat}"
                )

    return ComponentCatalog(
        schema_version=custom.schema_version,
        inductors=_merge_category(base.inductors, custom.inductors),
        capacitors=_merge_category(base.capacitors, custom.capacitors),
        mosfets=_merge_category(base.mosfets, custom.mosfets),
    )
