"""Unit standardization and IO conversion.

Internal SI is the only convention used inside ``sim/``:

    Quantity            Internal unit    Field-name suffix
    ─────────────────   ──────────────   ──────────────────
    Length              metre   (m)      _m
    Volume              m³               _m3
    Volumetric flow     m³/s             _m3s
    Time                second  (s)      _s
    Concentration H⁺    mol/L            _molL
    Free chlorine       mg/L             _mgL
    Mass                kg               _kg
    Acidity             unitless         _pH

Conversion to and from external units happens **only** at IO boundaries:
  - logging (CSV display in mm / m³h),
  - HMI presentation (mm / m³h),
  - Modbus integer scaling (raw register value).

This module is a single source of truth for those conversions.

All helpers are pure functions. No globals are mutated, no randomness, no
wall-clock. Every helper validates its inputs and raises ValueError on
nonsense values.
"""
from __future__ import annotations

import math
from typing import Final


# ---------------------------------------------------------------------------
# Numerical guards (chemistry can blow up near boundaries; these caps are
# the first line of defence — physics modules use them too)
# ---------------------------------------------------------------------------

EPS_H_MOLL: Final[float] = 1e-14    # smallest representable [H⁺]
H_MAX_MOLL: Final[float] = 1.0      # pH = 0 cap
PH_MIN: Final[float] = 0.0
PH_MAX: Final[float] = 14.0
CL_MIN_MGL: Final[float] = 0.0
CL_MAX_MGL: Final[float] = 10.0     # generous internal cap; physical guideline ≈ 5

# ---------------------------------------------------------------------------
# Length / volume / flow conversions
# ---------------------------------------------------------------------------

M_TO_MM: Final[float] = 1000.0
MM_TO_M: Final[float] = 1.0 / M_TO_MM

S_TO_HR: Final[float] = 1.0 / 3600.0
HR_TO_S: Final[float] = 3600.0

M3S_TO_M3H: Final[float] = HR_TO_S            # m³/s × 3600 = m³/h
M3H_TO_M3S: Final[float] = S_TO_HR            # m³/h × (1/3600) = m³/s


def m_to_mm(x_m: float) -> float:
    """Convert metres to millimetres."""
    if not _finite(x_m):
        raise ValueError(f"x_m must be finite, got {x_m!r}")
    return x_m * M_TO_MM


def mm_to_m(x_mm: float) -> float:
    """Convert millimetres to metres."""
    if not _finite(x_mm):
        raise ValueError(f"x_mm must be finite, got {x_mm!r}")
    return x_mm * MM_TO_M


def m3s_to_m3h(q_m3s: float) -> float:
    """Convert m³/s to m³/h."""
    if not _finite(q_m3s):
        raise ValueError(f"q_m3s must be finite, got {q_m3s!r}")
    return q_m3s * M3S_TO_M3H


def m3h_to_m3s(q_m3h: float) -> float:
    """Convert m³/h to m³/s."""
    if not _finite(q_m3h):
        raise ValueError(f"q_m3h must be finite, got {q_m3h!r}")
    return q_m3h * M3H_TO_M3S


# ---------------------------------------------------------------------------
# pH / [H⁺] (logarithmic scale)
# ---------------------------------------------------------------------------

def ph_to_h(pH: float) -> float:
    """Convert pH to [H⁺] in mol/L. Clamped to [EPS_H_MOLL, H_MAX_MOLL]."""
    if not _finite(pH):
        raise ValueError(f"pH must be finite, got {pH!r}")
    if pH < PH_MIN or pH > PH_MAX:
        raise ValueError(f"pH {pH} out of range [{PH_MIN}, {PH_MAX}]")
    h = 10.0 ** (-pH)
    return clamp_h(h)


def h_to_ph(h_molL: float) -> float:
    """Convert [H⁺] in mol/L to pH. Input clamped to avoid log(0)."""
    if not _finite(h_molL):
        raise ValueError(f"h_molL must be finite, got {h_molL!r}")
    if h_molL <= 0:
        raise ValueError(f"h_molL must be > 0, got {h_molL}")
    h = clamp_h(h_molL)
    return clamp_ph(-math.log10(h))


def clamp_h(h_molL: float) -> float:
    """Clamp [H⁺] to safe numerical range."""
    if not _finite(h_molL):
        raise ValueError(f"h_molL must be finite, got {h_molL!r}")
    return max(EPS_H_MOLL, min(H_MAX_MOLL, h_molL))


