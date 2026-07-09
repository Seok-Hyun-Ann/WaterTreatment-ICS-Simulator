"""Actuator dynamics.

The reference simulator committed actuator commands to physics instantly: a
``MV101`` write became physical inflow on the same physics tick. Real
valves and pumps have a finite stroke / spin-up time. This module models
each actuator with a 1st-order ramp::

    u_actual_{k+1} = u_actual_k + (1 - exp(-dt/τ)) · (u_cmd - u_actual_k)

with separate τ values for opening and closing, because real valves
typically have asymmetric dynamics (a spring-return valve closes faster
than it opens, etc.).

Inputs are the latest :class:`~sim.schema.ActuatorCmd` (boolean per coil);
outputs are an :class:`~sim.schema.ActuatorActual` whose fields are
fractional positions in ``[0, 1]``. Physics layers read ``ActuatorActual``
to compute flows and dosing rates.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict

from .interfaces import ActuatorLayer
from .schema import ActuatorActual, ActuatorCmd


def _finite(x: float) -> bool:
    try:
        return math.isfinite(float(x))
    except (TypeError, ValueError):
        return False


# ---------------------------------------------------------------------------
# Per-actuator parameter spec
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class RampSpec:
    """Open/close time constants for one actuator (seconds).

    A larger ``tau`` means slower stroke. Real valves/pumps:

      * solenoid valve:  τ ≈ 0.05–0.5 s   (effectively instantaneous at 1 s scan)
      * motorised valve: τ ≈ 1–10 s
      * pump:            τ ≈ 0.5–5 s   (asymmetric: spin-up > spin-down)
    """
    tau_open_s: float
    tau_close_s: float

    def __post_init__(self) -> None:
        if not _finite(self.tau_open_s) or self.tau_open_s <= 0:
            raise ValueError(f"tau_open_s must be > 0, got {self.tau_open_s!r}")
        if not _finite(self.tau_close_s) or self.tau_close_s <= 0:
            raise ValueError(f"tau_close_s must be > 0, got {self.tau_close_s!r}")


# Default time constants drawn from the engineering memo (Table 2,
# recommended starting values). Spring-return valves close faster than
# they open; pumps are the opposite.
DEFAULT_RAMP_SPECS: Dict[str, RampSpec] = {
    "MV101": RampSpec(tau_open_s=1.5, tau_close_s=0.8),
    "P101":  RampSpec(tau_open_s=2.5, tau_close_s=1.0),
    "P201":  RampSpec(tau_open_s=2.5, tau_close_s=1.0),
    "MV201": RampSpec(tau_open_s=1.0, tau_close_s=0.5),
    "P301":  RampSpec(tau_open_s=2.5, tau_close_s=1.0),
    "MV301": RampSpec(tau_open_s=1.5, tau_close_s=0.8),
    "MV302": RampSpec(tau_open_s=1.0, tau_close_s=0.5),
}


# ---------------------------------------------------------------------------
# Actuator bank
# ---------------------------------------------------------------------------

ACTUATOR_NAMES = ("MV101", "P101", "P201", "MV201", "P301", "MV301", "MV302")


@dataclass
class ActuatorRamp(ActuatorLayer):
    """1st-order ramp for the 7 plant actuators.

    A single instance owns the actual-position state for every actuator. On
    each physics tick :meth:`step` is called with the latest commanded
    boolean values; each actuator independently moves its ``u_actual``
    fraction toward 1.0 (when commanded ON) or 0.0 (commanded OFF) using its
    own ``tau_open_s`` / ``tau_close_s``.
    """

    specs: Dict[str, RampSpec] = field(default_factory=lambda: dict(DEFAULT_RAMP_SPECS))
    _u: Dict[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # Validate spec coverage.
        missing = [n for n in ACTUATOR_NAMES if n not in self.specs]
        if missing:
            raise ValueError(
                f"specs missing entries for actuators: {missing}"
            )
        for n in ACTUATOR_NAMES:
            self._u.setdefault(n, 0.0)

    # ------------------------------------------------------------------
    # State accessors
    # ------------------------------------------------------------------

    def actual_fraction(self, name: str) -> float:
        if name not in self._u:
            raise KeyError(f"unknown actuator {name!r}")
        return self._u[name]

    def all_fractions(self) -> Dict[str, float]:
        return dict(self._u)

    # ------------------------------------------------------------------
    # Step
    # ------------------------------------------------------------------

    def step(
        self,
        tick: int,
        dt_s: float,
        cmd: ActuatorCmd,
    ) -> ActuatorActual:
        """Advance every actuator's actual position by one physics tick.

        Parameters
        ----------
        tick:
            Current global tick. Used only for the returned dataclass.
        dt_s:
            Physics timestep (seconds). Must be > 0.
        cmd:
            Latest commanded values. Each ``cmd.<name>`` is True/False.
        """
        if not isinstance(tick, int) or tick < 0:
            raise ValueError(f"tick must be a non-negative int, got {tick!r}")
        if not _finite(dt_s) or dt_s <= 0:
            raise ValueError(f"dt_s must be > 0, got {dt_s!r}")
        if not isinstance(cmd, ActuatorCmd):
            raise TypeError(f"cmd must be ActuatorCmd, got {type(cmd).__name__}")

        new_u: Dict[str, float] = {}
        for name in ACTUATOR_NAMES:
            # Boolean coil → desired endpoint of the ramp (0 or 1).
            target = 1.0 if bool(getattr(cmd, name)) else 0.0
            current = self._u[name]
            spec = self.specs[name]
            # Asymmetric time constant: opening uses tau_open, closing tau_close.
            tau = spec.tau_open_s if target > current else spec.tau_close_s
            # 1st-order exponential step: alpha = 1 - exp(-dt/tau).
            alpha = 1.0 - math.exp(-dt_s / tau)
            updated = current + alpha * (target - current)
            # Floating-point safety; the analytic solution is already in [0,1].
            new_u[name] = max(0.0, min(1.0, updated))

        self._u = new_u
        # Always derive sim_time_s from the global tick × base_dt_s by the
        # caller; we record only the tick offset for traceability.
        return ActuatorActual(
            tick=tick,
            sim_time_s=tick * dt_s,
            **{name: new_u[name] for name in ACTUATOR_NAMES},
        )

    def __repr__(self) -> str:
        line = ", ".join(f"{n}={v:.3f}" for n, v in self._u.items())
        return f"ActuatorRamp({line})"
