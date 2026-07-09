# End-to-end runtime integration

**Modules**: `sim/runtime.py`, `sim/logging/csv_writer.py`

## Overview

The independently-tested core modules (clock, schema, state, units, tank,
pipe, chemistry, sensor, actuator, plc) are wired together by the runtime
into a single deterministic single-process simulator with CSV trace
output, plus integration tests that exercise the full data flow.

## Data flow per tick

```
tick →  Clock.events_at(tick)
  if "physics":
    actuator_actual = ActuatorRamp.step(cmd)               ← uses last cmd
    flows           = nominal × actual fractions × clamps
    tank_step       = Tank.step(dt, q_in, q_out)           × 3
    pipe_step       = PureDelayPipe.step(dt, q, c1, c2)    × 2
    h_step          = HplusCSTR.step(dt, V, Q, H_in, u_base)
    cl_step         = FreeChlorineCSTR.step(dt, V, Q, Cf_in, u_cl, H_local)
    new_true_state  = TrueState(...)                       → buffer
    sensor_internal = SensorBank.step(dt, true_state)      → buffer
  if "plcN_scan":
    measured        = SensorBank.sample(internal)          → buffer × 3
    cmd1            = Stage1PLC.scan(measured, prior)
    cmd2            = Stage2PLC.scan(measured, prior, sp_pH)
    cmd3            = Stage3PLC.scan(measured, prior, sp_Cl)
    merged_cmd      = ActuatorCmd(MV101, P101, P201, MV201, P301, MV301, MV302)
                      ↑ owned coils from each PLC, others held from prior
    StateBuffer.set_actuator_cmd(merged_cmd)
    publish per-PLC tag images for HMI consumption
  if "hmi_ops"/"hmi_eng":
    HMIVisible(role, last_PLC{1,2,3}_image)                → buffer
```

The runtime is a pure orchestrator — every state transition is delegated
to a dedicated module. The runtime's only responsibility is **order**.

## Key design choices

### 1. One sample-and-hold per scan tick, shared by all 3 PLCs

In a real plant each PLC samples its own sensors independently, but in
this simulator a single sample is fine because all sensors live in one
`SensorBank` and the scan ticks are aligned (`plc1_scan == plc2_scan ==
plc3_scan == 20 ticks` by default). When network latency is added in the
Docker integration layer, each PLC will sample on its own scheduler.

### 2. Coil ownership by PLC, with prior-image preservation

The merged `ActuatorCmd` takes:
- MV101, P101 from Stage1PLC's output,
- P201, MV201 from Stage2PLC's output,
- P301, MV301, MV302 from Stage3PLC's output.

Each PLC's `scan()` returns a *full* `ActuatorCmd` (commits all 7 coils
via `PLCScanContext.commit(prior=...)`), but only its owned coils are
read back. This keeps the PLC layer abstraction symmetric — every PLC
has the same input and output type — at the cost of computing
unused-by-this-PLC values. The cost is negligible (a few boolean
assignments per scan); the benefit is testability and a clean ABC.

### 3. Flow gating in the runtime, not in Tank/Pipe

The runtime computes `q12 = nominal_pump × actuator_actual.P101` and
gates on `tank.V > 0` / `tank.V < V_max` *before* calling Tank.step.
This puts plant-level "is there water to pump? is the destination
full?" logic in the orchestrator, where it can see all three tanks
together. Tank.step itself is pure mass balance — it does not know what
"a pump" is.

### 4. Source water carries baseline pH

The pipe between the source and T2 is initialised with `[H⁺]` at
`SP_PH201.default` (pH 7.0). Tap water at the inlet is treated as
neutral; this sets a sensible baseline so the Stage 2 controller has
something to act on. A future "raw water quality variation" attack
mode would change this upstream tracer.

### 5. Wall-clock-free determinism

`WTNIDSRuntime` constructs a `numpy.random.Generator` from the seed and
passes it to `SensorBank`. There is no other source of randomness. Two
runtimes with the same seed produce byte-identical buffer state at any
tick — verified by `test_same_seed_identical_buffer`.

## Performance

A 1-hour simulation (72 000 physics ticks) completes in ~2 seconds
wallclock on a single core, including CSV writing every 20 ticks. That
is ~1700× faster than real time, comfortably enough for full days of
simulation per dataset regeneration session.

## CSV trace format

Wide-form, one row per snapshot interval, schema-driven column ordering:

```
t_sim_s, tick, scan_idx, hmi_poll_idx        ← time keys
V1_m3..OCl_T3_mgL                            ← TrueState
LIT101_meas..FIT301_meas                     ← MeasuredState
MV101_cmd / MV101_act .. MV302_cmd / MV302_act   ← Cmd vs Actual
mode .. observable_on_process                ← LabelRow
```

52 columns total. The LabelRow columns are populated when attacks are
scripted into the runtime.

## Tests

See `tests/test_integration.py`. Coverage includes:

- Cold-start: runtime constructs, first step advances, 1-minute clean run.
- Nominal operation:
  - levels remain in safe band over 5 min,
  - pH stays within ±1.0 of SP under control,
  - Cl remains in operational range.
- Determinism:
  - same seed → identical buffer at any tick,
  - different seeds → diverging measured trace.
- Attack: LIT301 bias above `STAGE3_THRESHOLDS.high_mm` triggers outlet open.
- CSVWriter: header + 5 sample rows readable, close finalises file.
- Validation: negative tick / negative n rejected.

## Out of scope

- **Alkalinity / Cl demand state** — clamping at high pH is the current
  safety net; alkalinity smooths the controller response and is covered
  by the buffered chemistry models.
- **HMI setpoint write** (Modbus FC06, covered by the integration layer).
- **Attack scenario scripting** is covered by `sim/attacks.py`.
- **Multi-PLC scan offset** (each PLC on its own scan period).
