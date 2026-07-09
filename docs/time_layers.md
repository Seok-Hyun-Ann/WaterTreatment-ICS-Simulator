# Time layer separation

**Module**: `sim/clock.py`

## Background

The reference simulator used wall-clock time:

- Each Docker container ran an independent `while True: ...; time.sleep(cycle)`
  loop.
- All containers referenced the same `sim:tick` Redis key, but each updated and
  read it independently. The Redis key was a shared counter, not a
  synchronisation primitive.
- Layer execution order across containers was determined by OS scheduling — no
  global ordering was guaranteed.
- Repeated runs produced different micro-timings, making it hard to verify
  changes (was that a bug fix or noise?).

This is acceptable for a quick prototype but unacceptable for a research-grade
simulator core where reproducibility matters.

## Goal

A central `Clock` that:

1. Has a single integer `tick` counter as the only notion of time.
2. Knows when each registered layer (physics, PLC, HMI, etc.) is due.
3. Provides `sim_time(tick) → seconds` for logging — a pure function of tick.
4. Has **no** `time.time()` / `time.sleep()` calls.
5. Returns events in deterministic order across runs.

## Design

### Tick semantics

| Concept | Value |
|---|---|
| `base_dt_s` | 0.05 (50 ms physics step) |
| 1 tick | `base_dt_s` seconds of *simulated* time |
| `sim_time(tick)` | `tick * base_dt_s` |

### Layer registration

Layers register with `(name, period_ticks, phase_ticks)`:

| Field | Constraint | Meaning |
|---|---|---|
| `name` | non-empty unique string | Human-readable identifier |
| `period_ticks` | int ≥ 1 | Fires every `period_ticks` ticks |
| `phase_ticks` | int, `0 ≤ phase < period` | First firing tick |

### Firing rule

For a layer with phase `p` and period `P`:

```
should_run(t, layer) ⇔  (t - p) ≥ 0  AND  (t - p) mod P == 0
```

so it fires at ticks `p, p+P, p+2P, ...`.

### Determinism

`events_at(tick)` returns layers in **registration order** (insertion-ordered
list). Two `Clock` instances with the same registrations produce identical
event sequences forever. No randomness, no wall-clock dependency.

### Default registration (WT-NIDS)

| Layer | period_ticks | wall-time | phase | rationale |
|---|---:|---:|---:|---|
| `physics`        | 1    | 50 ms | 0 | Highest-frequency integrator |
| `plc1_scan`      | 20   | 1.0 s | 0 | Stage 1 PLC scan cycle |
| `plc2_scan`      | 20   | 1.0 s | 0 | Stage 2 PLC scan cycle |
| `plc3_scan`      | 20   | 1.0 s | 0 | Stage 3 PLC scan cycle |
| `hmi_ops`        | 20   | 1.0 s | 0 | OPS HMI poll |
| `hmi_eng`        | 40   | 2.0 s | 1 | ENG HMI poll, staggered 1 tick after OPS |
| `setpoint_write` | 1200 | 60 s  | 0 | ENG HMI setpoint write |

Note `hmi_eng` uses `phase=1` to mimic the OPS-vs-ENG offset present in the
reference `containers/hmi/` setup.

## API

```python
class Clock:
    def __init__(self, base_dt_s: float = 0.05) -> None: ...
    def register_layer(
        self, name: str, period_ticks: int, phase_ticks: int = 0
    ) -> LayerSpec: ...
    def should_run(self, tick: int, layer_name: str) -> bool: ...
    def events_at(self, tick: int) -> list[str]: ...
    def sim_time(self, tick: int) -> float: ...
    def layers(self) -> list[LayerSpec]: ...
```

The Runner skeleton (`sim/runner.py`) consumes this Clock and dispatches
`(tick, sim_time_s)` to attached handlers.

## Trade-offs

- **Single-clock vs distributed**: A single `Clock` is simpler but assumes
  single-process simulation. In the Docker integration layer, this Clock is
  the master and each container's loop becomes a thin wrapper around
  `clock.events_at(tick)` — the design is forward-compatible.

- **Phase offset vs separate periods**: Both can express HMI staggering;
  phase offset is cleaner because it preserves the fact that ENG HMI polls
  at the same rate (1/40 ticks) as a multiple of OPS HMI rate, just at a
  different point in the cycle.

- **`should_run` returns bool vs `events_at` returns list**: Both are
  exposed. `should_run` is for direct queries; `events_at` is for runners
  that need the ordered list per tick. Internally `events_at` is the
  primary API.

- **Strict input validation**: The constructor and `register_layer` raise
  `ValueError` for bad inputs. This catches typos early. The cost is
  slightly more verbose error paths, accepted for safety.

## Tests

See `tests/test_clock.py`. Coverage includes:

- Construction validation (zero / negative `base_dt_s`).
- Registration validation (duplicate name, non-positive period, bad phase).
- Firing rule for period 1, 20, and phase-shifted layers.
- Phase offset does not fire before phase tick.
- `events_at` ordering matches registration.
- Determinism across calls and across `Clock` instances.
- 1000-tick call counts for default WT-NIDS registration:
  - physics: 1000
  - plc1/2/3_scan, hmi_ops: 50 each
  - hmi_eng (phase 1, period 40): 25
  - setpoint_write (period 1200): 1
- `sim_time` is purely tick-derived (independent of wall-clock).
- Error handling for unknown layer, negative tick.

Plus Runner smoke tests:
- attach/detach lifecycle
- handler receives `(tick, sim_time_s)` correctly
- run-without-handlers still counts events
- bad arguments rejected

## Forward compatibility

When the new core is wrapped back into the Docker / Modbus / Redis stack,
each container's main loop will look like this:

```python
# pseudocode for the physics container under the integration layer
clock = make_default_clock()
runner = Runner(clock)
runner.attach("physics", real_physics_step)

# tick is read from / written to Redis as before, but its semantics is now
# "the current Clock tick" — every container agrees on what it means.
while True:
    tick = redis.incr_or_get("sim:tick")
    runner.step(tick)   # only invokes handlers due at this tick
    # block until the next tick boundary (still wall-clock based at
    # the integration layer, but the logic is tick-driven)
```

Because handlers are tick-driven rather than wall-clock-driven, each
container can replay any historical tick stream byte-for-byte for debugging.
