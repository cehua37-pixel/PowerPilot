"""Build portable, open-loop Buck transients from a phase-2 design or its JSON report."""

import math
from pathlib import Path
from string import Template
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveFloat, model_validator

from powerpilot.design import BuckDesignResult
from powerpilot.design.operating_point import _compute_lossy_duty

_TEMPLATES = Path(__file__).resolve().parents[3] / "templates/netlists"
Design = BuckDesignResult | str | Path
Fidelity = Literal["ideal", "parasitic"]
Mode = Literal["steady", "soft_start", "hard_start", "load_step"]


class BuckSimParams(BaseModel):
    """Resolved SI values used by the core deck, including aggregate bank parasitics."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, frozen=True)

    model_fidelity: Fidelity
    control_mode: Literal["open_loop"] = "open_loop"
    mode: Mode
    vin_v: PositiveFloat
    vout_v: PositiveFloat
    iout_a: float = Field(ge=0)
    fsw_hz: PositiveFloat
    duty: float = Field(gt=0, lt=1)
    synchronous_forced_pwm: bool
    vdrive_v: PositiveFloat
    dead_time_hl_s: float = Field(ge=0)
    dead_time_lh_s: float = Field(ge=0)
    edge_s: PositiveFloat = 2e-9
    inductance_h: PositiveFloat
    dcr_ohm: PositiveFloat
    # The catalog has no characterized winding capacitance. Keep the numerical
    # floor unless the caller supplies a value for a high-frequency study.
    cpar_f: PositiveFloat = 1e-15
    cin_f: PositiveFloat
    cout_f: PositiveFloat
    esr_in_ohm: PositiveFloat
    esr_out_ohm: PositiveFloat
    esl_in_h: PositiveFloat
    esl_out_h: PositiveFloat
    ron_hs_ohm: PositiveFloat
    ron_ls_ohm: PositiveFloat
    qg_hs_c: PositiveFloat
    qg_ls_c: PositiveFloat
    vf_hs_v: PositiveFloat
    vf_ls_v: PositiveFloat
    l_sw_par_h: PositiveFloat
    r_feed_ohm: PositiveFloat = 5e-3
    cds_f: PositiveFloat = 300e-12
    rg_ohm: PositiveFloat = 2
    r_snub_ohm: PositiveFloat = 2.2
    c_snub_f: PositiveFloat = 680e-12
    max_step_s: PositiveFloat
    expected_stop_s: PositiveFloat
    save_start_s: float = Field(ge=0)
    soft_start_s: PositiveFloat
    input_ramp_s: PositiveFloat | None = None
    step_start_s: PositiveFloat
    step_interval_s: PositiveFloat
    step_low_a: float = Field(ge=0)
    step_high_a: PositiveFloat
    step_edge_s: PositiveFloat
    step_direction: Literal["up", "down", "both"]

    @property
    def pw_hs(self) -> float:
        return self.duty / self.fsw_hz - self.edge_s

    @property
    def pw_ls(self) -> float:
        return (
            (1 - self.duty) / self.fsw_hz - self.dead_time_hl_s - self.dead_time_lh_s - self.edge_s
        )

    @model_validator(mode="after")
    def _validate_timing(self):
        if self.pw_hs <= 0 or self.pw_ls <= 0:
            raise ValueError("Both pw_hs and pw_ls must be positive after edges and dead time")
        if self.save_start_s >= self.expected_stop_s:
            raise ValueError("save_start_s must precede expected_stop_s")
        if self.input_ramp_s is not None and self.input_ramp_s >= self.expected_stop_s:
            raise ValueError("Input ramp must finish before the transient ends")
        if self.mode in ("soft_start", "hard_start") and self.soft_start_s >= self.expected_stop_s:
            raise ValueError("Soft-start ramp must finish before the transient ends")
        if self.mode == "load_step":
            last = self.step_start_s + (
                self.step_interval_s if self.step_direction == "both" else 0
            )
            if (
                self.step_interval_s <= self.step_edge_s
                or last + self.step_edge_s >= self.expected_stop_s
            ):
                raise ValueError("Load edges must not overlap or exceed the transient")
        return self


class SimNetlistBundle(BaseModel):
    """Self-describing input to either checked runner."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, frozen=True)

    netlist_text: str
    params_snapshot: BuckSimParams
    included_losses: list[str]
    excluded_losses: list[str]
    current_directions: dict[str, str]

    @property
    def model_fidelity(self) -> Fidelity:
        return self.params_snapshot.model_fidelity

    @property
    def control_mode(self) -> str:
        return self.params_snapshot.control_mode

    @property
    def expected_stop_s(self) -> float:
        return self.params_snapshot.expected_stop_s

    @property
    def max_step_s(self) -> float:
        return self.params_snapshot.max_step_s

    def write(self, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.netlist_text, encoding="ascii")
        return path


