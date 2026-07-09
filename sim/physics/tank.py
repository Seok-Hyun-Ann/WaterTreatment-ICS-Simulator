"""CSTR tank (volume-state).

State variable is **volume V (m³)** rather than height. Height is derived as
``V / area_m2``. See ``docs/tank_cstr.md``:

    dV/dt = q_in - q_out
    V_{k+1} = clip(V_k + dt·(q_in - q_out), 0, V_max)

By integrating volume directly we get exact mass conservation regardless of
discretisation choice. The reference simulator integrated height with
``dh = (q_in - q_out)/A * dt`` which is mathematically equivalent only when
``A`` is constant — fine for cylindrical tanks but blocks any future
geometry extension.

Tank is intentionally minimal: it owns the hydraulic state only. Chemistry
state (concentrations) lives in :mod:`sim.physics.chemistry`. Pipes live in
:mod:`sim.physics.pipe`. This separation lets each integrator be tested in
isolation.
"""
from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class TankStep:
    """Result of one tank step. Frozen to discourage post-hoc mutation."""
    V_m3: float                 # new volume after step
    h_m: float                  # derived height = V / area
    overflowed: bool            # True iff the step would have exceeded V_max
    underflowed: bool           # True iff the step would have gone below 0
    q_out_clipped_m3s: float    # actual outflow used after boundary clipping


def _finite(x: float) -> bool:
    try:
        return math.isfinite(float(x))
    except (TypeError, ValueError):
        return False


class Tank:
    """A single well-mixed tank with cylindrical cross-section.

    Parameters
    ----------
    area_m2:
        Horizontal cross-section. Must be > 0.
    height_max_m:
        Physical tank height. Used to compute ``V_max = area * height_max``.
        Must be > 0.
    V_init_m3:
        Initial volume. Must satisfy ``0 ≤ V_init ≤ V_max``.
    """

    __slots__ = ("area_m2", "height_max_m", "V_max_m3", "_V_m3")

    def __init__(self, *, area_m2: float, height_max_m: float, V_init_m3: float):
        if not _finite(area_m2) or area_m2 <= 0:
            raise ValueError(f"area_m2 must be > 0, got {area_m2!r}")
        if not _finite(height_max_m) or height_max_m <= 0:
            raise ValueError(f"height_max_m must be > 0, got {height_max_m!r}")
        V_max = area_m2 * height_max_m
        if not _finite(V_init_m3) or V_init_m3 < 0 or V_init_m3 > V_max:
            raise ValueError(
                f"V_init_m3 must be in [0, {V_max}], got {V_init_m3!r}"
            )
        self.area_m2: float = area_m2
        self.height_max_m: float = height_max_m
        self.V_max_m3: float = V_max
        self._V_m3: float = V_init_m3

    # ------------------------------------------------------------------
    # State accessors
    # ------------------------------------------------------------------

    @property
    def V_m3(self) -> float:
        return self._V_m3

    @property
    def h_m(self) -> float:
        return self._V_m3 / self.area_m2

    # ------------------------------------------------------------------
    # Step
    # ------------------------------------------------------------------

    def step(self, *, dt_s: float, q_in_m3s: float, q_out_m3s: float) -> TankStep:
        """Advance the tank state by ``dt_s`` seconds.

        Inflow and outflow are treated as scheduled mean rates over ``dt_s``;
        boundary clipping (V → [0, V_max]) is applied after the addition.
        ``q_out_clipped_m3s`` reports the *effective* outflow once clipping
        is applied — this is what downstream pipes / tanks should consume to
        preserve mass at boundary conditions (an empty tank cannot emit).
        """
        if not _finite(dt_s) or dt_s <= 0:
            raise ValueError(f"dt_s must be > 0 seconds, got {dt_s!r}")
        if not _finite(q_in_m3s):
            raise ValueError(f"q_in_m3s must be finite, got {q_in_m3s!r}")
        if not _finite(q_out_m3s):
            raise ValueError(f"q_out_m3s must be finite, got {q_out_m3s!r}")
        # Negative flows are unphysical; we still allow them mathematically
        # for testing convenience but never internally generate them.
        net = q_in_m3s - q_out_m3s
        proposed = self._V_m3 + dt_s * net

        underflowed = proposed < 0.0
        overflowed = proposed > self.V_max_m3

        if underflowed:
            # We could not have actually emitted that much fluid;
            # back-compute the effective outflow.
            # 0 = V + dt*(q_in - q_out_eff)  →  q_out_eff = q_in + V/dt
            new_V = 0.0
            q_out_eff = q_in_m3s + self._V_m3 / dt_s
        elif overflowed:
            new_V = self.V_max_m3
            # Overflow doesn't change the *commanded* outflow contract; we
            # simply cap at V_max. q_out_eff is the commanded value.
            q_out_eff = q_out_m3s
        else:
            new_V = proposed
            q_out_eff = q_out_m3s

        self._V_m3 = new_V
        return TankStep(
            V_m3=new_V,
            h_m=new_V / self.area_m2,
            overflowed=overflowed,
            underflowed=underflowed,
            q_out_clipped_m3s=q_out_eff,
        )

    def __repr__(self) -> str:
        return (
            f"Tank(area={self.area_m2} m², h_max={self.height_max_m} m, "
            f"V={self._V_m3:.4f}/{self.V_max_m3:.4f} m³, h={self.h_m:.4f} m)"
        )
