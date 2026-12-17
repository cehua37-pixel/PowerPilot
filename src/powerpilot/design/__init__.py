"""Deterministic synchronous Buck power-stage design calculation package."""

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
    "BuckDesignSpec",
    "BuckModelAssumptions",
    "ConductionMode",
    "DeratingPolicy",
    "InductanceSource",
    "MultiPointOperatingSummary",
    "OperatingPointResult",
    "ParasiticDrops",
    "solve_operating_points",
]
