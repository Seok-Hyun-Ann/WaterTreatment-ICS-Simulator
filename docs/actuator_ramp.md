# Actuator 1st-order ramp

**Module**: `sim/actuator.py`

## Background

In the reference simulator, actuators were written as booleans into Redis
hashes. Physics read those booleans at the next physics tick and treated
them as instantaneous state changes — a `MV101 = True` write at tick `k`
became full inflow at tick `k+1`. Real valves (motorised, ball, butterfly)
and pumps have a finite stroke / spin-up time, on the order of 0.5–5 s.
This missing dynamics layer is a key fidelity gap.

## Goal

A 1st-order ramp **per actuator**, with separate open and close time
constants, between commanded boolean and a continuous fraction in
``[0, 1]``. Physics consumes the fraction (e.g., flow = nominal · u_actual)
so a half-open valve produces half the flow.

## Design

```
u_actual_{k+1} = u_actual_k + (1 - exp(-dt/τ)) · (u_target - u_actual_k)
```

with ``u_target ∈ {0, 1}`` selected from the latest commanded boolean and
``τ`` selected from ``RampSpec.tau_open_s`` (when ramping up) or
``tau_close_s`` (when ramping down).

The full bank of 7 actuators is integrated by a single :class:`ActuatorRamp`
instance, so `sim/runner.py` only needs to call one `step` per physics tick
to drive every actuator forward.

## Default time constants

Drawn from the engineering memo (Table 2 권장 시작값):

| Actuator | τ_open (s) | τ_close (s) | Notes |
|---|---:|---:|---|
| MV101 | 1.5 | 0.8 | inlet motorised valve |
| P101  | 2.5 | 1.0 | T1→T2 pump |
| P201  | 2.5 | 1.0 | T2→T3 pump |
| MV201 | 1.0 | 0.5 | pH dose (small solenoid) |
| P301  | 2.5 | 1.0 | outlet pump |
| MV301 | 1.5 | 0.8 | outlet valve |
| MV302 | 1.0 | 0.5 | Cl₂ dose (small solenoid) |

Rationale: solenoid dosing valves are fast; motorised process valves are
slower; pumps spin up slower than they spin down because of inertia +
check-valve hold.

## API

```python
@dataclass(frozen=True)
class RampSpec:
    tau_open_s: float
    tau_close_s: float

class ActuatorRamp(ActuatorLayer):
    def __init__(self, *, specs=DEFAULT_RAMP_SPECS): ...
    def actual_fraction(self, name: str) -> float: ...
    def all_fractions(self) -> Dict[str, float]: ...
    def step(self, tick: int, dt_s: float, cmd: ActuatorCmd) -> ActuatorActual: ...
```

## Tests

See `tests/test_actuator.py`. Coverage includes:

- `RampSpec` validation rejects 0/negative/nan tau, frozen dataclass.
- `ActuatorRamp` construction validates spec coverage; init values default
  to closed (0.0).
- Single-actuator dynamics:
  - Command-on drives fraction to ~0.95+ within 5τ.
  - Command-off returns fraction to ~0 within 5τ.
  - Asymmetric τ open/close produces measurably different trajectories.
  - Fraction is always in [0, 1].
- Multi-actuator independence: a command for one actuator does not perturb
  any other.
- Result is a fully-populated frozen `ActuatorActual` with correct tick.
- Step argument validation (dt > 0, tick ≥ 0, cmd type).
- Determinism across instances.

## Out of scope

- **Valve characteristic curves** (linear vs equal-percentage). The linear
  ramp is sufficient for the `u_actual` → flow mapping required.
- **Mechanical fault simulation** (stuck mid-stroke). An "actuator stuck"
  attack mode is a possible later extension.
- **Actuator current draw** for power-side anomaly detection. Out of scope.