def clamp_ph(pH: float) -> float:
    """Clamp pH to [PH_MIN, PH_MAX] (handles tiny float drift past boundary)."""
    if not _finite(pH):
        raise ValueError(f"pH must be finite, got {pH!r}")
    return max(PH_MIN, min(PH_MAX, pH))


def clamp_chlorine_mgL(c_mgL: float) -> float:
    """Clamp free chlorine to [CL_MIN_MGL, CL_MAX_MGL]."""
    if not _finite(c_mgL):
        raise ValueError(f"c_mgL must be finite, got {c_mgL!r}")
    return max(CL_MIN_MGL, min(CL_MAX_MGL, c_mgL))


# ---------------------------------------------------------------------------
# HOCl / OCl⁻ partition (used in chemistry; defined here as a unit-side
# pure function for clean import; the chemistry module wraps it for the
# physics step)
# ---------------------------------------------------------------------------

# Default Ka for HOCl ⇌ H⁺ + OCl⁻ at 25 °C
DEFAULT_KA_HOCL: Final[float] = 2.9e-8


def alpha_hocl(h_molL: float, Ka: float = DEFAULT_KA_HOCL) -> float:
    """Mole fraction of HOCl among free chlorine = [H⁺] / ([H⁺] + Ka).

    Returns a value in [0.0, 1.0]; 1.0 means all HOCl, 0.0 means all OCl⁻.
    Inputs validated for finite positive values.
    """
    if not _finite(h_molL):
        raise ValueError(f"h_molL must be finite, got {h_molL!r}")
    if h_molL <= 0:
        raise ValueError(f"h_molL must be > 0, got {h_molL}")
    if not _finite(Ka):
        raise ValueError(f"Ka must be finite, got {Ka!r}")
    if Ka <= 0:
        raise ValueError(f"Ka must be > 0, got {Ka}")
    h = clamp_h(h_molL)
    return max(0.0, min(1.0, h / (h + Ka)))


# ---------------------------------------------------------------------------
# Modbus raw integer scaling
#
# Real PLCs store analogue values as scaled uint16. The original simulator
# uses these scales; we keep them identical so a future integration layer
# can wire SchemaState ↔ Modbus registers with no glue code.
# ---------------------------------------------------------------------------

# All scales: raw_register = round(physical_value × scale).
SCALE_LIT: Final[float] = 10.0       # mm × 10 (mm precision is 0.1 mm)
SCALE_FIT: Final[float] = 100.0      # m³/h × 100
SCALE_AIT_PH: Final[float] = 100.0   # pH × 100
SCALE_AIT_CL: Final[float] = 100.0   # mg/L × 100

UINT16_MAX: Final[int] = 65535
AIT_PH_MAX_RAW: Final[int] = 1400    # pH 14.0 × 100
AIT_CL_MAX_RAW: Final[int] = 1000    # 10 mg/L × 100


def to_modbus_raw(physical: float, scale: float, *, max_raw: int = UINT16_MAX) -> int:
    """Round physical value × scale to a clamped uint16 register value.

    Negative values clamp to 0 (uint16). Above-range values clamp to max_raw.
    """
    if not _finite(physical):
        raise ValueError(f"physical must be finite, got {physical!r}")
    if not _finite(scale) or scale <= 0:
        raise ValueError(f"scale must be > 0, got {scale!r}")
    if not isinstance(max_raw, int) or max_raw < 0 or max_raw > UINT16_MAX:
        raise ValueError(
            f"max_raw must be int in [0, {UINT16_MAX}], got {max_raw!r}"
        )
    raw = int(round(physical * scale))
    return max(0, min(max_raw, raw))


def from_modbus_raw(raw: int, scale: float) -> float:
    """Recover physical value from a uint16 register value."""
    if not isinstance(raw, int):
        raise TypeError(f"raw must be int, got {type(raw).__name__}")
    if raw < 0 or raw > UINT16_MAX:
        raise ValueError(f"raw must be in [0, {UINT16_MAX}], got {raw}")
    if not _finite(scale) or scale <= 0:
        raise ValueError(f"scale must be > 0, got {scale!r}")
    return raw / scale


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _finite(x: float) -> bool:
    """True iff `x` is a real finite number."""
    try:
        return math.isfinite(float(x))
    except (TypeError, ValueError):
        return False
