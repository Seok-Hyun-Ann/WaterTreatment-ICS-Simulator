# Inter-stage transport pipes

**Module**: `sim/physics/pipe.py`

## Background

The reference simulator transported flow between stages **instantaneously**:
when MV101 opened, T-101 started gaining; when P101 turned on, T-201 started
gaining in the same physics tick. There was no transport delay.

For a research-grade ICS dataset this matters because a real attack
manifests at the downstream sensor only after the residence time
``θ = V_pipe / Q``, and the attacker can exploit this lag (e.g., set a
malicious setpoint that causes problems at the outlet long before any
intermediate sensor sees it).

## Goal

Two pipe models:

1. **PureDelayPipe** (minimum tier) — exact transport lag, no dispersion.
   FIFO ring buffer of volume packets tagged with tracer concentrations.

2. **NSegmentPipe** (intermediate tier) — chain of N small CSTRs with
   forward-Euler advection. Approximates plug flow as N → ∞ but introduces
   numerical dispersion at low N (which is physically reasonable for a
   real pipe with mixing).

Both pipes carry **two scalar tracers** (e.g., [H⁺] mol/L and free Cl mg/L)
along with the volumetric flow.

## Design

### PureDelayPipe

```
deque := [(V₀, c₁, c₂)]   # initially full at the init concentration
on step(dt, q_in, c1_in, c2_in):
    appendleft (q_in·dt, c1_in, c2_in)
    pop volume q_in·dt from the right end  # weighted-average tracer
return PipeStep(q_out = q_in, c1_out, c2_out)
```

Cost: O(packets per step). For typical residence times of 50–250 s and
``dt = 0.05 s``, that is 1000–5000 packets per pipe at steady state.
Acceptable for a single-process simulator; if it ever becomes a
bottleneck, the deque can be replaced with a fixed-size circular array.

### NSegmentPipe

```
V_seg = V_pipe / N
on step(dt, q_in, c1_in, c2_in):
    Cr = q_in · dt / V_seg     # Courant number
    if Cr > 1: raise (CFL violation)
    for j in 0..N-1:
        c[j] += Cr · (upstream(j) - c[j])    # forward Euler advection
    return c[N-1] as outlet
```

The Courant check is essential: forward-Euler advection is conditionally
stable. The constructor validates that the user-supplied (Q, dt, V_seg)
combination will not blow up.

## API

```python
@dataclass(frozen=True)
class PipeStep:
    q_out_m3s: float
    c1_out: float
    c2_out: float

class PureDelayPipe:
    def __init__(self, *, V_pipe_m3, c1_init=0.0, c2_init=0.0): ...
    def step(self, *, dt_s, q_in_m3s, c1_in, c2_in) -> PipeStep: ...

class NSegmentPipe:
    def __init__(self, *, V_pipe_m3, n_segments, c1_init=0.0, c2_init=0.0): ...
    def step(self, *, dt_s, q_in_m3s, c1_in, c2_in) -> PipeStep: ...
```

## Tests

See `tests/test_pipe.py`. Coverage includes:

- PureDelayPipe:
  - Construction validation.
  - Residence-time test: a step input traverses in exactly V/Q seconds.
  - q_out equals q_in (incompressible, full pipe).
  - Zero flow returns the tail concentration unchanged.
  - Mass conservation under steady-state circulation.
  - Two-tracer independence.

- NSegmentPipe:
  - Construction validation, Courant violation rejection.
  - Step input propagates monotonically.
  - n=1 reduces to a single CSTR with the expected step response.
  - Two-tracer independence.
  - Determinism across independent instances.

- PipeStep is a frozen dataclass.

## Out of scope

- Bidirectional flow (back-flow) — not used in the 3-stage plant.
- Pressure / pump curves — pumps modelled as ideal flow sources.
- Heat exchange in the pipe — N/A.
