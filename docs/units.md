# Unit standardization and IO conversion

**Module**: `sim/units.py`

## Background

The reference simulator's CSV header mixed units (`H101_mm`, `FIT101_m3h`),
its physics models worked in metres internally (`tank height_m`), and its
sensors output mm via runtime multiplication. There was no single source of
truth for conversions; the code applied `* m_to_mm` and `* m3s_to_m3h`
ad-hoc throughout `physics/main.py`. Any new sensor or future contributor
had to manually re-derive the conversion factor.

This is a **silent foot-gun**: a future change that forgets one
multiplication will produce data that looks plausible (a tank height of
500 instead of 0.5) but is two orders of magnitude wrong.

## Goal

A single module with all unit conventions, conversion helpers, and clamps,
so that:

1. The internal SI is fixed and named (m, m³, m³/s, s, mol/L, mg/L).
2. Conversions to display / network units happen only at IO boundaries.
3. Numerical clamps ([H⁺] floor, pH range, chlorine cap) are constants in
   one place that physics, sensor, and logger code import.
4. Validation rejects `nan` / `inf` / out-of-range early so bugs surface
   loudly instead of propagating silent NaNs through the simulator.

## Convention

| Quantity | Internal unit | Field-name suffix | Display unit |
|---|---|---|---|
| Length | m | `_m` | mm (HMI/CSV) |
| Volume | m³ | `_m3` | m³ |
| Volumetric flow | m³/s | `_m3s` | m³/h (HMI/CSV) |
| Time | s | `_s` | s |
| Concentration H⁺ | mol/L | `_molL` | (logged for debugging) |
| Free chlorine | mg/L | `_mgL` | mg/L |
| Acidity | unitless | `_pH` | pH (HMI/CSV) |

All field names in `sim/schema.py` follow this convention.

## Module contents

```python
# Constants
EPS_H_MOLL    = 1e-14    # smallest representable [H⁺]
H_MAX_MOLL    = 1.0      # pH = 0 cap
PH_MIN, PH_MAX = 0.0, 14.0
CL_MIN_MGL, CL_MAX_MGL = 0.0, 10.0

M_TO_MM, MM_TO_M = 1000.0, 0.001
M3S_TO_M3H, M3H_TO_M3S = 3600.0, 1/3600.0

DEFAULT_KA_HOCL = 2.9e-8

SCALE_LIT, SCALE_FIT = 10.0, 100.0
SCALE_AIT_PH, SCALE_AIT_CL = 100.0, 100.0
UINT16_MAX = 65535
AIT_PH_MAX_RAW, AIT_CL_MAX_RAW = 1400, 1000

# Length / volume / flow
m_to_mm(x_m: float) -> float
mm_to_m(x_mm: float) -> float
m3s_to_m3h(q_m3s: float) -> float
m3h_to_m3s(q_m3h: float) -> float

# pH ↔ [H⁺]
ph_to_h(pH: float) -> float           # validates pH ∈ [0, 14]
h_to_ph(h_molL: float) -> float       # validates h > 0

# Clamps
clamp_h(h_molL: float) -> float       # [EPS_H_MOLL, H_MAX_MOLL]
clamp_ph(pH: float) -> float          # [0, 14]
clamp_chlorine_mgL(c: float) -> float # [0, 10]

# HOCl/OCl⁻ partition (used by chemistry; defined here as pure unit-side fn)
alpha_hocl(h_molL: float, Ka: float = DEFAULT_KA_HOCL) -> float

# Modbus raw integer scaling
to_modbus_raw(physical: float, scale: float, *, max_raw: int = UINT16_MAX) -> int
from_modbus_raw(raw: int, scale: float) -> float
```

## Design choices

1. **Pure functions, no globals**. Every helper is referentially transparent;
   the constants are read-only. This keeps determinism testable.

2. **Validation is loud**. `nan`, `inf`, `pH > 14`, `Ka ≤ 0`, etc. raise
   `ValueError`. The cost is a few extra branch tests; the benefit is bugs
   surface at the conversion call site, not three integrations later when
   a NaN poisons a tank.

3. **Negative lengths are *not* rejected**. `m_to_mm(-0.5) == -500.0`. The
   physics layer has its own floor on tank height, so unit-side validation
   would be redundant. Unit conversion concerns itself only with arithmetic
   correctness.

4. **Modbus raw clamps to uint16**. Out-of-range physical values clamp to
   `[0, max_raw]` rather than raising — the reference simulator's PLC
   `clamp_int()` does the same, and matching this behaviour exactly keeps
   the Docker integration trivial.

5. **`alpha_hocl` lives here, not in chemistry**. Even though it is
   chemistry, the partition is *just* a unit-of-something operation that
   converts `[H⁺] (mol/L), Ka` → mole fraction. Putting it here keeps
   `chemistry.py` focused on rate equations.

6. **Constants match the reference simulator's `plant_config.SCALE`**, so
   register values are byte-identical between stacks.

## Tests

See `tests/test_units.py`. Coverage includes:

- Length/volume/flow round-trips: `m ↔ mm`, `m³/s ↔ m³/h`.
- pH/[H⁺] round-trip (full pH range 0.5..13.5; full [H⁺] range 1e-13..1e-1).
- pH boundary acceptance (0 and 14).
- pH out-of-range rejection.
- `h_to_ph` rejects 0 and negative; clamps below `EPS_H_MOLL` to 14.
- Clamp helpers: floor / ceiling / inside-range identity.
- HOCl partition: low pH → α≈1, high pH → α≈0, pH=pKa → α=0.5, returns
  in [0,1] over full pH range.
- Modbus scale: nominal values for LIT/FIT/AIT_PH/AIT_CL, negative clamps
  to 0, overflow clamps to max, scale=0 / negative rejected, int/range
  validation on `from_modbus_raw`.
- Constants match reference simulator's `plant_config.SCALE`.
- Parametric `nan`/`inf` rejection across all conversion helpers.

## Out of scope

- **Temperature compensation** (Ka(T)) — optional future extension.
- **Pressure / level conversion via fluid density** — not used here; tank
  level is geometric, not pressure-derived.
- **EPANET / external CSV unit conversions** — not needed in core.
