"""Plant configuration constants.

Single source of truth for control thresholds, deadbands, setpoint ranges,
default tank geometry, default flow rates, and PLC control parameters.

This module contains *only* constants and frozen dataclasses; it never
performs computation. Other modules (PLC stage logic, runner) consume these
values to remain decoupled from each other's defaults.

Field names follow the convention ``<quantity>_<unit-suffix>`` (e.g. ``_m``,
``_m3``, ``_mm``, ``_m3s``) used throughout the simulator.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping


# ---------------------------------------------------------------------------
# Tank geometry — cross-sectional area, max height, initial volume per tank.
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class TankGeometry:
    area_m2: float
    height_max_m: float
    V_init_m3: float


TANK_GEOMETRY: Mapping[str, TankGeometry] = {
    "T1": TankGeometry(area_m2=1.5, height_max_m=1.0, V_init_m3=0.75),
    "T2": TankGeometry(area_m2=1.5, height_max_m=1.0, V_init_m3=0.675),
    "T3": TankGeometry(area_m2=1.8, height_max_m=1.2, V_init_m3=0.99),
}


# ---------------------------------------------------------------------------
# Inter-stage pipe volumes (engineering memo: pipe_volume / Q residence time)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PipeGeometry:
    V_pipe_m3: float


# Plausible pipe sizings: 50 L / 75 L / 100 L (small connecting headers).
PIPE_GEOMETRY: Mapping[str, PipeGeometry] = {
    "src_to_T1": PipeGeometry(V_pipe_m3=0.020),   # 20 L
    "T1_to_T2":  PipeGeometry(V_pipe_m3=0.050),   # 50 L
    "T2_to_T3":  PipeGeometry(V_pipe_m3=0.075),   # 75 L
    "T3_to_out": PipeGeometry(V_pipe_m3=0.020),   # 20 L
}


# ---------------------------------------------------------------------------
# Nominal flow rates (m³/s) when valves/pumps are at full open
# ---------------------------------------------------------------------------

# Pump rates are deliberately asymmetric so each tank oscillates between
# its hysteresis bounds rather than settling at a flat equilibrium:
#   • pump12 > pump23: T2 fills, eventually crosses peer_high → P101 closes,
#     T2 then drains, crosses peer_resume → P101 reopens. Cycle.
#   • pump23 < outlet: T3 drains while outlet is open, hits low → outlet
#     closes, T3 fills until high → outlet reopens. Cycle.
# Magnitude is kept O(8e-4 m³/s) to match the original simulator's data
# rate and keep pipe residence times physical.
NOMINAL_FLOW_M3S: Mapping[str, float] = {
    "inlet":  8.0e-4,    # source → T1 when MV101 open
    "pump12": 9.0e-4,    # T1 → T2 when P101 on  (faster than pump23 → T2 fills)
    "pump23": 6.0e-4,    # T2 → T3 when P201 on  (slower than pump12 → T2 drains when P101 off)
    "outlet": 8.0e-4,    # T3 → out when P301 + MV301
}


# ---------------------------------------------------------------------------
# Level thresholds (millimetres). Per-stage typed objects so a typo cannot
# create a missing key at runtime.
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class LevelThresholds:
    high_mm: float          # MV/pump close threshold
    low_mm: float           # MV/pump open threshold (pump resume)
    ll_mm: float            # safety low-low (force pump off)
    peer_high_mm: float     # downstream tank high → close upstream pump
    peer_resume_mm: float   # downstream tank back to safe → resume pump
    hysteresis_mm: float    # symmetric hysteresis around low_mm


STAGE1_THRESHOLDS = LevelThresholds(
    high_mm=800.0, low_mm=250.0, ll_mm=220.0,
    peer_high_mm=760.0, peer_resume_mm=700.0,
    hysteresis_mm=10.0,
)

STAGE2_THRESHOLDS = LevelThresholds(
    high_mm=800.0, low_mm=250.0, ll_mm=220.0,
    peer_high_mm=760.0, peer_resume_mm=700.0,
    hysteresis_mm=10.0,
)


@dataclass(frozen=True)
class Stage3Thresholds:
    low_mm: float           # below this, P301 + MV301 close
    high_mm: float          # above this, P301 + MV301 open
    hysteresis_mm: float


STAGE3_THRESHOLDS = Stage3Thresholds(
    low_mm=260.0, high_mm=750.0, hysteresis_mm=10.0,
)


# ---------------------------------------------------------------------------
# Setpoint ranges & deadbands
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SetpointRange:
    min: float
    max: float
    default: float


SP_PH201 = SetpointRange(min=0.0,  max=14.0, default=7.0)   # pH
SP_CL301 = SetpointRange(min=0.0,  max=5.0,  default=0.5)   # mg/L


@dataclass(frozen=True)
class Deadbands:
    pH: float = 0.10
    Cl_mgL: float = 0.15


DEADBANDS = Deadbands()


# ---------------------------------------------------------------------------
# Dosing parameters (used by HplusCSTR / FreeChlorineCSTR construction)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class DosingParams:
    # Stage 2 base dosing (NaOH or similar)
    n_dot_base_mol_s: float = 1.5e-5
    # Stage 3 free chlorine dosing (mg/s)
    m_dot_cl_mg_s: float = 3.0
    # Bulk Cl decay rate (1/s)
    k_b_cl_per_s: float = 9.0e-4


DOSING = DosingParams()


# ---------------------------------------------------------------------------
# HMI setpoint write configuration
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class HMISetpointWrite:
    base_value: float       # nominal value
    variance: float         # ± random jitter on each write


HMI_SETPOINT_WRITES: Mapping[str, HMISetpointWrite] = {
    "SP_PH201": HMISetpointWrite(base_value=7.0, variance=0.05),
    "SP_CL301": HMISetpointWrite(base_value=0.5, variance=0.05),
}


# ---------------------------------------------------------------------------
# Tick scheduling defaults. Duplicated from clock.make_default_clock so PLC
# code can refer to ``PLC_SCAN_TICKS`` etc. without importing Clock.
# ---------------------------------------------------------------------------

BASE_DT_S: float = 0.05
PLC_SCAN_TICKS: int = 20
HMI_OPS_POLL_TICKS: int = 20
HMI_ENG_POLL_TICKS: int = 40
SETPOINT_WRITE_TICKS: int = 1200
