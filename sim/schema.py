"""State container types and CSV column orderings.

Single source of truth for every field name in the simulator. All other
modules consume these dataclasses; no string literals for field names
should appear elsewhere in `sim/`.

State separation (six layers):

    TrueState              ← physics ground truth, every physics tick
    SensorInternalState    ← sensor 1st-order response, every physics tick
    MeasuredState          ← scan-aligned sample, PLC scan tick only
    ActuatorCmd            ← PLC output image, PLC scan tick only
    ActuatorActual         ← post-ramp actual position, every physics tick
    HMIVisible             ← what HMI sees at poll, HMI poll tick only

Units suffix in field names (no exceptions):
    _m, _m3, _m3s, _s, _molL, _mgL, _pH

This module declares only the field layout. Optional fields (alkalinity,
Cl demand, etc.) are populated when the buffered chemistry tier is active.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, Optional


# ---------------------------------------------------------------------------
# Ground-truth physics state
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class TrueState:
    """Ground-truth physical state at one physics tick.

    Set exclusively by the physics layer. Never observed by PLC or HMI;
    visible only to logger and validation tests.
    """
    tick: int
    sim_time_s: float

    # --- Hydraulic (3 tanks + 3 inter-stage flows + outlet) ---
    V1_m3: float
    V2_m3: float
    V3_m3: float
    h1_m: float
    h2_m: float
    h3_m: float
    q_in_m3s: float          # source -> Stage 1
    q12_m3s: float           # Stage 1 -> Stage 2
    q23_m3s: float           # Stage 2 -> Stage 3
    qout_m3s: float          # Stage 3 -> outlet

    # --- Stage 2 chemistry: [H⁺] is the primary state, pH is derived ---
    H_T2_molL: float         # ground truth [H⁺] in mol/L
    pH_T2: float             # derived: -log10(H_T2_molL)

    # --- Stage 3 chemistry: free chlorine + HOCl/OCl⁻ partition ---
    Cf_T3_mgL: float         # free chlorine total (HOCl + OCl⁻) in mg/L
    HOCl_T3_mgL: float       # derived from Ka and [H⁺]_T3
    OCl_T3_mgL: float        # derived = Cf - HOCl

    # --- Optional fields populated only when the buffered tier is active ---
    Alk_T2_eqL: Optional[float] = None    # alkalinity buffer
    CT_T2_molL: Optional[float] = None    # total carbonate
    D_T3_mgL: Optional[float] = None      # chlorine demand state
    H_T3_molL: Optional[float] = None     # Stage 3 [H⁺] if tracked separately
    temperature_C: Optional[float] = None # optional temperature


# ---------------------------------------------------------------------------
# Sensor internal state (between samples) and sampled measurement
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SensorInternalState:
    """Continuous-time 1st-order sensor responses.

    Updated every physics tick. Held internally; PLC sees only the
    sample-and-held value at scan tick (see MeasuredState).
    """
    tick: int
    LIT101_internal_mm: float
    LIT201_internal_mm: float
    LIT301_internal_mm: float
    AIT201_internal_pH: float
    AIT301_internal_mgL: float
    FIT101_internal_m3h: float
    FIT201_internal_m3h: float
    FIT301_internal_m3h: float
    bias: Mapping[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class MeasuredState:
    """Sample-and-held values at PLC scan tick — input image content."""
    scan_idx: int
    sim_time_s: float
    LIT101_meas: float       # mm
    FIT101_meas: float       # m³/h
    LIT201_meas: float       # mm
    AIT201_meas: float       # pH
    FIT201_meas: float       # m³/h
    LIT301_meas: float       # mm
    AIT301_meas: float       # mg/L
    FIT301_meas: float       # m³/h


# ---------------------------------------------------------------------------
# Actuator commanded vs actual
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ActuatorCmd:
    """Commanded actuator state (PLC output image).

    Updated only at PLC scan tick. Each field is a discrete on/off command
    as written by PLC control logic.
    """
    scan_idx: int
    sim_time_s: float
    MV101: bool
    P101: bool
    P201: bool
    MV201: bool
    P301: bool
    MV301: bool
    MV302: bool


@dataclass(frozen=True)
class ActuatorActual:
    """Real actuator position after ramp dynamics.

    Continuous fraction in [0.0, 1.0]; updated every physics tick.
    Driven by the 1st-order ramp toward the latest ActuatorCmd
    (see :mod:`sim.actuator`).
    """
    tick: int
    sim_time_s: float
    MV101: float
    P101: float
    P201: float
    MV201: float
    P301: float
    MV301: float
    MV302: float


# ---------------------------------------------------------------------------
# HMI visibility
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class HMIVisible:
    """What an HMI sees at one poll tick.

    OPS HMI polls all PLCs; ENG HMI polls a subset. The visible image lags
    the PLC's tag image by network latency in the Docker integration layer.
    """
    poll_idx: int
    sim_time_s: float
    role: str                # "ops" or "eng"
    last_PLC1_image: Mapping[str, float] = field(default_factory=dict)
    last_PLC2_image: Mapping[str, float] = field(default_factory=dict)
    last_PLC3_image: Mapping[str, float] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Label rows — extend the simple binary label with operational context
# ---------------------------------------------------------------------------

ATTACK_TYPES = (
    "bias", "stuck_on", "stuck_off", "replay", "delay", "leak",
    "modify_parameter", "unauthorized_cmd", "brute_force_io",
    "register_scan", "dos_flood", "arp_mitm",
)

ATTACK_TARGETS = (
    "sensor", "actuator", "plc_tag", "hmi_write", "pipe", "network",
)

PROCESS_ANOMALIES = (
    "overflow_risk", "underflow_risk", "pH_out_of_band",
    "low_residual", "ct_shortfall",
)

MODES = ("normal", "attack", "fault_sim", "startup", "shutdown")


@dataclass(frozen=True)
class LabelRow:
    """Per-tick label entry. Captures both attack metadata and process impact."""
    tick: int
    sim_time_s: float
    mode: str = "normal"
    attack_active: bool = False
    attack_type: str = ""
    attack_target: str = ""
    attack_stage: int = 0          # 0 = none, 1/2/3 = stage
    process_anomaly: str = ""
    impact_severity: int = 0       # 0..3
    safety_limit_violation: bool = False
    root_cause: str = ""
    observable_on_network: bool = False
    observable_on_process: bool = False


# ---------------------------------------------------------------------------
# CSV column orderings — single source of truth for logger
# ---------------------------------------------------------------------------

CSV_COLUMNS_TIME_KEYS = [
    "t_sim_s", "tick", "scan_idx", "hmi_poll_idx",
]

CSV_COLUMNS_TRUE_STATE = [
    "V1_m3", "V2_m3", "V3_m3",
    "h1_m", "h2_m", "h3_m",
    "q_in_m3s", "q12_m3s", "q23_m3s", "qout_m3s",
    "H_T2_molL", "pH_T2",
    "Cf_T3_mgL", "HOCl_T3_mgL", "OCl_T3_mgL",
]

CSV_COLUMNS_MEASURED = [
    "LIT101_meas", "FIT101_meas",
    "LIT201_meas", "AIT201_meas", "FIT201_meas",
    "LIT301_meas", "AIT301_meas", "FIT301_meas",
]

CSV_COLUMNS_ACTUATOR = [
    "MV101_cmd", "MV101_act",
    "P101_cmd", "P101_act",
    "P201_cmd", "P201_act",
    "MV201_cmd", "MV201_act",
    "P301_cmd", "P301_act",
    "MV301_cmd", "MV301_act",
    "MV302_cmd", "MV302_act",
]

CSV_COLUMNS_LABEL = [
    "mode", "attack_active", "attack_type", "attack_target",
    "attack_stage", "process_anomaly", "impact_severity",
    "safety_limit_violation", "root_cause",
    "observable_on_network", "observable_on_process",
]

# Convenience: the full CSV header order used by the default logger.
CSV_COLUMNS_FULL = (
    CSV_COLUMNS_TIME_KEYS
    + CSV_COLUMNS_TRUE_STATE
    + CSV_COLUMNS_MEASURED
    + CSV_COLUMNS_ACTUATOR
    + CSV_COLUMNS_LABEL
)
