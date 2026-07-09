# Chemistry: [H⁺] state, Cl mass balance, HOCl/OCl⁻ partition

**Module**: `sim/physics/chemistry.py`

This module combines three tightly coupled improvements to the reference
chemistry model: an [H⁺] state, a chlorine mass balance, and an
HOCl/OCl⁻ partition.

## Why these are the biggest controllability wins

The reference simulator did:

```python
# pH (linear filter toward dose target)
self.ph += (target - self.ph) * (dt / tau_sec)

# chlorine (fixed mg/L/s rise + 1st-order decay, no V or Q)
self.cl += (dose_rate - decay_rate * self.cl) * dt_sec
```

Both ignore (a) the logarithmic nature of pH near the equivalence point and
(b) the volumetric and flow context that makes a real CSTR. These are the
top two improvements per dollar of engineering effort.

## [H⁺] state

```
d[H⁺]/dt = (Q_in/V) · ([H⁺]_in − [H⁺])  −  (u_base · n_dot_base) / V_L

pH = -log10([H⁺])
```

- ``[H⁺]`` is integrated as the primary state, not pH. This preserves the
  steep equivalence-point nonlinearity that defines neutralisation control.
- ``V_L = V_m3 · 1000`` because dosing is in mol/L/s, while volume is in m³.
- ``u_base ∈ [0, 1]`` is the **post-ramp actuator actual fraction**, not the
  binary command. This naturally couples the actuator ramp dynamics into
  the chemistry.

## Free chlorine mass balance

```
d[Cf]/dt = (Q_in/V) · ([Cf]_in − [Cf])
         + (u_cl · m_dot_cl) / V_L
         − k_b · [Cf]
```

- ``[Cf]`` is the total free chlorine concentration (HOCl + OCl⁻).
- The CSTR transport term restores volume / flow coupling that the
  reference model lacked.
- ``k_b`` is the bulk first-order decay; demand-driven decay (NOM /
  ammonia) is a later refinement.

## HOCl/OCl⁻ partition

```
α_HOCl = [H⁺] / ([H⁺] + Ka)
[HOCl] = α · Cf
[OCl⁻] = (1 − α) · Cf
```

- Implemented in `sim/units.alpha_hocl` (single source of truth) and
  re-used by :class:`FreeChlorineCSTR.step`. The chemistry-side test
  ``test_partition_matches_units_helper`` enforces byte-equal output.
- pH=pKa ⇒ α=0.5 (sanity-checked).
- ``Ka_HOCl`` defaults to 2.9×10⁻⁸ at 25 °C (DEFAULT_KA_HOCL). Temperature
  dependence is an optional future extension.

## API

```python
@dataclass(frozen=True)
class HplusStep:
    H_molL: float
    pH: float

class HplusCSTR:
    def __init__(self, *, H_init_molL=1e-7, n_dot_base_mol_s=1.5e-5): ...
    def step(self, *, dt_s, V_m3, Q_in_m3s, H_in_molL, u_base) -> HplusStep: ...

@dataclass(frozen=True)
class ChlorineStep:
    Cf_mgL: float
    HOCl_mgL: float
    OCl_mgL: float
    alpha_HOCl: float

class FreeChlorineCSTR:
    def __init__(self, *, Cf_init_mgL=0.4, m_dot_cl_mg_s=3.0,
                 k_b_per_s=9.0e-4, Ka_HOCl=DEFAULT_KA_HOCL): ...
    def step(self, *, dt_s, V_m3, Q_in_m3s, Cf_in_mgL, u_cl,
             H_local_molL) -> ChlorineStep: ...
```

## Numerical guards

- ``[H⁺]`` is clamped to ``[EPS_H_MOLL, H_MAX_MOLL]`` after every step
  (via :func:`sim.units.clamp_h`). This prevents log10 from blowing up if
  an over-dose drives [H⁺] below the float floor.
- ``Cf`` is clamped to ``[CL_MIN_MGL, CL_MAX_MGL]`` after every step.
  Aggressive decay constants (k_b·dt > 1) are still safe — the clamp
  catches the overshoot.

## Tests

See `tests/test_chemistry.py`. Coverage includes:

- HplusCSTR:
  - Construction validation (rejects 0/negative H_init, negative dose).
  - No-flow no-dose holds state.
  - Inflow drives state to inflow concentration over 5τ.
  - Base dose lowers [H⁺] (raises pH).
  - Even with an absurd dose, [H⁺] never goes below EPS.
  - Half-valve gives less than full dose effect.
  - Validation rejects bad u_base, V_m3, dt.

- FreeChlorineCSTR:
  - Construction validation (rejects 0 Ka, negative dose / decay).
  - Decay-only follows e^(-k_b·t) law.
  - Dose with no decay raises concentration.
  - Inflow drives state over 5τ.
  - Decay never goes negative even with k_b·dt > 1.
  - Partition: low pH → all HOCl, high pH → all OCl⁻, pH=pKa → 50/50.
  - Partition output exactly matches `units.alpha_hocl`.

- Frozen result dataclasses.

## Out of scope

- **Stage 3 [H⁺] state**: the minimum-tier model uses Stage 2 [H⁺]
  transported through the inter-stage pipe as the local proton activity
  for the partition. A separate Stage 3 [H⁺] CSTR is a later refinement.
- **Alkalinity (buffering)**: covered by the buffered chemistry extension.
- **Chlorine demand state**: covered by the buffered chemistry extension.
- **Temperature dependence of Ka**: optional future extension.
- **Multi-species (NOM, ammonia)**: optional future extension.
