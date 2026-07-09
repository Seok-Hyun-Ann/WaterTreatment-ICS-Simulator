# State lifecycle

**Module**: `sim/state.py` (with `sim/schema.py`)

## Background

The reference simulator stored everything in Redis hashes (`sensor:plc{N}`,
`act:plc{N}`, `sp:plc{N}`). Layers read and wrote the same key without any
notion of *whose value* it was at *which point in the cycle*:

- The physics service wrote raw sensor values into `sensor:plc{N}` every
  physics tick.
- A PLC read those values and could overwrite them at the next scan.
- An attacker wrote to a Modbus register; PLC read it back and fed it into
  control logic without distinguishing "what was sampled this scan" from
  "what is currently in the buffer".

The root cause across several functional issues is the same: **state
boundaries are missing**.

| Functional issue | Root cause |
|---|---|
| pH/Cl bias attacks affect both the operator view and the PLC's control logic | sensor injection mutates the only copy of the value |
| Stuck-actuator scenarios change physics but not what HMI sees | `act:plc{N}` and the physics-internal flow are coupled |
| Race conditions between `physics` and `plc` containers | shared Redis hash, no scan boundary |
| Hard to reason about "what did the PLC see at scan N" | input image is not separated from the latest reading |

## Goal

Five distinct state objects, each owning a clear lifecycle:

| Object | Owner | Cycle | Mutability |
|---|---|---|---|
| `TrueState` | physics layer | every physics tick | replaced wholesale |
| `SensorInternalState` | sensor layer | every physics tick | replaced wholesale |
| `MeasuredState` | sensor sample | every PLC scan tick | replaced wholesale |
| `ActuatorCmd` | PLC scan | every PLC scan tick | replaced wholesale |
| `ActuatorActual` | actuator layer | every physics tick | replaced wholesale |
| `HMIVisible` | HMI poll | every HMI poll tick | replaced wholesale |

All are frozen dataclasses (`@dataclass(frozen=True)`), so once an instance
is published it cannot be mutated. The `StateBuffer` registry holds *one
slot* per object kind (or one per id, e.g. per PLC), and "updating" means
replacing the slot with a fresh instance.

## Design

### `StateBuffer`

Single-process registry mapping each state type → latest committed instance.

```python
buf = StateBuffer()
buf.set_true_state(state_t)
buf.set_measured("plc1", measured_t)
buf.get_measured("plc1")   # → MeasuredState
```

Reading a slot that has never been written raises `RuntimeError`; silent
zeros would mask programming errors during simulator bring-up. Per-PLC
slots are keyed by id (`"plc1"`/`"plc2"`/`"plc3"`); per-HMI slots by role
(`"ops"`/`"eng"`).

PLC tag images (the network-visible image written at end of scan) are
stored as `Mapping[str, float]` and **defensively copied on both set and
get**: HMI poll sees a frozen dictionary, never a live view that another
layer could mutate mid-poll.

Labels are append-only; `append_label()` enforces the type, `labels()`
returns a defensive copy.

### `PLCScanContext`

The single-process equivalent of a real PLC's input-image / program /
output-image cycle.

```python
# At scan tick:
measured = buf.get_measured("plc1")           # current sample
ctx = PLCScanContext.begin(
    scan_idx=42, sim_time_s=2.1, plc_id="plc1", measured=measured,
)

# Inside control logic (program phase):
if ctx.input_image.LIT201_meas < THRESHOLD:
    ctx.write("P201", False)
ctx.write("MV101", True)

# At end of scan:
prior = buf.actuator_cmd_or_none()
cmd = ctx.commit(prior=prior)                 # → ActuatorCmd
buf.set_actuator_cmd(cmd)
```

Key invariants:

1. **Frozen input image**. `ctx.input_image` is the `MeasuredState` captured
   at `begin()`. Even if the StateBuffer is mutated mid-scan (by another
   layer in a future multi-threaded version), `ctx.input_image` is
   unaffected because `MeasuredState` is itself a frozen dataclass.