def estimate_settling_time_s(
    inductance_h: float,
    capacitance_f: float,
    r_series_ohm: float,
    fsw_hz: float,
    r_load_ohm: float | None = None,
) -> float:
    """Fourteen slow-pole time constants, rounded up to complete PWM periods.

    A regulated current sink has zero incremental conductance at nominal Vout.
    For a resistive load include both the series resistance and load damping.
    """
    values = [inductance_h, capacitance_f, r_series_ohm, fsw_hz]
    if r_load_ohm is not None:
        values.append(r_load_ohm)
    if not all(math.isfinite(x) and x > 0 for x in values):
        raise ValueError("Settling time requires positive, finite circuit parameters")
    g = 0.0 if r_load_ohm is None else 1 / r_load_ohm
    alpha = (r_series_ohm / inductance_h + g / capacitance_f) / 2
    omega_sq = (1 + r_series_ohm * g) / (inductance_h * capacitance_f)
    rate = alpha if alpha**2 <= omega_sq else omega_sq / (alpha + math.sqrt(alpha**2 - omega_sq))
    return math.ceil(14 * fsw_hz / rate) / fsw_hz


def _drive(p: BuckSimParams) -> str:
    if p.mode in ("soft_start", "hard_start"):
        low = "gate_ls" if p.synchronous_forced_pwm else "unused_ls"
        drive = (
            f"Xpwm gate_hs {low} pp_pwm_softstart FSW={p.fsw_hz} DUTY_TARGET={p.duty}"
            f"\n+ T_SS={p.soft_start_s} TD_HL={p.dead_time_hl_s} TD_LH={p.dead_time_lh_s} VDRV={p.vdrive_v}"
        )
        return drive if p.synchronous_forced_pwm else drive + "\nVls gate_ls 0 0"
    period = 1 / p.fsw_hz
    # Separate PULSE breakpoints from period-aligned PWL load corners. Coincident
    # events can force ngspice below the timestamp precision of its ASCII RAW.
    phase = period / 4 if p.mode == "load_step" else 0.0
    # LS falls first. At half amplitude HS rises TD_LH later, then falls D*T
    # later. LS rises TD_HL after that. Initial DC state is LS on.
    high = (
        f"Vhs gate_hs 0 PULSE(0 {p.vdrive_v} {phase + p.dead_time_lh_s} "
        f"{p.edge_s} {p.edge_s} {p.pw_hs} {period})"
    )
    low = "Vls gate_ls 0 0"
    if p.synchronous_forced_pwm:
        off_width = period - p.pw_ls - 2 * p.edge_s
        low = f"Vls gate_ls 0 PULSE({p.vdrive_v} 0 {phase} {p.edge_s} {p.edge_s} {off_width} {period})"
    return high + "\n" + low


def _load(p: BuckSimParams) -> str:
    if p.mode != "load_step":
        if p.iout_a == 0:
            return "Iload load 0 0"
        return f"Rload load 0 {p.vout_v / p.iout_a}"
    a, b = p.step_low_a, p.step_high_a
    if p.step_direction == "down":
        a, b = b, a
    t = p.step_start_s
    points = f"0 {a} {t} {a} {t + p.step_edge_s} {b}"
    if p.step_direction == "both":
        t += p.step_interval_s
        points += f" {t} {b} {t + p.step_edge_s} {a}"
    # Vsense_load ties load to out with zero voltage drop.
    return f"V_icmd i_cmd 0 PWL({points})\nBload load 0 I=V(i_cmd)*tanh(V(out)/0.2)"


