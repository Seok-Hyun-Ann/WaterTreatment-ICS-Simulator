"""End-to-end runtime.

Wires together every core component into a single deterministic
single-process simulator:

    Clock
      ├── physics tick   (every tick)
      │     ├── Tank.step ×3        (V, h)
      │     ├── Pipe.step ×3        (transport tracers)
      │     ├── HplusCSTR.step      (Stage 2 [H⁺])
      │     ├── FreeChlorineCSTR.step (Stage 3 free Cl + HOCl/OCl⁻)
      │     ├── ActuatorRamp.step   (u_actual)
      │     └── SensorBank.step     (internal sensor state)
      │
      ├── plc_scan       (every 20 ticks)
      │     ├── SensorBank.sample → MeasuredState (per PLC)
      │     ├── Stage{1,2,3}PLC.scan → ActuatorCmd (merged)
      │     └── StateBuffer.set_actuator_cmd
      │
      └── hmi_ops / hmi_eng  (every 20 / 40 ticks)
            └── PLC tag image snapshot + HMIVisible

The runtime is a pure orchestrator — it owns no domain logic; every
update is delegated to the appropriate module. The runtime is responsible
only for *order*: physics first, then sample-and-hold, then PLC, then
actuator command refresh, then logging.

All randomness is funnelled through a single ``np.random.Generator``;
two runtimes constructed with the same seed produce byte-identical
``StateBuffer`` and CSV output.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Mapping, Optional

import numpy as np

from .actuator import ActuatorRamp
from .clock import Clock, make_default_clock
from .config import (
    DOSING,
    NOMINAL_FLOW_M3S,
    PIPE_GEOMETRY,
    SP_CL301,
    SP_PH201,
    TANK_GEOMETRY,
)
from .physics.chemistry import (
    BufferedHplusCSTR,
    FreeChlorineCSTR,
    FreeChlorineDemandCSTR,
    HplusCSTR,
)
from .physics.pipe import MultiTracerPipe, PureDelayPipe
from .physics.sensor import SensorBank
from .physics.tank import Tank
from .plc import Stage1PLC, Stage2PLC, Stage3PLC
from .schema import (
    ActuatorActual,
    ActuatorCmd,
    HMIVisible,
    MeasuredState,
    SensorInternalState,
    TrueState,
)
from .state import StateBuffer
from .units import alpha_hocl, ph_to_h


# ---------------------------------------------------------------------------
# Module constants
# ---------------------------------------------------------------------------

#: Coil names that an attacker can force via the runtime hook.
VALID_ACTUATORS: tuple[str, ...] = (
    "MV101", "P101", "P201", "MV201", "P301", "MV301", "MV302",
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _initial_actuator_cmd() -> ActuatorCmd:
    """Reasonable starting actuator commands so the plant does not stall.

    MV101, P101, P201 = ON: nominal water flow path.
    MV201 = OFF (will open when pH drifts below SP - deadband).
    P301, MV301 = OFF (T3 starts mid-fill; outlet starts when T3 high).
    MV302 = OFF (will open when AIT301 below SP - deadband).
    """
    return ActuatorCmd(
        scan_idx=0, sim_time_s=0.0,
        MV101=True, P101=True, P201=True, MV201=False,
        P301=False, MV301=False, MV302=False,
    )


def _build_initial_true_state() -> TrueState:
    g1, g2, g3 = TANK_GEOMETRY["T1"], TANK_GEOMETRY["T2"], TANK_GEOMETRY["T3"]
    pH0 = SP_PH201.default
    cf0 = SP_CL301.default
    h0 = ph_to_h(pH0)
    return TrueState(
        tick=0, sim_time_s=0.0,
        V1_m3=g1.V_init_m3, V2_m3=g2.V_init_m3, V3_m3=g3.V_init_m3,
        h1_m=g1.V_init_m3 / g1.area_m2,
        h2_m=g2.V_init_m3 / g2.area_m2,
        h3_m=g3.V_init_m3 / g3.area_m2,
        q_in_m3s=NOMINAL_FLOW_M3S["inlet"],
        q12_m3s=NOMINAL_FLOW_M3S["pump12"],
        q23_m3s=NOMINAL_FLOW_M3S["pump23"],
        qout_m3s=0.0,
        H_T2_molL=h0, pH_T2=pH0,
        Cf_T3_mgL=cf0,
        HOCl_T3_mgL=cf0 * alpha_hocl(h0),
        OCl_T3_mgL=cf0 * (1.0 - alpha_hocl(h0)),
    )


# ---------------------------------------------------------------------------
# WTNIDSRuntime
# ---------------------------------------------------------------------------

@dataclass
class WTNIDSRuntime:
    """Single-process simulator runtime.

    Construct with a seed for the RNG, optionally a custom :class:`Clock`,
    and call :meth:`step` once per tick. The runtime owns the
    :class:`StateBuffer` registry and exposes it via :attr:`buffer` so
    tests / loggers can read the latest committed state.
    """

    seed: int = 0
    clock: Clock = field(default_factory=make_default_clock)
    chemistry_tier: Literal["simple", "buffered"] = "simple"
    # Source-water chemistry (used as upstream tracer at the inlet pipe).
    # Defaults: alk + CT chosen so equilibrium pH == SP_PH201 (7.0).
    #   At pH=7, alk = 1.634 meq/L for CT = 2 mmol/L (drinking-water typical).
    # This keeps the buffered tier consistent with the controller setpoint
    # without the controller having to fight the source-water equilibrium.
    source_alk_eqL: float = 1.634e-3    # ~82 mg/L as CaCO3
    source_CT_molL: float = 2.0e-3      # 2 mmol/L total inorganic carbon
    source_demand_mgL: float = 0.5      # raw water Cl demand

    # Owned components (built in __post_init__). Type annotations use Object
    # for tier-dependent slots so dataclass + Literal play nicely.
    buffer: StateBuffer = field(init=False)
    _rng: np.random.Generator = field(init=False)
    _t1: Tank = field(init=False)
    _t2: Tank = field(init=False)
    _t3: Tank = field(init=False)
    _pipe12: object = field(init=False)   # PureDelayPipe or MultiTracerPipe
    _pipe23: object = field(init=False)
    _hplus: object = field(init=False)    # HplusCSTR or BufferedHplusCSTR
    _hplus_T3: object = field(init=False, default=None)  # buffered tier only
    _fcl: object = field(init=False)      # FreeChlorineCSTR or FreeChlorineDemandCSTR
    _ramp: ActuatorRamp = field(init=False)
    _sensors: SensorBank = field(init=False)
    _plc1: Stage1PLC = field(init=False)
    _plc2: Stage2PLC = field(init=False)
    _plc3: Stage3PLC = field(init=False)

    # Run-time settings
    setpoint_pH: float = field(default_factory=lambda: SP_PH201.default)
    setpoint_Cl_mgL: float = field(default_factory=lambda: SP_CL301.default)

    def __post_init__(self) -> None:
        self._rng = np.random.default_rng(self.seed)
        self.buffer = StateBuffer()

        # Attack-injected actuator overrides — applied AFTER PLC decision so
        # that an external attacker can hold a coil at a given value even
        # when the PLC's hysteresis logic would otherwise restore it.
        # Map: coil/pump name → forced int (0 or 1). Empty by default.
        self._actuator_force: dict[str, int] = {}

        # Tanks
        g1, g2, g3 = TANK_GEOMETRY["T1"], TANK_GEOMETRY["T2"], TANK_GEOMETRY["T3"]
        self._t1 = Tank(area_m2=g1.area_m2, height_max_m=g1.height_max_m, V_init_m3=g1.V_init_m3)
        self._t2 = Tank(area_m2=g2.area_m2, height_max_m=g2.height_max_m, V_init_m3=g2.V_init_m3)
        self._t3 = Tank(area_m2=g3.area_m2, height_max_m=g3.height_max_m, V_init_m3=g3.V_init_m3)

        # Pipes + chemistry — tier-dependent
        h0 = ph_to_h(self.setpoint_pH)
        if self.chemistry_tier == "simple":
            # 2-tracer pipes (H+ and free Cl)
            self._pipe12 = PureDelayPipe(
                V_pipe_m3=PIPE_GEOMETRY["T1_to_T2"].V_pipe_m3,
                c1_init=h0, c2_init=0.0,
            )
            self._pipe23 = PureDelayPipe(
                V_pipe_m3=PIPE_GEOMETRY["T2_to_T3"].V_pipe_m3,
                c1_init=h0, c2_init=0.0,
            )
            self._hplus = HplusCSTR(
                H_init_molL=h0,
                n_dot_base_mol_s=DOSING.n_dot_base_mol_s,
            )
            self._fcl = FreeChlorineCSTR(
                Cf_init_mgL=self.setpoint_Cl_mgL,
                m_dot_cl_mg_s=DOSING.m_dot_cl_mg_s,
                k_b_per_s=DOSING.k_b_cl_per_s,
            )
        elif self.chemistry_tier == "buffered":
            # 5-tracer pipes:
            #   t0 = [H+] (mol/L)        — only used for diagnostic transport
            #   t1 = free Cl (mg/L)
            #   t2 = alkalinity (eq/L)
            #   t3 = total carbonate (mol/L)
            #   t4 = chlorine demand (mg/L)
            tracer_inits = (h0, 0.0, self.source_alk_eqL,
                             self.source_CT_molL, self.source_demand_mgL)
            self._pipe12 = MultiTracerPipe(
                V_pipe_m3=PIPE_GEOMETRY["T1_to_T2"].V_pipe_m3,
                tracer_inits=tracer_inits,
            )
            self._pipe23 = MultiTracerPipe(
                V_pipe_m3=PIPE_GEOMETRY["T2_to_T3"].V_pipe_m3,
                tracer_inits=tracer_inits,
            )
            self._hplus = BufferedHplusCSTR(
                alk_init_eqL=self.source_alk_eqL,
                CT_init_molL=self.source_CT_molL,
                n_dot_base_mol_s=DOSING.n_dot_base_mol_s,
            )
            # Stage 3 has its own buffered chemistry: tracks alk + CT
            # transported from Stage 2 (no base dosing in Stage 3, so
            # n_dot_base_mol_s = 0). The carbonate equilibrium each step
            # gives the *local* [H+] used by the chlorine partition.
            self._hplus_T3 = BufferedHplusCSTR(
                alk_init_eqL=self.source_alk_eqL,
                CT_init_molL=self.source_CT_molL,
                n_dot_base_mol_s=0.0,
            )
            self._fcl = FreeChlorineDemandCSTR(
                Cf_init_mgL=self.setpoint_Cl_mgL,
                D_init_mgL=self.source_demand_mgL,
                m_dot_cl_mg_s=DOSING.m_dot_cl_mg_s,
                k_b_per_s=DOSING.k_b_cl_per_s,
            )
        else:
            raise ValueError(
                f"chemistry_tier must be 'simple' or 'buffered', "
                f"got {self.chemistry_tier!r}"
            )

        # Actuator + sensor
        self._ramp = ActuatorRamp()
        self._sensors = SensorBank(
            rng=self._rng,
            init_values={
                "LIT101": (g1.V_init_m3 / g1.area_m2) * 1000.0,
                "LIT201": (g2.V_init_m3 / g2.area_m2) * 1000.0,
                "LIT301": (g3.V_init_m3 / g3.area_m2) * 1000.0,
                "FIT101": NOMINAL_FLOW_M3S["inlet"] * 3600.0,
                "FIT201": NOMINAL_FLOW_M3S["pump12"] * 3600.0,
                "FIT301": 0.0,
                "AIT201": self.setpoint_pH,
                "AIT301": self.setpoint_Cl_mgL,
            },
        )

        # PLCs
        self._plc1 = Stage1PLC()
        self._plc2 = Stage2PLC()
        self._plc3 = Stage3PLC()

        # Seed the buffer
        self.buffer.set_true_state(_build_initial_true_state())
        cmd0 = _initial_actuator_cmd()
        self.buffer.set_actuator_cmd(cmd0)
        self.buffer.set_actuator_actual(ActuatorActual(
            tick=0, sim_time_s=0.0,
            MV101=1.0 if cmd0.MV101 else 0.0,
            P101=1.0 if cmd0.P101 else 0.0,
            P201=1.0 if cmd0.P201 else 0.0,
            MV201=0.0, P301=0.0, MV301=0.0, MV302=0.0,
        ))

    # ------------------------------------------------------------------
    # One-tick step
    # ------------------------------------------------------------------

    def step(self, tick: int) -> None:
        """Advance the entire simulator by exactly one tick."""
        if not isinstance(tick, int) or tick < 0:
            raise ValueError(f"tick must be a non-negative int, got {tick!r}")

        dt = self.clock.base_dt_s
        sim_time = self.clock.sim_time(tick)
        events = self.clock.events_at(tick)

        # ---- 1) Physics tick (every tick) -----------------------------
        if "physics" in events:
            self._step_physics(tick, dt, sim_time)

        # ---- 2) PLC scans ---------------------------------------------
        scan_events = [e for e in events if e.endswith("_scan")]
        if scan_events:
            self._do_plc_scans(tick, sim_time, scan_events)

        # ---- 3) HMI polls ---------------------------------------------
        if "hmi_ops" in events:
            self._do_hmi_poll(tick, sim_time, role="ops")
        if "hmi_eng" in events:
            self._do_hmi_poll(tick, sim_time, role="eng")

    # ------------------------------------------------------------------
    # Physics tick
    # ------------------------------------------------------------------

    def _step_physics(self, tick: int, dt: float, sim_time: float) -> None:
        # 1a) Actuator ramp using the latest commanded values
        cmd = self.buffer.get_actuator_cmd()
        actual = self._ramp.step(tick=tick, dt_s=dt, cmd=cmd)
        self.buffer.set_actuator_actual(actual)

        # 1b) Compute flows from actuator actuals (ramp fraction × nominal)
        q_in   = NOMINAL_FLOW_M3S["inlet"]  * actual.MV101 if self._t1.V_m3 < self._t1.V_max_m3 else 0.0
        q12_cmd = NOMINAL_FLOW_M3S["pump12"] * actual.P101 if (self._t1.V_m3 > 0 and self._t2.V_m3 < self._t2.V_max_m3) else 0.0
        q23_cmd = NOMINAL_FLOW_M3S["pump23"] * actual.P201 if (self._t2.V_m3 > 0 and self._t3.V_m3 < self._t3.V_max_m3) else 0.0
        qout_cmd = NOMINAL_FLOW_M3S["outlet"] * (actual.P301 * actual.MV301) if self._t3.V_m3 > 0 else 0.0

        # 1c) Tank steps (each tank uses the *clipped* outflow for true mass balance)
        prev_state = self.buffer.get_true_state()
        ts1 = self._t1.step(dt_s=dt, q_in_m3s=q_in,        q_out_m3s=q12_cmd)
        q12 = ts1.q_out_clipped_m3s
        ts2 = self._t2.step(dt_s=dt, q_in_m3s=q12,         q_out_m3s=q23_cmd)
        q23 = ts2.q_out_clipped_m3s
        ts3 = self._t3.step(dt_s=dt, q_in_m3s=q23,         q_out_m3s=qout_cmd)
        qout = ts3.q_out_clipped_m3s

        # 1d–e) Pipes + Chemistry — tier-dependent
        if self.chemistry_tier == "simple":
            # 2-tracer pipe carries [H+] and Cf
            h_prev = self._hplus.H_molL
            pipe12_step = self._pipe12.step(
                dt_s=dt, q_in_m3s=q12,
                c1_in=ph_to_h(self.setpoint_pH),
                c2_in=0.0,
            )
            pipe23_step = self._pipe23.step(
                dt_s=dt, q_in_m3s=q23,
                c1_in=h_prev, c2_in=0.0,
            )
            h_step = self._hplus.step(
                dt_s=dt, V_m3=max(self._t2.V_m3, 1e-6), Q_in_m3s=q12,
                H_in_molL=pipe12_step.c1_out, u_base=actual.MV201,
            )
            cl_step = self._fcl.step(
                dt_s=dt, V_m3=max(self._t3.V_m3, 1e-6), Q_in_m3s=q23,
                Cf_in_mgL=pipe23_step.c2_out, u_cl=actual.MV302,
                H_local_molL=pipe23_step.c1_out,
            )
            new_true = TrueState(
                tick=tick, sim_time_s=sim_time,
                V1_m3=ts1.V_m3, V2_m3=ts2.V_m3, V3_m3=ts3.V_m3,
                h1_m=ts1.h_m, h2_m=ts2.h_m, h3_m=ts3.h_m,
                q_in_m3s=q_in, q12_m3s=q12, q23_m3s=q23, qout_m3s=qout,
                H_T2_molL=h_step.H_molL, pH_T2=h_step.pH,
                Cf_T3_mgL=cl_step.Cf_mgL,
                HOCl_T3_mgL=cl_step.HOCl_mgL,
                OCl_T3_mgL=cl_step.OCl_mgL,
            )
        else:  # buffered
            # 5-tracer pipe (H+, Cf, alk, CT, D)
            h_prev = self._hplus.H_molL
            cf_prev = self._fcl.Cf_mgL
            alk_prev = self._hplus.alk_eqL
            CT_prev = self._hplus.CT_molL
            d_prev = self._fcl.D_mgL
            # Pipe 12 (source → T2): source water tracers
            pipe12_step = self._pipe12.step(
                dt_s=dt, q_in_m3s=q12,
                tracers_in=(
                    ph_to_h(self.setpoint_pH),
                    0.0,
                    self.source_alk_eqL,
                    self.source_CT_molL,
                    self.source_demand_mgL,
                ),
            )
            # Pipe 23 (T2 → T3): current Stage 2 chemistry as tracer
            pipe23_step = self._pipe23.step(
                dt_s=dt, q_in_m3s=q23,
                tracers_in=(h_prev, cf_prev, alk_prev, CT_prev, d_prev),
            )
            # Chemistry steps
            (h12, cf12, alk12, ct12, d12) = pipe12_step.tracers
            h_step = self._hplus.step(
                dt_s=dt, V_m3=max(self._t2.V_m3, 1e-6), Q_in_m3s=q12,
                alk_in_eqL=alk12, CT_in_molL=ct12, u_base=actual.MV201,
            )
            (h23, cf23, alk23, ct23, d23) = pipe23_step.tracers
            # Stage 3 buffered chemistry: advect alk + CT into T3, derive
            # local [H+] from carbonate equilibrium. No base dose.
            h3_step = self._hplus_T3.step(
                dt_s=dt, V_m3=max(self._t3.V_m3, 1e-6), Q_in_m3s=q23,
                alk_in_eqL=alk23, CT_in_molL=ct23, u_base=0.0,
            )
            cl_step = self._fcl.step(
                dt_s=dt, V_m3=max(self._t3.V_m3, 1e-6), Q_in_m3s=q23,
                Cf_in_mgL=cf23, D_in_mgL=d23, u_cl=actual.MV302,
                H_local_molL=h3_step.H_molL,   # ← Stage 3's own [H+]
            )
            new_true = TrueState(
                tick=tick, sim_time_s=sim_time,
                V1_m3=ts1.V_m3, V2_m3=ts2.V_m3, V3_m3=ts3.V_m3,
                h1_m=ts1.h_m, h2_m=ts2.h_m, h3_m=ts3.h_m,
                q_in_m3s=q_in, q12_m3s=q12, q23_m3s=q23, qout_m3s=qout,
                H_T2_molL=h_step.H_molL, pH_T2=h_step.pH,
                Cf_T3_mgL=cl_step.Cf_mgL,
                HOCl_T3_mgL=cl_step.HOCl_mgL,
                OCl_T3_mgL=cl_step.OCl_mgL,
                Alk_T2_eqL=h_step.alk_eqL,
                CT_T2_molL=h_step.CT_molL,
                D_T3_mgL=cl_step.D_mgL,
                H_T3_molL=h3_step.H_molL,   # Stage 3 own [H+]
            )
        self.buffer.set_true_state(new_true)

        sensor_internal = self._sensors.step(tick=tick, dt_s=dt, true_state=new_true)
        self.buffer.set_sensor_internal(sensor_internal)

    # ------------------------------------------------------------------
    # PLC scan
    # ------------------------------------------------------------------

    def _do_plc_scans(self, tick: int, sim_time: float, scan_events) -> None:
        # Single sample-and-hold: all three PLCs read the same MeasuredState
        scan_idx = tick // 20  # PLC scan period is 20 ticks (1 s)
        internal = self.buffer.get_sensor_internal()
        meas = self._sensors.sample(tick=tick, scan_idx=scan_idx, internal=internal)

        for plc_id in ("plc1", "plc2", "plc3"):
            self.buffer.set_measured(plc_id, meas)

        prior_cmd = self.buffer.get_actuator_cmd()

        # Each PLC produces a full ActuatorCmd (it preserves coils it doesn't
        # own via PLCScanContext.commit(prior=...)). We merge them by taking
        # the owned coils from each.
        cmd1 = self._plc1.scan(scan_idx=scan_idx, sim_time_s=sim_time, measured=meas, prior_cmd=prior_cmd)
        cmd2 = self._plc2.scan(scan_idx=scan_idx, sim_time_s=sim_time, measured=meas, prior_cmd=prior_cmd, setpoint_pH=self.setpoint_pH)
        cmd3 = self._plc3.scan(scan_idx=scan_idx, sim_time_s=sim_time, measured=meas, prior_cmd=prior_cmd, setpoint_Cl_mgL=self.setpoint_Cl_mgL)

        merged = ActuatorCmd(
            scan_idx=scan_idx, sim_time_s=sim_time,
            MV101=cmd1.MV101, P101=cmd1.P101,
            P201=cmd2.P201, MV201=cmd2.MV201,
            P301=cmd3.P301, MV301=cmd3.MV301, MV302=cmd3.MV302,
        )
        # Apply attacker-injected actuator overrides AFTER PLC decision —
        # this is what makes an external "force coil" attack actually take
        # effect on the process even though PLC hysteresis would normally
        # restore the coil on the next scan.
        if self._actuator_force:
            merged = self._apply_actuator_force(merged)
        self.buffer.set_actuator_cmd(merged)

        # Publish the PLC tag image (what HMI would see on the network)
        for plc_id in ("plc1", "plc2", "plc3"):
            self.buffer.set_plc_tag_image(plc_id, self._plc_tag_image(meas, merged, plc_id))

    def _plc_tag_image(
        self,
        meas: MeasuredState,
        cmd: ActuatorCmd,
        plc_id: str,
    ) -> Mapping[str, float]:
        """Project the per-PLC subset of (sensor, coil) values into a flat dict."""
        if plc_id == "plc1":
            return {
                "LIT101": meas.LIT101_meas,
                "FIT101": meas.FIT101_meas,
                "MV101": float(cmd.MV101),
                "P101":  float(cmd.P101),
            }
        if plc_id == "plc2":
            return {
                "LIT201": meas.LIT201_meas,
                "AIT201": meas.AIT201_meas,
                "FIT201": meas.FIT201_meas,
                "P201":   float(cmd.P201),
                "MV201":  float(cmd.MV201),
                "SP_PH201": self.setpoint_pH,
            }
        if plc_id == "plc3":
            return {
                "LIT301": meas.LIT301_meas,
                "AIT301": meas.AIT301_meas,
                "FIT301": meas.FIT301_meas,
                "P301":   float(cmd.P301),
                "MV301":  float(cmd.MV301),
                "MV302":  float(cmd.MV302),
                "SP_CL301": self.setpoint_Cl_mgL,
            }
        raise KeyError(plc_id)

    # ------------------------------------------------------------------
    # HMI poll
    # ------------------------------------------------------------------

    def _do_hmi_poll(self, tick: int, sim_time: float, *, role: str) -> None:
        # poll_idx = tick // poll_period_ticks
        period = 20 if role == "ops" else 40
        poll_idx = tick // period
        view = HMIVisible(
            poll_idx=poll_idx,
            sim_time_s=sim_time,
            role=role,
            last_PLC1_image=self.buffer.get_plc_tag_image("plc1") if self._has_image("plc1") else {},
            last_PLC2_image=self.buffer.get_plc_tag_image("plc2") if self._has_image("plc2") else {},
            last_PLC3_image=self.buffer.get_plc_tag_image("plc3") if self._has_image("plc3") else {},
        )
        self.buffer.set_hmi_visible(role, view)

    def _has_image(self, plc_id: str) -> bool:
        try:
            self.buffer.get_plc_tag_image(plc_id)
            return True
        except RuntimeError:
            return False

    # ------------------------------------------------------------------
    # Convenience: bulk run
    # ------------------------------------------------------------------

    def run(self, n_ticks: int, *, start_tick: int = 0) -> None:
        if not isinstance(n_ticks, int) or n_ticks < 0:
            raise ValueError(f"n_ticks must be non-negative int, got {n_ticks!r}")
        if not isinstance(start_tick, int) or start_tick < 0:
            raise ValueError(f"start_tick must be non-negative int, got {start_tick!r}")
        for k in range(start_tick, start_tick + n_ticks):
            self.step(k)

    # ------------------------------------------------------------------
    # Attack injection hooks
    #
    #   set_sensor_bias / clear_sensor_bias        — sensor reading spoof
    #                                                  (ATT&CK T0856)
    #   set_actuator_force / clear_actuator_force  — coil override
    #                                                  (ATT&CK T0855, T0806)
    #   setpoint_pH / setpoint_Cl_mgL              — direct setpoint change
    #                                                  (ATT&CK T0836)
    #
    # The sensor bias is applied at sampling time; the actuator force is
    # applied right after the PLC scan so that PLC hysteresis cannot
    # restore the coil on the next scan.
    # ------------------------------------------------------------------

    def set_sensor_bias(self, sensor: str, bias: float) -> None:
        """Inject a sensor bias at sample time. Persists until cleared."""
        self._sensors.set_bias(sensor, bias)

    def clear_sensor_bias(self) -> None:
        self._sensors.clear_bias()

    def set_actuator_force(self, name: str, value: int) -> None:
        """Hold an actuator coil at ``value`` (0/1) regardless of PLC scan.

        The override is applied AFTER PLC decision in :meth:`_do_plc_scans`,
        so the PLC's hysteresis cannot restore the coil — the process truly
        sees the attacker-forced value. ``value`` is coerced to {0,1}.
        """
        if name not in VALID_ACTUATORS:
            raise ValueError(f"unknown actuator {name!r}; "
                             f"valid: {VALID_ACTUATORS}")
        v = 1 if int(value) != 0 else 0
        self._actuator_force[name] = v

    def clear_actuator_force(self, name: str) -> None:
        self._actuator_force.pop(name, None)

    def clear_all_actuator_forces(self) -> None:
        self._actuator_force.clear()

    @property
    def active_actuator_forces(self) -> dict[str, int]:
        """Read-only snapshot of currently forced actuator coils."""
        return dict(self._actuator_force)

    def _apply_actuator_force(self, cmd: ActuatorCmd) -> ActuatorCmd:
        """Return cmd with attacker-forced coils overriding PLC decisions.

        Forced values are coerced to ``bool`` to match :class:`ActuatorCmd`'s
        field type — dict storage uses int (0/1) for compactness.
        """
        if not self._actuator_force:
            return cmd
        f = self._actuator_force

        def _pick(name: str, fallback: bool) -> bool:
            return bool(f[name]) if name in f else fallback

        return ActuatorCmd(
            scan_idx=cmd.scan_idx, sim_time_s=cmd.sim_time_s,
            MV101=_pick("MV101", cmd.MV101),
            P101 =_pick("P101",  cmd.P101),
            P201 =_pick("P201",  cmd.P201),
            MV201=_pick("MV201", cmd.MV201),
            P301 =_pick("P301",  cmd.P301),
            MV301=_pick("MV301", cmd.MV301),
            MV302=_pick("MV302", cmd.MV302),
        )
