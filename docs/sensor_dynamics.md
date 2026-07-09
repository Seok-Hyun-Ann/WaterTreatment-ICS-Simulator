# Sensor 1st-order delay + noise + sample-and-hold

**Module**: `sim/physics/sensor.py`

## Background

The reference `models.py` coupled three concerns into one ``SensorNoise``
helper:
- gaussian noise applied **every physics tick**,
- drift random walk applied every physics tick,
- spike events applied every physics tick.

Then `physics/main.py` wrote those values to Redis on every CSV write
interval — which is *not* the PLC scan tick. The result: PLC saw a
slightly inconsistent view (it polled Modbus on its own clock; what was in
Redis was written at a different time), and there was no clean separation
between "the sensor's continuous response" and "the value held at the PLC
input image".

Three concerns must be separated:

1. continuous 1st-order tracking of the true value (every physics tick)
2. random drift / Gaussian noise / spikes (also continuous-time)
3. a discrete sample-and-hold that runs **only at the PLC scan tick** and
   produces the value the PLC actually sees.

## Design

### Continuous-time advance (`step`)

Every physics tick:

```
z_{k+1} = z_k + (1 - exp(-dt/τ_s)) · (x_true - z_k)
drift_{k+1} = drift_k + N(0, drift_std · sqrt(dt))
```

The internal state ``z`` tracks the true physical value with a 1st-order
delay. ``drift`` is a slowly-varying random walk. Both are **per-sensor**
and updated independently.

Noise and spikes are *not* applied here — they are sampling artefacts.

### Sample-and-hold (`sample`)

At PLC scan tick:

```
y = z + drift + N(0, noise_std)
if Bernoulli(spike_prob):
    y += ±spike_mag
y += bias[name]
```

`y` is the value written into the :class:`MeasuredState` and consumed by
the PLC's input image. Between scans the PLC sees the previously-held
value; this is the exact behaviour of a real Modbus input image.

### Bias attacks

`set_bias(name, value)` adds a per-sensor offset that is applied **only at
sample time**. The internal `z` continues to track the true physical
value. This implements the "operator-only deception" form of T0856:
the HMI shows a wrong value, but the PLC also sees that wrong value. To
implement a "PLC fooled but physics intact" form, a future extension can
add a separate `physics_bias` that is injected into `_extract_true_values`.

### Determinism

A single `numpy.random.Generator` is required at construction. All
randomness — drift, noise, spikes — comes from this Generator. Two banks
constructed with `np.random.default_rng(42)` produce byte-identical
trajectories.

## Default sensor specs

Mirror `SENSOR_NOISE_PROFILES` from the reference simulator's
`plant_config.py`, with explicit τ values from the engineering memo:

| Sensor | τ_s (s) | noise_std | drift_std | spike_prob | spike_mag |
|---|---:|---:|---:|---:|---:|
| LIT101 | 2.0  | 0.4    | 0.001  | 0      | 0     |
| LIT201 | 2.0  | 0.4    | 0.001  | 0      | 0     |
| LIT301 | 2.0  | 0.4    | 0.001  | 0      | 0     |
| FIT101 | 1.0  | 0.01   | 0.0002 | 0      | 0     |
| FIT201 | 1.0  | 0.01   | 0.0002 | 0      | 0     |
| FIT301 | 1.0  | 0.01   | 0.0002 | 0      | 0     |
| AIT201 | 15.0 | 0.02   | 0.0001 | 0.001  | 0.15  |
| AIT301 | 15.0 | 0.005  | 0.0002 | 0.001  | 0.05  |

τ for the analyser sensors corresponds to industrial pH/Cl probe 95 %
response time of ~30 s (≈ 2τ).

## Tests

See `tests/test_sensor.py`. Coverage includes:

- `SensorSpec` validation: rejects 0/negative tau, negative noise/drift,
  spike_prob > 1, frozen.
- `SensorBank` construction: requires `np.random.Generator`, rejects
  missing specs.
- 1st-order tracking:
  - Step response converges within 5τ.
  - Internal state never overshoots true value.
- Determinism: same seed → identical internal + sample sequences.
- Different seeds produce different *samples* (internal alone is
  deterministic given true input).
- Sample-and-hold:
  - Returns full `MeasuredState`.
  - Uses the `internal` argument, not `self._z`.
  - Zero-noise/zero-drift configuration: measured == internal.
- Bias control: applied at sample time only; clear restores zero;
  unknown sensor name raises.
- Validation: tick/scan_idx ≥ 0, dt > 0, type checks.

## Out of scope

- **Cross-sensor noise correlation**. Each sensor draws independent noise.
- **Sensor failure modes** (stuck, dead, frozen). A `sensor_fault` attack
  class is a possible later extension.
- **Calibration drift / temperature compensation**. Optional future extension.