def _render(p: BuckSimParams) -> SimNetlistBundle:
    def template(name):
        return Template((_TEMPLATES / f"buck_{name}.cir").read_text(encoding="ascii"))

    ideal = p.model_fidelity == "ideal"
    values = p.model_dump()
    feed = f"Rfeed vin vin_bus {p.r_feed_ohm}"
    if ideal:
        feed = f"Lloop vin feed {p.l_sw_par_h}\nRfeed feed vin_bus {p.r_feed_ohm}"
    bridge = template(p.model_fidelity).substitute(
        values, vth_v=p.vdrive_v / 2, lpkg_h=p.l_sw_par_h / 2
    )
    text = template("core").substitute(
        values,
        supply=p.vin_v if p.input_ramp_s is None else f"PWL(0 0 {p.input_ramp_s} {p.vin_v})",
        drive=_drive(p),
        feed=feed,
        bridge=bridge,
        load=_load(p),
        extra_save=" V(i_cmd)" if p.mode == "load_step" else "",
    )
    losses = [
        "feed resistance",
        "hot channel conduction",
        "winding DCR",
        "capacitor ESR",
        "body diode conduction",
        "CDS commutation",
        "RC snubber",
    ]
    return SimNetlistBundle(
        netlist_text=text,
        params_snapshot=p,
        included_losses=["numerical resistance floors and leakage"] if ideal else losses,
        excluded_losses=[
            "external gate drive power",
            "magnetic core loss",
            "reverse recovery",
            "nonlinear switching and thermal effects",
            "controller power",
            "uncharacterized winding and PCB dielectric losses",
        ]
        + (losses if ideal else []),
        current_directions={
            "in": "source -> vin",
            "hs": "vin_bus -> sw",
            "ls": "sw -> ground",
            "l": "sw -> out",
            "cout": "out -> Cout",
            "load": "out -> load",
        },
    )


def _coupled_duty(design: BuckDesignResult, vin: float, load: float) -> float:
    """Use the report at rated load and the same balance equation elsewhere."""
    summary = design.operating_points
    if load == design.spec.iout_max_a:
        for point in summary.points:
            if point.vin_v == vin:
                return point.duty_loss
    duty, _ = _compute_lossy_duty(vin, design.spec.vout_v, load, summary.parasitics)
    return duty


