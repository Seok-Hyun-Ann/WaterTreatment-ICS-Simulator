# Chemistry refinements and attack scripting

**Modules**: `sim/physics/chemistry.py` (extended), `sim/attacks.py`

## Overview

Three additions on top of the minimum-tier chemistry models:

1. **`BufferedHplusCSTR`** — Stage 2 pH model with alkalinity + total
   inorganic carbon as state variables. pH is solved each step from the
   carbonate equilibrium algebraic system, so aggressive base injection no
   longer drives [H⁺] to the EPS floor.

2. **`FreeChlorineDemandCSTR`** — Stage 3 free chlorine model with a
   separate ``D`` (chlorine demand, mg/L) state. Cl is consumed by a
   bimolecular reaction with D, so refilling water replenishes demand and
   smooths the saw-tooth pattern observed against the reference.

3. **`AttackEvent` / `AttackTimeline`** — declarative attack scenario
   driver. A list of events with start_tick / duration_ticks is applied
   per-tick to the runtime, generating LabelRow entries that propagate
   into the CSV trace.

## Before / after diagnostics

Comparison against the reference simulator surfaced two diagnostic
signatures that this module is designed to address:

| Symptom | Reference simulator | Minimum-tier core | Buffered core |
|---|---|---|---|
| pH spike to 14 around minute 22 of nominal 1-hour run | invisible (pH was a linear filter) | clearly visible (correct physics, no buffer) | suppressed (alkalinity buffers) |
| Cl saw-tooth on T3 fill cycle | invisible (decay rate decoupled from V) | visible | smoothed (demand state absorbs spikes) |

## Why the simple models are kept

`HplusCSTR` and `FreeChlorineCSTR` remain in the codebase. They are the
"minimum-tier" models from the engineering memo — appropriate when a
user *wants* to see the unbuffered behaviour (e.g. demonstrating how a
buffer-less small tank responds to aggressive dosing). The buffered /
demand-state models are additive: pick whichever fits your experiment.

## API additions

```python
# Stage 2 buffered chemistry
class BufferedHplusCSTR:
    @property alk_eqL, CT_molL, pH, H_molL
    def step(*, dt_s, V_m3, Q_in_m3s,
             alk_in_eqL, CT_in_molL, u_base) -> BufferedHplusStep

@dataclass(frozen=True)
class BufferedHplusStep: H_molL, pH, alk_eqL, CT_molL

def solve_pH_from_alkalinity(*, alk_eqL, CT_molL, K1, K2, Kw, iters=60)
    -> tuple[H_molL, pH]

# Stage 3 chlorine + demand
class FreeChlorineDemandCSTR:
    @property Cf_mgL, D_mgL
    def step(*, dt_s, V_m3, Q_in_m3s,
             Cf_in_mgL, D_in_mgL, u_cl, H_local_molL) -> ChlorineDemandStep

@dataclass(frozen=True)
class ChlorineDemandStep: Cf_mgL, D_mgL, HOCl_mgL, OCl_mgL, alpha_HOCl

# Attack scenarios
@dataclass(frozen=True)
class AttackEvent:
    kind: "sensor_bias" | "actuator_force" | "modify_setpoint"
    target: str
    value: float
    start_tick: int
    duration_ticks: int
    attack_type: str = "bias"
    attack_target: str = "sensor"
    attack_stage: int = 0
    mitre_id: str = ""
    note: str = ""

class AttackTimeline:
    @classmethod
    def from_dicts(cls, dicts) -> AttackTimeline
    @classmethod
    def from_json(cls, path) -> AttackTimeline
    def apply(self, runtime, tick: int) -> None
    def label_for(self, tick, sim_time_s) -> LabelRow
```

## Tests

- `tests/test_buffered_chemistry.py`: solve_pH boundary cases, buffered
  no-flow holds state, no pH spike under absurd dose, inflow-driven
  alkalinity convergence, demand consumes Cl, partition parity with
  `units.alpha_hocl`, clamps ≥ 0.
- `tests/test_attacks.py`: event validation, JSON load,
  sensor_bias / modify_setpoint apply correctly, label_for normal vs
  attack mode, end-to-end LIT301 bias triggers PLC3 outlet open.

## Integration with the runtime

The default runtime uses the simple `HplusCSTR` and `FreeChlorineCSTR` to
keep wiring minimal. To upgrade to the buffered models, pass the
`chemistry_tier="buffered"` flag to the runtime constructor — both
implement the same step return shape (with extra fields).

```python
from sim.runtime import WTNIDSRuntime

rt = WTNIDSRuntime(seed=42, chemistry_tier="buffered")
```

## Out of scope

- Variable raw-water alkalinity / CT input (would need an upstream
  tracer carrying these values).
