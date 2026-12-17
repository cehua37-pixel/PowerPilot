"""Deterministic synchronous Buck power-stage design calculation package."""

from powerpilot.design.catalog import (
    E24_MANTISSAS,
    CapacitorSpec,
    CatalogComponentBase,
    ComponentCatalog,
    DataOrigin,
    DielectricType,
    InductorSpec,
    MosfetSpec,
    e24_candidates_in_range,
    load_catalog_from_json,
    load_default_catalog,
    nearest_e24,
    next_e24_up,
)
from powerpilot.design.operating_point import (
    ConductionMode,
    InductanceSource,
    MultiPointOperatingSummary,
    OperatingPointResult,
    ParasiticDrops,
    solve_operating_points,
)
from powerpilot.design.schema import (
    BuckDesignSpec,
    BuckModelAssumptions,
    DeratingPolicy,
)

__all__ = [
    "E24_MANTISSAS",
    "BuckDesignSpec",
    "BuckModelAssumptions",
    "CapacitorSpec",
    "CatalogComponentBase",
    "ComponentCatalog",
    "ConductionMode",
    "DataOrigin",
    "DeratingPolicy",
    "DielectricType",
    "InductanceSource",
    "InductorSpec",
    "MosfetSpec",
    "MultiPointOperatingSummary",
    "OperatingPointResult",
    "ParasiticDrops",
    "e24_candidates_in_range",
    "load_catalog_from_json",
    "load_default_catalog",
    "nearest_e24",
    "next_e24_up",
    "solve_operating_points",
]
