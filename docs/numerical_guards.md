# Numerical safety guards

**Modules**: `sim/units.py`, `sim/physics/tank.py`, `sim/physics/chemistry.py`

## Background

The reference physics has scattered, inconsistent numerical guards:

- ``ChlorineModel.step`` clips to ``[cl_min, cl_max]`` only at the end,
  but its first-order decay can overshoot if `decay_per_sec * dt` exceeds
  some moderate value.
- ``PHModel.step`` clips to `[ph_min, ph_max]`, but the linear
  interpolation it performs in pH space can produce nonsense near the
  equivalence point.
- Tank step integrates height with `min/max` clipping but does not flag
  underflow/overflow events; downstream consumers cannot tell.
- No `EPS` guard against `log10(0)`; a sufficiently aggressive base
  injection in pH space will give a `-inf` pH.

These are not bugs that show up in normal operation; they only surface
under attack scenarios that push the system to extremes — which is
exactly when the simulator must behave robustly.

## Goal

Single-source guards that every physics module imports from
:mod:`sim.units`, plus explicit boundary-event flags on tank and
chemistry results so callers can react.

## Implementation summary

| Guard | Constant / function | Used by |
|---|---|---|
| `[H⁺]` ∈ [1e-14, 1.0] | `EPS_H_MOLL`, `H_MAX_MOLL`, `clamp_h()` | `HplusCSTR.step` |
| pH ∈ [0, 14] | `PH_MIN`, `PH_MAX`, `clamp_ph()` | derivation in `HplusCSTR` |
| Free Cl ∈ [0, 10] mg/L | `CL_MIN_MGL`, `CL_MAX_MGL`, `clamp_chlorine_mgL()` | `FreeChlorineCSTR.step` |
| Volume ∈ [0, V_max] | inline clipping with explicit flags | `Tank.step` |
| Effective outflow on underflow | `q_out_eff = q_in + V_old/dt` | `Tank.step` returns `TankStep.q_out_clipped_m3s` |
| Modbus raw ∈ [0, uint16_max] | `to_modbus_raw(.., max_raw=...)` | logger / Modbus integration |
| Reject NaN/Inf at IO boundary | `_finite()` private helper in every module | every public `step` |

## Validation flagging

`Tank.step` returns ``overflowed`` / ``underflowed`` booleans plus an
``q_out_clipped_m3s`` value that downstream pipes/tanks should consume
(the requested outflow is unavailable when the tank is empty). Logger
code can flag these as `process_anomaly = "overflow_risk"` /
`"underflow_risk"` in the label row.

`HplusCSTR.step` and `FreeChlorineCSTR.step` clamp silently — extreme
values are the consequence of an attack and should be visible in the
trace, not raise. The fact that they are clamped (rather than NaN) is
itself the safety property.

## NaN / Inf rejection

Every public `step` method in physics modules calls a `_finite()` check
on its arguments. NaN or ±Inf input raises `ValueError` immediately. This
catches programming bugs (e.g., a divide-by-zero upstream that produced
NaN) at the call site rather than letting the bad value propagate.

`tests/test_units.py::TestFiniteValidation` parametrically exercises this
across every conversion helper.

## Tests

Distributed across the existing test files:

- `tests/test_units.py` — clamp helpers, EPS floors, Modbus raw clamps,
  parametric NaN/Inf rejection.
- `tests/test_tank.py` — overflow/underflow flagging, partial-underflow
  effective outflow, exact-fill no-overflow.
- `tests/test_chemistry.py` — `[H⁺]` clamped to EPS even with an absurd
  dose, Cl never goes negative under aggressive decay, partition input
  validation.
- `tests/test_actuator.py` — `u_actual` always in [0, 1].
- `tests/test_sensor.py` — input validation rejects bad ticks / dt /
  state types.

There is no dedicated `test_numerical_guards.py`; the guards are
properties of the modules they protect, and testing them in context is
the right granularity.

## Out of scope

- **Implicit / IMEX integration** for stiff systems. The forward-Euler
  integration with clamps is sufficient for the chosen timestep (0.05 s)
  and parameter range. If a future stiff multi-species chemistry is
  added, the integrator may need to upgrade.
- **Exception telemetry to logger**. Currently flags are returned in the
  step result.