def _build(
    design: Design,
    mode: Mode,
    fidelity: Fidelity,
    vin_v: float | None = None,
    iout_a: float | None = None,
    duty: float | None = None,
    *,
    synchronous_forced_pwm: bool | None = None,
    expected_stop_s: float | None = None,
    max_step_s: float | None = None,
    soft_start_s: float = 100e-6,
    step_start_s: float | None = None,
    step_interval_s: float | None = None,
    step_direction: Literal["up", "down", "both"] = "both",
    esl_in_h: float | None = None,
    esl_out_h: float | None = None,
    l_sw_par_h: float | None = None,
    dead_time_hl_s: float | None = None,
    dead_time_lh_s: float | None = None,
    **options,
) -> SimNetlistBundle:
    d = (
        design
        if isinstance(design, BuckDesignResult)
        else BuckDesignResult.model_validate_json(Path(design).read_bytes())
    )
    spec = d.spec
    a = spec.assumptions
    ideal = fidelity == "ideal"
    vin = spec.vin_nom_v if vin_v is None else vin_v
    load = spec.iout_max_a if iout_a is None else iout_a
    if not math.isfinite(vin) or not math.isfinite(load) or vin <= spec.vout_v or load < 0:
        raise ValueError("Expected finite Vin > Vout and nonnegative load current")
    if load == 0 and (ideal or mode != "steady"):
        raise ValueError("No-load operation requires the parasitic steady-state model")
    ind = d.inductor.selected
    cin, cout = d.input_capacitor, d.output_capacitor
    hs, ls = d.mosfets.high_side.selected, d.mosfets.low_side.selected
    rh, rl = d.losses.r_ds_on_hs_hot_ohm, d.losses.r_ds_on_ls_hot_ohm
    if ideal:
        duty = spec.vout_v / vin
        dcr = rh = rl = 1e-5
        options["r_feed_ohm"] = 1e-5
        synchronous_forced_pwm = True
        dead_time_lh_s = dead_time_hl_s = 0.0
        esl_in_h = esl_out_h = l_sw_par_h = 1e-12
    else:
        if duty is None:
            duty = _coupled_duty(d, vin, load)
        dcr = max(ind.dcr_ohm, 1e-9)
    f = spec.fsw_hz
    settle = estimate_settling_time_s(
        ind.inductance_h,
        cout.c_eff_total_f,
        dcr + min(rh, rl),
        f,
        None if mode == "load_step" or load == 0 else spec.vout_v / load,
    )
    step_start = settle + 30 / f if step_start_s is None else step_start_s
    interval = (
        max(1.5 * spec.load_step_recovery_max_s, 60 / f)
        if step_interval_s is None
        else step_interval_s
    )
    stop = settle + 30 / f
    if mode == "load_step":
        stop = step_start + interval * (2 if step_direction == "both" else 1)
    elif mode in ("soft_start", "hard_start"):
        if mode == "hard_start":
            # Same carrier and comparator, full duty command before the first HS pulse.
            soft_start_s = min(1e-9, (1 - duty) / (4 * f))
        stop += soft_start_s
    if expected_stop_s is not None:
        stop = expected_stop_s
    # Always integrate from DC. Save the last 30 periods for steady measurements.
    start = 0.0
    if mode == "steady":
        start = max(0.0, stop - 30 / f)
    elif mode == "load_step":
        start = max(0.0, step_start - 30 / f)
    if max_step_s is None:
        max_step_s = 1 / f / (1000 if mode in ("soft_start", "hard_start") else 200)
    p = BuckSimParams(
        model_fidelity=fidelity,
        mode=mode,
        vin_v=vin,
        vout_v=spec.vout_v,
        iout_a=load,
        fsw_hz=f,
        duty=duty,
        synchronous_forced_pwm=a.synchronous_forced_pwm
        if synchronous_forced_pwm is None
        else synchronous_forced_pwm,
        vdrive_v=a.vdrive_v,
        dead_time_hl_s=a.dead_time_hl_s if dead_time_hl_s is None else dead_time_hl_s,
        dead_time_lh_s=a.dead_time_lh_s if dead_time_lh_s is None else dead_time_lh_s,
        inductance_h=ind.inductance_h,
        dcr_ohm=dcr,
        cin_f=cin.c_eff_total_at_vin_max_f,
        cout_f=cout.c_eff_total_f,
        esr_in_ohm=1e-6 if ideal else max(cin.esr_eff_total_ohm, 1e-9),
        esr_out_ohm=1e-6 if ideal else max(cout.esr_eff_total_ohm, 1e-9),
        esl_in_h=1e-9 / cin.n_parallel if esl_in_h is None else esl_in_h,
        esl_out_h=1e-9 / cout.n_parallel if esl_out_h is None else esl_out_h,
        ron_hs_ohm=rh,
        ron_ls_ohm=rl,
        qg_hs_c=hs.q_g_c,
        qg_ls_c=ls.q_g_c,
        vf_hs_v=hs.v_f_diode_v,
        vf_ls_v=ls.v_f_diode_v,
        l_sw_par_h=5e-9 if l_sw_par_h is None else l_sw_par_h,
        expected_stop_s=stop,
        save_start_s=start,
        max_step_s=max_step_s,
        soft_start_s=soft_start_s,
        step_start_s=step_start,
        step_interval_s=interval,
        step_direction=step_direction,
        step_low_a=spec.iout_step_low_a,
        step_high_a=spec.iout_step_high_a,
        step_edge_s=spec.load_step_edge_s,
        **options,
    )
    return _render(p)


def build_ideal_buck_netlist(
    design: Design, vin_v: float | None = None, iout_a: float | None = None, **options
) -> SimNetlistBundle:
    """L1 reference with ideal duty and positive numerical parasitics, for ngspice."""
    return _build(design, "steady", "ideal", vin_v, iout_a, **options)


def build_parasitic_buck_netlist(
    design: Design,
    vin_v: float | None = None,
    iout_a: float | None = None,
    duty: float | None = None,
    **options,
) -> SimNetlistBundle:
    """Use the selected power devices with a resistive Vout/Iout load.

    Set synchronous_forced_pwm=False to disable the LS channel. The default
    duty still uses the CCM equation so the open-loop DCM output may rise.
    """
    return _build(design, "steady", "parasitic", vin_v, iout_a, duty, **options)


def build_soft_start_netlist(design: Design, **options) -> SimNetlistBundle:
    """Ramp the commanded duty over soft_start_s and save the full startup."""
    return _build(design, "soft_start", "parasitic", **options)


def build_hard_start_netlist(design: Design, **options) -> SimNetlistBundle:
    """Apply the target duty on the very first cycle of the startup carrier."""
    return _build(design, "hard_start", "parasitic", **options)


def build_load_step_netlist(design: Design, **options) -> SimNetlistBundle:
    """Apply a PWL current command with step_direction up, down or both.

    The default duty is fixed at the rated-load setting. Use separate up/down
    runs when both edges require independently settled initial conditions.
    """
    return _build(design, "load_step", "parasitic", **options)
