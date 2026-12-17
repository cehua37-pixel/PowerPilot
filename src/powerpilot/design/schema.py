"""SI-unit Pydantic v2 schemas for synchronous Buck power-stage design specifications."""

from __future__ import annotations

import math

from pydantic import BaseModel, ConfigDict, Field, model_validator

_VIN_REL_TOL = 1e-9
_VIN_ABS_TOL = 1e-12


def _dedupe_sorted_floats(values: list[float]) -> list[float]:
    """Return sorted unique native floats using tight floating-point tolerance."""
    deduped: list[float] = []
    for raw in sorted(float(v) for v in values):
        if not deduped or not math.isclose(
            raw, deduped[-1], rel_tol=_VIN_REL_TOL, abs_tol=_VIN_ABS_TOL
        ):
            deduped.append(raw)
    return deduped


class BuckModelAssumptions(BaseModel):
    """Explicit physical and thermal modeling assumptions for synchronous Buck calculations."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    ambient_temp_c: float = Field(default=25.0, ge=-40.0, le=125.0)
    max_junction_temp_c: float = Field(default=125.0, le=175.0)
    vdrive_v: float = Field(default=5.0, gt=0.0, le=20.0)
    dead_time_hl_s: float = Field(default=50e-9, ge=0.0)
    dead_time_lh_s: float = Field(default=50e-9, ge=0.0)
    sw_ringing_factor: float = Field(default=1.25, ge=1.0, le=2.0)
    rds_on_temp_factor: float = Field(default=1.25, ge=1.0, le=2.5)
    inductor_core_loss_ratio_of_copper: float = Field(default=0.35, ge=0.0, le=2.0)
    synchronous_forced_pwm: bool = True

    @model_validator(mode="after")
    def _validate_thermal_bounds(self) -> BuckModelAssumptions:
        if self.max_junction_temp_c <= self.ambient_temp_c:
            raise ValueError(
                f"max_junction_temp_c ({self.max_junction_temp_c} C) must be greater than "
                f"ambient_temp_c ({self.ambient_temp_c} C)"
            )
        return self


class DeratingPolicy(BaseModel):
    """Component stress derating warning/failure ratio thresholds (dimensionless 0..1)."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    mosfet_vds_warn_ratio: float = Field(default=0.70, gt=0.0, le=1.0)
    mosfet_vds_fail_ratio: float = Field(default=0.80, gt=0.0, le=1.0)
    mosfet_id_rms_warn_ratio: float = Field(default=0.60, gt=0.0, le=1.0)
    mosfet_id_rms_fail_ratio: float = Field(default=0.75, gt=0.0, le=1.0)
    inductor_isat_warn_ratio: float = Field(default=0.70, gt=0.0, le=1.0)
    inductor_isat_fail_ratio: float = Field(default=0.85, gt=0.0, le=1.0)
    inductor_irms_warn_ratio: float = Field(default=0.75, gt=0.0, le=1.0)
    inductor_irms_fail_ratio: float = Field(default=0.90, gt=0.0, le=1.0)
    cap_voltage_warn_ratio: float = Field(default=0.65, gt=0.0, le=1.0)
    cap_voltage_fail_ratio: float = Field(default=0.80, gt=0.0, le=1.0)
    cap_ripple_warn_ratio: float = Field(default=0.70, gt=0.0, le=1.0)
    cap_ripple_fail_ratio: float = Field(default=0.85, gt=0.0, le=1.0)

    @model_validator(mode="after")
    def _validate_warn_below_fail(self) -> DeratingPolicy:
        pairs = (
            ("mosfet_vds_warn_ratio", "mosfet_vds_fail_ratio"),
            ("mosfet_id_rms_warn_ratio", "mosfet_id_rms_fail_ratio"),
            ("inductor_isat_warn_ratio", "inductor_isat_fail_ratio"),
            ("inductor_irms_warn_ratio", "inductor_irms_fail_ratio"),
            ("cap_voltage_warn_ratio", "cap_voltage_fail_ratio"),
            ("cap_ripple_warn_ratio", "cap_ripple_fail_ratio"),
        )
        for warn_name, fail_name in pairs:
            warn_val = getattr(self, warn_name)
            fail_val = getattr(self, fail_name)
            if not (0.0 < warn_val < fail_val <= 1.0):
                raise ValueError(
                    f"{warn_name} ({warn_val}) must be strictly less than "
                    f"{fail_name} ({fail_val}) within (0, 1]"
                )
        return self