2. **Stage area write-only during scan**. `ctx.write(name, value)` records
   a coil decision. Reads during the program phase use `ctx.input_image`,
   not the staging area, mirroring real PLC behaviour where the program
   sees the input image and writes the output image without reading what
   it just wrote.

3. **Single commit**. `ctx.commit()` produces an immutable `ActuatorCmd` and
   marks the context closed. Subsequent writes or commits raise
   `RuntimeError`. This catches double-fire bugs in the runner.

4. **Prior-image preservation**. Coils not written during the scan retain
   their previous state, mirroring the way a real PLC's output image
   evolves. `ctx.commit(prior=prior_cmd)` handles this; without `prior`,
   unwritten coils default to `False`.

## API

`sim/state.py` exposes:

```python
class StateBuffer:
    PLC_IDS = ("plc1", "plc2", "plc3")
    HMI_ROLES = ("ops", "eng")

    def set_true_state(state: TrueState) -> None
    def get_true_state() -> TrueState
    def true_state_or_none() -> Optional[TrueState]

    def set_sensor_internal(state: SensorInternalState) -> None
    def get_sensor_internal() -> SensorInternalState

    def set_measured(plc_id: str, state: MeasuredState) -> None
    def get_measured(plc_id: str) -> MeasuredState

    def set_actuator_cmd(cmd: ActuatorCmd) -> None
    def get_actuator_cmd() -> ActuatorCmd
    def actuator_cmd_or_none() -> Optional[ActuatorCmd]

    def set_actuator_actual(actual: ActuatorActual) -> None
    def get_actuator_actual() -> ActuatorActual

    def set_plc_tag_image(plc_id: str, image: Mapping[str, float]) -> None
    def get_plc_tag_image(plc_id: str) -> Mapping[str, float]
    def plc_tag_images() -> Dict[str, Mapping[str, float]]

    def set_hmi_visible(role: str, view: HMIVisible) -> None
    def get_hmi_visible(role: str) -> HMIVisible

    def append_label(label: LabelRow) -> None
    def labels() -> List[LabelRow]
    def label_count() -> int


@dataclass
class PLCScanContext:
    scan_idx: int
    sim_time_s: float
    plc_id: str
    input_image: MeasuredState
    committed: bool   # property

    @classmethod
    def begin(*, scan_idx, sim_time_s, plc_id, measured) -> PLCScanContext

    def write(actuator_name: str, value: bool) -> None
    def staged() -> Mapping[str, bool]
    def commit(*, prior: Optional[ActuatorCmd] = None) -> ActuatorCmd
```

## Tests

See `tests/test_state.py`. Coverage includes:

- StateBuffer: unset-get raises, type rejection, overwrite, per-PLC isolation,
  unknown-id raises, defensive copies for tag images, labels append-only.
- NOT_SET sentinel singleton + repr.
- PLCScanContext: input image captured & frozen, write rejects non-bool,
  staged is defensive copy, commit produces immutable ActuatorCmd, prior-image
  preservation, double-commit / write-after-commit raise, end-to-end test
  showing that a buffer overwrite mid-scan does not affect an open scan.

## Forward compatibility

When real layers are wired in:

- The physics layer step writes `TrueState` and `SensorInternalState` every
  physics tick.
- At PLC scan tick, the runner samples `SensorInternalState` → `MeasuredState`
  via the sensor layer's `sample()`, stores it in the buffer, then opens a
  `PLCScanContext` per PLC.
- At HMI poll tick, the runner reads `buf.plc_tag_images()` and produces an
  `HMIVisible` snapshot.

In the Docker integration layer, the `StateBuffer` is replaced by a
Redis-backed adapter that implements the same API. Layer code does not
change.

## Out of scope

- Concrete physics/PLC/HMI logic (covered by other modules).
- Sensor noise / drift / spike (sensor layer).
- Actuator ramp dynamics.
- CSV writer wiring.
- Network-visibility latency for HMI (integration layer).
