"""Parse explicit engineering units without guessing a scale from a designator."""

import math
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict

Quantity = Literal[
    "resistance",
    "capacitance",
    "inductance",
    "voltage",
    "current",
    "frequency",
    "tolerance",
    "charge",
    "time",
    "dimensionless",
]


class ParsedEngineeringValue(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    raw: str | None
    value_si: float | None = None
    quantity: Quantity | None = None
    unit: str | None = None
    test_condition: str | None = None
    status: Literal["ok", "missing", "unit_missing", "ambiguous", "unparseable"]
    note: str | None = None


_PREFIX = {
    "": 1,
    "f": 1e-15,
    "p": 1e-12,
    "n": 1e-9,
    "u": 1e-6,
    "µ": 1e-6,
    "μ": 1e-6,
    "m": 1e-3,
    "k": 1e3,
    "K": 1e3,
    "M": 1e6,
    "Meg": 1e6,
    "G": 1e9,
}
_UNITS = {
    "Ω": "resistance",
    "F": "capacitance",
    "H": "inductance",
    "V": "voltage",
    "A": "current",
    "Hz": "frequency",
    "%": "tolerance",
    "C": "charge",
    "s": "time",
}
_NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"


def parse_engineering_value(
    raw: str | None, expected_quantity: Quantity | None = None
) -> ParsedEngineeringValue:
    """Keep the original unit and condition. Only explicit, compatible units yield SI values."""
    fields = {"raw": raw, "quantity": expected_quantity}
    if raw is None or not raw.strip():
        return ParsedEngineeringValue(**fields, status="missing", note="No attribute value")
    value, sep, condition = raw.strip().partition("@")
    if sep:
        if not condition.strip() or "@" in condition:
            return ParsedEngineeringValue(
                **fields, status="ambiguous", note="Invalid test condition"
            )
        fields["test_condition"] = condition.strip()
    value = value.strip()
    if re.fullmatch(_NUMBER, value):
        return ParsedEngineeringValue(
            **fields, status="unit_missing", note="Explicit unit required"
        )
    match = re.fullmatch(
        rf"(±)?\s*({_NUMBER})\s*(Meg|[fpnuµμmkKMG]?)(Ω|(?i:ohms?)|F|H|V|A|Hz|%|C|s)", value
    )
    if not match:
        ambiguous = not value.startswith("=") and len(re.findall(_NUMBER, value)) > 1
        return ParsedEngineeringValue(
            **fields,
            status="ambiguous" if ambiguous else "unparseable",
            note="Expected one number with a unit",
        )
    plusminus, number, prefix, unit = match.groups()
    quantity = _UNITS.get(unit, "resistance")
    fields.update(unit=prefix + unit, quantity=quantity)
    if (
        (expected_quantity and quantity != expected_quantity)
        or (plusminus and unit != "%")
        or (prefix and unit == "%")
    ):
        return ParsedEngineeringValue(
            **fields, status="ambiguous", note="Incompatible quantity or unit"
        )
    result = float(number) * _PREFIX[prefix] * (0.01 if unit == "%" else 1)
    if not math.isfinite(result):
        return ParsedEngineeringValue(**fields, status="unparseable", note="Non-finite result")
    return ParsedEngineeringValue(**fields, value_si=result, status="ok")