class BuckDesignSpec(BaseModel):
    """Top-level SI-unit design specification for a synchronous Buck converter."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    # Input voltage range
    vin_min_v: float = Field(default=9.0, gt=0.0)
    vin_nom_v: float = Field(default=12.0, gt=0.0)
    vin_max_v: float = Field(default=16.0, gt=0.0)
    vin_points_v: list[float] | None = None

    # Output voltage and load current bounds
    vout_v: float = Field(default=5.0, gt=0.0)
    iout_max_a: float = Field(default=3.0, gt=0.0)
    iout_min_a: float = Field(default=0.3, ge=0.0)

    # Switching frequency and ripple budgets
    fsw_hz: float = Field(default=200_000.0, gt=0.0)
    vout_ripple_max_v: float = Field(default=0.05, gt=0.0)
    esr_ripple_share_ratio: float = Field(default=0.5, gt=0.0, lt=1.0)
    vin_ripple_max_v: float | None = Field(default=None, gt=0.0)
    vin_esr_ripple_share_ratio: float = Field(default=0.3, gt=0.0, lt=1.0)
    inductor_ripple_ratio_min: float = Field(default=0.25, gt=0.0, lt=2.0)
    inductor_ripple_ratio_target: float = Field(default=0.30, gt=0.0, lt=2.0)
    inductor_ripple_ratio_max: float = Field(default=0.35, gt=0.0, lt=2.0)

    # Performance and transient load-step targets
    vout_dc_tolerance_ratio: float = Field(default=0.01, gt=0.0, lt=0.5)
    target_efficiency_min: float = Field(default=0.90, gt=0.0, lt=1.0)
    iout_step_low_a: float = Field(default=1.0, ge=0.0)
    iout_step_high_a: float = Field(default=3.0, gt=0.0)
    vout_step_overshoot_max_ratio: float = Field(default=0.05, gt=0.0, lt=0.5)
    load_step_edge_s: float = Field(default=5e-6, gt=0.0)
    load_step_recovery_max_s: float = Field(default=200e-6, gt=0.0)

    # Nested assumptions and derating policy
    assumptions: BuckModelAssumptions = Field(default_factory=BuckModelAssumptions)
    derating: DeratingPolicy = Field(default_factory=DeratingPolicy)

    def resolved_vin_points(self) -> list[float]:
        """Return deduplicated ascending Vin operating points in volts."""
        if self.vin_points_v is None:
            return _dedupe_sorted_floats([self.vin_min_v, self.vin_nom_v, self.vin_max_v])
        return _dedupe_sorted_floats(self.vin_points_v)

    def resolved_vin_ripple_max_v(self) -> float:
        """Return allowable input voltage ripple peak-to-peak in volts (default 2% of Vin_nom)."""
        if self.vin_ripple_max_v is not None:
            return float(self.vin_ripple_max_v)
        return float(0.02 * self.vin_nom_v)

    @model_validator(mode="after")
    def _validate_cross_field_physics(self) -> BuckDesignSpec:
        # 1. Buck voltage hierarchy: 0 < Vout < Vin_min <= Vin_nom <= Vin_max
        if self.vout_v >= self.vin_min_v:
            raise ValueError(
                f"Buck topology requires vout_v ({self.vout_v} V) < vin_min_v ({self.vin_min_v} V)"
            )
        if not (self.vin_min_v <= self.vin_nom_v <= self.vin_max_v):
            raise ValueError(
                f"Input voltages must satisfy vin_min_v ({self.vin_min_v} V) <= "
                f"vin_nom_v ({self.vin_nom_v} V) <= vin_max_v ({self.vin_max_v} V)"
            )

        # 2. Explicit Vin points validation
        if self.vin_points_v is not None:
            if len(self.vin_points_v) == 0:
                raise ValueError("vin_points_v must not be empty when explicitly provided")
            for pt in self.vin_points_v:
                if pt < self.vin_min_v or pt > self.vin_max_v:
                    raise ValueError(
                        f"vin_points_v entry {pt} V is outside "
                        f"[{self.vin_min_v} V, {self.vin_max_v} V]"
                    )
            for required_name, required_v in (
                ("vin_min_v", self.vin_min_v),
                ("vin_nom_v", self.vin_nom_v),
                ("vin_max_v", self.vin_max_v),
            ):
                if not any(
                    math.isclose(pt, required_v, rel_tol=_VIN_REL_TOL, abs_tol=_VIN_ABS_TOL)
                    for pt in self.vin_points_v
                ):
                    raise ValueError(
                        f"vin_points_v must include {required_name} ({required_v} V) "
                        "to cover full input operating boundaries"
                    )

        # 3. Load and step current ordering
        if self.iout_min_a > self.iout_max_a:
            raise ValueError(
                f"iout_min_a ({self.iout_min_a} A) must be <= iout_max_a ({self.iout_max_a} A)"
            )
        if not (0.0 <= self.iout_step_low_a < self.iout_step_high_a <= self.iout_max_a):
            raise ValueError(
                f"Load step currents must satisfy 0 <= iout_step_low_a ({self.iout_step_low_a} A) "
                f"< iout_step_high_a ({self.iout_step_high_a} A) <= iout_max_a ({self.iout_max_a} A)"
            )

        # 4. Ripple constraints
        if self.vout_ripple_max_v >= self.vout_v:
            raise ValueError(
                f"vout_ripple_max_v ({self.vout_ripple_max_v} V) must be < vout_v ({self.vout_v} V)"
            )
        eff_vin_ripple = self.resolved_vin_ripple_max_v()
        if eff_vin_ripple >= self.vin_min_v:
            raise ValueError(
                f"Effective vin_ripple_max_v ({eff_vin_ripple} V) must be < "
                f"vin_min_v ({self.vin_min_v} V)"
            )
        if not (
            self.inductor_ripple_ratio_min
            <= self.inductor_ripple_ratio_target
            <= self.inductor_ripple_ratio_max
        ):
            raise ValueError(
                "Inductor ripple ratios must satisfy min <= target <= max, got "
                f"min={self.inductor_ripple_ratio_min}, "
                f"target={self.inductor_ripple_ratio_target}, "
                f"max={self.inductor_ripple_ratio_max}"
            )

        # 5. Dead-time vs switching period constraints
        quarter_period_s = 0.25 / self.fsw_hz
        if self.assumptions.dead_time_hl_s >= quarter_period_s or math.isclose(
            self.assumptions.dead_time_hl_s, quarter_period_s, rel_tol=1e-12, abs_tol=0.0
        ):
            raise ValueError(
                f"dead_time_hl_s ({self.assumptions.dead_time_hl_s} s) must be < "
                f"1 / (4 * fsw_hz) ({quarter_period_s} s)"
            )
        if self.assumptions.dead_time_lh_s >= quarter_period_s or math.isclose(
            self.assumptions.dead_time_lh_s, quarter_period_s, rel_tol=1e-12, abs_tol=0.0
        ):
            raise ValueError(
                f"dead_time_lh_s ({self.assumptions.dead_time_lh_s} s) must be < "
                f"1 / (4 * fsw_hz) ({quarter_period_s} s)"
            )
        total_dead_time_s = self.assumptions.dead_time_hl_s + self.assumptions.dead_time_lh_s
        max_total_dead_time_s = 0.2 / self.fsw_hz
        if total_dead_time_s >= max_total_dead_time_s or math.isclose(
            total_dead_time_s, max_total_dead_time_s, rel_tol=1e-12, abs_tol=0.0
        ):
            raise ValueError(
                f"Total dead time dead_time_hl_s + dead_time_lh_s ({total_dead_time_s} s) "
                f"must be < 0.2 / fsw_hz ({max_total_dead_time_s} s)"
            )

        return self
