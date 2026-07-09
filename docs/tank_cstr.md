# Tank CSTR (volume-state mass balance)

**Module**: `sim/physics/tank.py`

## Background

The reference simulator's `sim/physics/models.py` integrated **height directly**:

```python
dh = (q_in_m3s - q_out_m3s) / self.area_m2 * dt_sec
self.height_m = min(max(self.height_m + dh, 0.0), self.height_max_m)
```

This is mathematically equivalent to a volume-state mass balance only when the
cross-section ``A`` is constant (cylindrical tank). It also does not expose the
boundary clipping outcome — there is no way to know from the return value
whether the tank just overflowed or underflowed, so a downstream pipe could
be told "draw 0.001 m³/s" when the tank is empty.

## Goal

Use volume ``V`` as the state variable (height = V/A is derived), and return
explicit boundary flags + an effective outflow that downstream stages should
consume.

## Design

```
dV/dt = q_in - q_out
V_{k+1} = clip(V_k + dt·(q_in - q_out), 0, V_max)
```

If clipping fires:

* **Overflow** (V_proposed > V_max): cap at V_max. The commanded outflow is
  preserved (the tank was full enough to deliver it). Excess mass is
  silently lost — this models a physical overflow weir.

* **Underflow** (V_proposed < 0): cap at 0 and back-compute the effective
  outflow ``q_out_eff = q_in + V_old/dt``. This is the maximum the tank
  could have actually delivered. Downstream layers must use
  ``q_out_clipped`` rather than the commanded ``q_out``.

Both events are reported via boolean flags on the returned ``TankStep``, so
the runner / logger can flag them as `process_anomaly = "overflow_risk"` or
`"underflow_risk"`.

## API

```python
class Tank:
    def __init__(self, *, area_m2, height_max_m, V_init_m3): ...
    @property
    def V_m3(self) -> float: ...
    @property
    def h_m(self) -> float: ...
    def step(self, *, dt_s, q_in_m3s, q_out_m3s) -> TankStep: ...

@dataclass(frozen=True)
class TankStep:
    V_m3: float
    h_m: float
    overflowed: bool
    underflowed: bool
    q_out_clipped_m3s: float
```

## Tests

See `tests/test_tank.py`. Coverage includes:

- Construction validation: positive area / height_max, V_init within range,
  rejection of `nan` / `inf`.
- Mass balance: steady state with no flow, balanced flow holds volume,
  filling and emptying rates exact.
- Boundary clipping: overflow / underflow flagged correctly, partial
  underflow returns the available volume divided by dt, exact-fill does
  not raise overflow.
- Step argument validation: dt > 0, finite flows.
- Determinism: two tanks with same inputs produce identical output sequences.
- Frozen result dataclass.

## Out of scope

- Multi-compartment tanks (Stage 3 short-circuiting / dead zones). The
  multi-segment behaviour is currently handled by
  :mod:`sim.physics.pipe.NSegmentPipe`; a dedicated compartmented tank
  could be added later.
- Variable cross-section: not needed for the cylindrical 3-stage plant.
- Heat balance: optional future extension.
