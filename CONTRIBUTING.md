# Contributing

Notes for anyone extending the simulator core. The goal of this project is
research-grade **verifiability**: results must be reproducible and every
physical quantity must be traceable. A few conventions keep it that way.

## Ground rules

1. **No wall-clock time in `sim/`.** All time is derived from the integer tick
   counter via `Clock.sim_time(tick)`. Do not use `time.time()` or
   `time.sleep()` inside `sim/` (tests are exempt). Wall-clock pacing belongs
   only in the `integration/` layer, where the container has to run in real
   time.
2. **SI units internally.** Metres, m³, m³/s, seconds, mol/L, mg/L. Convert to
   display/IO units (mm, m³/h, …) only at the boundaries — the CSV writer and
   the Redis/Modbus adapters. Encode units in names: `q12_m3s`, `h2_m`,
   `Cf_T3_mgL`.
3. **Determinism.** Same seed + same tick ⇒ identical output. Randomness flows
   through a single explicitly-passed `numpy.random.Generator`; never use a
   module-global RNG.
4. **No infrastructure in the core.** `sim/` must import and run without
   Docker, Redis, Modbus, or PCAP. Those live in `integration/`.
5. **Schema is the single source of truth.** State field names and CSV column
   ordering live in `sim/schema.py`. Add a sensor or coil there first; don't
   scatter string literals through the code.

## State model

The simulator deliberately separates six state objects so that "what the
operator saw" can differ from "what was physically true" — the distinction
that matters for intrusion detection. All are frozen dataclasses; updating a
slot means replacing it, never mutating it.

| Object | Updated at | Visible to |
|---|---|---|
| `TrueState` | every physics tick | logger |
| `SensorInternalState` | every physics tick | held until scan |
| `MeasuredState` | PLC scan tick | PLC input image |
| `ActuatorCmd` | PLC scan tick | actuator ramp |
| `ActuatorActual` | every physics tick | physics, logger |
| `HMIVisible` | HMI poll tick | logger, network |

Keep orchestration (tick ordering) in `sim/runtime.py`; keep physics and
control logic in their own modules. New physics or PLC variants should
subclass the ABCs in `sim/interfaces.py`.

## Style

- `from __future__ import annotations`; type-hint public APIs.
- Frozen dataclasses for state and config records; mutable classes only where
  internal state genuinely evolves (e.g. `Tank`).
- Validate constructor and `step()` inputs; raise `ValueError` for impossible
  numeric/domain values, `KeyError` for unknown identifiers.
- No `print` in `sim/` — return values, raise, or log to file.
- One concept per file (`tank.py`, `chemistry.py`, not a monolithic
  `physics.py`).

## Tests

Every change to runtime, schema, units, chemistry, sensors, or PLC logic
should keep the full suite green:

```bash
python -m pytest tests/ -q
```

Run the focused file for the module you touched first, then the whole suite.
When you change seeds, noise, timing, or buffering, re-check determinism
explicitly (run twice, compare output). Tests are the main correctness gate —
there is no separate build step for the pure-Python core.

## Documentation

`docs/` holds a short design memo per module explaining the equations and the
modelling choices. If you change a model's behaviour, update the matching memo.
