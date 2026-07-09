"""Stage 2 [H⁺] CSTR + Stage 3 free-chlorine CSTR.

The reference simulator integrated pH directly via a 1st-order linear filter
toward a target pH. That is wrong near the equivalence point because pH is
logarithmic — the linear filter loses the steep nonlinearity that defines
neutralisation control behaviour. It also ignores volume and flow.

This module implements the recommended minimum-tier model
(see ``docs/chemistry.md``):

  * **Stage 2 — [H⁺] CSTR**:

        d[H⁺]/dt = (Q/V) ([H⁺]_in − [H⁺]) − (u_base · n_dot_base) / V_L

    where ``V_L`` is tank volume in litres, ``u_base ∈ [0, 1]`` is the
    actuator actual fraction (post-ramp), and ``n_dot_base`` is the molar
    dosing rate of strong base (mol/s) at full open. The term gives a true
    *molar* sink for H⁺, not a target-following filter.

  * **Stage 3 — free chlorine CSTR**:

        d[Cf]/dt = (Q/V) ([Cf]_in − [Cf])  +  (u_cl · m_dot_cl_mg_s) / V_L
                   − k_b · [Cf]

    ``m_dot_cl_mg_s`` is mass dosing rate at full-open valve, ``k_b`` is
    bulk first-order decay (1/s). The CSTR term replaces the reference
    ``self.cl += dose_rate − decay`` form, restoring volume and flow
    coupling.

  * **HOCl/OCl⁻ partition**:

        α_HOCl = [H⁺] / ([H⁺] + Ka)
        [HOCl] = α · Cf,   [OCl⁻] = (1 − α) · Cf

    The :class:`FreeChlorineCSTR` returns these as part of its step result,
    using the upstream Stage 2 [H⁺] passed through the inter-stage pipe as
    the local proton activity. In the minimum-tier model Stage 3's own
    [H⁺] state is not separately integrated — the chlorine demand decay
    captures the dominant Stage 3 chemistry. The buffered tier
    (:class:`BufferedHplusCSTR`, below) adds Stage 3 [H⁺] as a separate
    state.

All math is in SI: ``mol/L``, ``mg/L``, ``m³``, ``s``. Litre conversions
happen explicitly at the dosing terms (``V_L = V_m3 * 1000``).
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from ..units import (
    DEFAULT_KA_HOCL,
    EPS_H_MOLL,
    H_MAX_MOLL,
    alpha_hocl,
    clamp_chlorine_mgL,
    clamp_h,
)


def _finite(x: float) -> bool:
    try:
        return math.isfinite(float(x))
    except (TypeError, ValueError):
        return False


# ---------------------------------------------------------------------------
# [H⁺] CSTR (Stage 2)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class HplusStep:
    H_molL: float
    pH: float


class HplusCSTR:
    """Stage 2 [H⁺] state, integrated as a CSTR.

    Parameters
    ----------
    V_init_m3:
        Initial tank volume.
    H_init_molL:
        Initial proton concentration. Defaults to 1e-7 (pH 7.0).
    n_dot_base_mol_s:
        Molar dosing rate of strong base at full-open valve (mol/s).
        Stronger base means a faster pH rise per unit time.
    """

    __slots__ = ("_H", "n_dot_base_mol_s")

    def __init__(
        self,
        *,
        H_init_molL: float = 1.0e-7,
        n_dot_base_mol_s: float = 1.5e-5,
    ):
        if not _finite(H_init_molL) or H_init_molL <= 0:
            raise ValueError(f"H_init_molL must be > 0, got {H_init_molL!r}")
        if not _finite(n_dot_base_mol_s) or n_dot_base_mol_s < 0:
            raise ValueError(
                f"n_dot_base_mol_s must be ≥ 0, got {n_dot_base_mol_s!r}"
            )
        self._H: float = clamp_h(H_init_molL)
        self.n_dot_base_mol_s: float = n_dot_base_mol_s

    @property
    def H_molL(self) -> float:
        return self._H

    @property
    def pH(self) -> float:
        return -math.log10(self._H)

    def step(
        self,
        *,
        dt_s: float,
        V_m3: float,
        Q_in_m3s: float,
        H_in_molL: float,
        u_base: float,
    ) -> HplusStep:
        """Integrate one timestep using forward Euler.

        ``V_m3``: current tank volume.
        ``Q_in_m3s``: inflow rate.
        ``H_in_molL``: upstream [H⁺] entering the tank.
        ``u_base``: fractional valve opening for the base dose, in [0, 1].
        """
        if not _finite(dt_s) or dt_s <= 0:
            raise ValueError(f"dt_s must be > 0, got {dt_s!r}")
        if not _finite(V_m3) or V_m3 <= 0:
            raise ValueError(f"V_m3 must be > 0, got {V_m3!r}")
        if not _finite(Q_in_m3s) or Q_in_m3s < 0:
            raise ValueError(f"Q_in_m3s must be ≥ 0, got {Q_in_m3s!r}")
        if not _finite(H_in_molL) or H_in_molL <= 0:
            raise ValueError(f"H_in_molL must be > 0, got {H_in_molL!r}")
        if not _finite(u_base) or u_base < 0 or u_base > 1:
            raise ValueError(f"u_base must be in [0, 1], got {u_base!r}")

        V_L = V_m3 * 1000.0
        # CSTR transport: (Q/V) (H_in - H)
        transport = (Q_in_m3s / V_m3) * (H_in_molL - self._H)
        # Strong base sink: removes H⁺ at rate n_dot_base / V_L (mol/L/s)
        sink = (u_base * self.n_dot_base_mol_s) / V_L
        dH_dt = transport - sink
        H_new = self._H + dt_s * dH_dt
        H_new = clamp_h(H_new)
        self._H = H_new
        return HplusStep(H_molL=H_new, pH=-math.log10(H_new))

    def __repr__(self) -> str:
        return f"HplusCSTR(H={self._H:.3e} mol/L, pH={self.pH:.3f})"


# ---------------------------------------------------------------------------
# Free chlorine CSTR (Stage 3)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ChlorineStep:
    Cf_mgL: float           # total free chlorine (HOCl + OCl⁻) in mg/L
    HOCl_mgL: float         # = α · Cf
    OCl_mgL: float          # = (1 − α) · Cf
    alpha_HOCl: float       # mole fraction of HOCl


class FreeChlorineCSTR:
    """Stage 3 free chlorine state, integrated as a CSTR with bulk decay.

    Parameters
    ----------
    Cf_init_mgL:
        Initial free chlorine concentration.
    m_dot_cl_mg_s:
        Mass dosing rate at full-open valve (mg/s).
    k_b_per_s:
        Bulk first-order decay constant (1/s).
    Ka_HOCl:
        HOCl ⇌ H⁺ + OCl⁻ acid-dissociation constant.
        Default ≈ 2.9e-8 (pKa ≈ 7.5) at 25 °C.
    """

    __slots__ = ("_Cf", "m_dot_cl_mg_s", "k_b_per_s", "Ka_HOCl")

    def __init__(
        self,
        *,
        Cf_init_mgL: float = 0.4,
        m_dot_cl_mg_s: float = 3.0,
        k_b_per_s: float = 9.0e-4,
        Ka_HOCl: float = DEFAULT_KA_HOCL,
    ):
        if not _finite(Cf_init_mgL) or Cf_init_mgL < 0:
            raise ValueError(f"Cf_init_mgL must be ≥ 0, got {Cf_init_mgL!r}")
        if not _finite(m_dot_cl_mg_s) or m_dot_cl_mg_s < 0:
            raise ValueError(f"m_dot_cl_mg_s must be ≥ 0, got {m_dot_cl_mg_s!r}")
        if not _finite(k_b_per_s) or k_b_per_s < 0:
            raise ValueError(f"k_b_per_s must be ≥ 0, got {k_b_per_s!r}")
        if not _finite(Ka_HOCl) or Ka_HOCl <= 0:
            raise ValueError(f"Ka_HOCl must be > 0, got {Ka_HOCl!r}")
        self._Cf: float = clamp_chlorine_mgL(Cf_init_mgL)
        self.m_dot_cl_mg_s: float = m_dot_cl_mg_s
        self.k_b_per_s: float = k_b_per_s
        self.Ka_HOCl: float = Ka_HOCl

    @property
    def Cf_mgL(self) -> float:
        return self._Cf

    def step(
        self,
        *,
        dt_s: float,
        V_m3: float,
        Q_in_m3s: float,
        Cf_in_mgL: float,
        u_cl: float,
        H_local_molL: float,
    ) -> ChlorineStep:
        """Integrate one timestep using forward Euler.

        ``H_local_molL`` is the [H⁺] used for the HOCl/OCl⁻ partition. In the
        minimum-tier model this is the Stage 2 [H⁺] transported through the
        inter-stage pipe.
        """
        if not _finite(dt_s) or dt_s <= 0:
            raise ValueError(f"dt_s must be > 0, got {dt_s!r}")
        if not _finite(V_m3) or V_m3 <= 0:
            raise ValueError(f"V_m3 must be > 0, got {V_m3!r}")
        if not _finite(Q_in_m3s) or Q_in_m3s < 0:
            raise ValueError(f"Q_in_m3s must be ≥ 0, got {Q_in_m3s!r}")
        if not _finite(Cf_in_mgL) or Cf_in_mgL < 0:
            raise ValueError(f"Cf_in_mgL must be ≥ 0, got {Cf_in_mgL!r}")
        if not _finite(u_cl) or u_cl < 0 or u_cl > 1:
            raise ValueError(f"u_cl must be in [0, 1], got {u_cl!r}")
        if not _finite(H_local_molL) or H_local_molL <= 0:
            raise ValueError(f"H_local_molL must be > 0, got {H_local_molL!r}")

        V_L = V_m3 * 1000.0
        transport = (Q_in_m3s / V_m3) * (Cf_in_mgL - self._Cf)
        dose = (u_cl * self.m_dot_cl_mg_s) / V_L
        decay = self.k_b_per_s * self._Cf
        dCf_dt = transport + dose - decay
        Cf_new = clamp_chlorine_mgL(self._Cf + dt_s * dCf_dt)
        self._Cf = Cf_new

        a = alpha_hocl(H_local_molL, self.Ka_HOCl)
        HOCl = a * Cf_new
        OCl = (1.0 - a) * Cf_new
        return ChlorineStep(Cf_mgL=Cf_new, HOCl_mgL=HOCl, OCl_mgL=OCl, alpha_HOCl=a)

    def __repr__(self) -> str:
        return (
            f"FreeChlorineCSTR(Cf={self._Cf:.4f} mg/L, "
            f"m_dot={self.m_dot_cl_mg_s} mg/s, k_b={self.k_b_per_s} 1/s)"
        )


# ===========================================================================
# Buffered chemistry (alkalinity + chlorine demand)
# ===========================================================================

# Carbonate equilibrium constants at 25 °C.
# K1: H2CO3 ⇌ H⁺ + HCO3⁻
# K2: HCO3⁻ ⇌ H⁺ + CO3²⁻
# Kw: water autoionisation
DEFAULT_K1_CARB = 4.45e-7
DEFAULT_K2_CARB = 4.69e-11
DEFAULT_KW_WATER = 1.0e-14


def _carbonate_alpha(H: float, K1: float, K2: float) -> tuple[float, float]:
    """Return (α₁, α₂) — fractions of CT that are HCO3⁻ and CO3²⁻.

    Total carbonate is partitioned among H₂CO₃, HCO₃⁻ and CO₃²⁻ based on
    [H⁺]. Only HCO₃⁻ and CO₃²⁻ matter for alkalinity.
    """
    den = H * H + K1 * H + K1 * K2
    if den <= 0:
        return 0.0, 0.0
    a1 = (K1 * H) / den
    a2 = (K1 * K2) / den
    return a1, a2


def solve_pH_from_alkalinity(
    *, alk_eqL: float, CT_molL: float,
    K1: float = DEFAULT_K1_CARB,
    K2: float = DEFAULT_K2_CARB,
    Kw: float = DEFAULT_KW_WATER,
    iters: int = 60,
) -> tuple[float, float]:
    """Bisection in log-H space to find [H⁺] given alkalinity + total carbonate.

    Charge balance / alkalinity definition:
        Alk = [HCO₃⁻] + 2·[CO₃²⁻] + [OH⁻] − [H⁺]
            = α₁·CT  +  2·α₂·CT  +  Kw/H − H

    Returns (H_molL, pH).
    """
    if not _finite(alk_eqL):
        raise ValueError(f"alk_eqL must be finite, got {alk_eqL!r}")
    if not _finite(CT_molL) or CT_molL < 0:
        raise ValueError(f"CT_molL must be ≥ 0, got {CT_molL!r}")

    lo, hi = EPS_H_MOLL, H_MAX_MOLL
    for _ in range(iters):
        mid = math.sqrt(lo * hi)
        a1, a2 = _carbonate_alpha(mid, K1, K2)
        f = a1 * CT_molL + 2.0 * a2 * CT_molL + Kw / mid - mid - alk_eqL
        if f > 0:
            lo = mid
        else:
            hi = mid
    H = clamp_h(math.sqrt(lo * hi))
    return H, -math.log10(H)


@dataclass(frozen=True)
class BufferedHplusStep:
    H_molL: float
    pH: float
    alk_eqL: float
    CT_molL: float


class BufferedHplusCSTR:
    """Stage 2 buffered pH model: tracks alkalinity + total carbonate as
    state, derives [H⁺]/pH algebraically each step.

    State variables:
      * Alk (eq/L)  — alkalinity (acid-neutralising capacity)
      * CT  (mol/L) — total inorganic carbon

    Each step:
      1. Advect Alk and CT through the CSTR.
      2. Add base dose to Alk:  ΔAlk = (u_base · n_dot_base_mol_s · dt) / V_L.
      3. Solve carbonate equilibrium → [H⁺] → pH.

    The big advantage over :class:`HplusCSTR` is *buffering* — even with
    aggressive base injection, pH does not run away to 14 because adding
    base raises Alk while the carbonate buffer absorbs much of the change.
    This eliminates the pH spike seen with the unbuffered minimum-tier
    model under nominal dosing.
    """

    __slots__ = (
        "_alk", "_CT", "n_dot_base_mol_s", "K1", "K2", "Kw",
    )

    def __init__(
        self,
        *,
        alk_init_eqL: float = 2.0e-3,    # ≈ 100 mg/L as CaCO3 (typical drinking water)
        CT_init_molL: float = 2.0e-3,    # ≈ matched CT for buffered baseline
        n_dot_base_mol_s: float = 1.5e-5,
        K1: float = DEFAULT_K1_CARB,
        K2: float = DEFAULT_K2_CARB,
        Kw: float = DEFAULT_KW_WATER,
    ):
        if not _finite(alk_init_eqL):
            raise ValueError(f"alk_init_eqL must be finite, got {alk_init_eqL!r}")
        if not _finite(CT_init_molL) or CT_init_molL < 0:
            raise ValueError(f"CT_init_molL must be ≥ 0, got {CT_init_molL!r}")
        if not _finite(n_dot_base_mol_s) or n_dot_base_mol_s < 0:
            raise ValueError(f"n_dot_base_mol_s must be ≥ 0, got {n_dot_base_mol_s!r}")
        for k, v in (("K1", K1), ("K2", K2), ("Kw", Kw)):
            if not _finite(v) or v <= 0:
                raise ValueError(f"{k} must be > 0, got {v!r}")
        self._alk: float = alk_init_eqL
        self._CT: float = CT_init_molL
        self.n_dot_base_mol_s: float = n_dot_base_mol_s
        self.K1, self.K2, self.Kw = K1, K2, Kw

    @property
    def alk_eqL(self) -> float:
        return self._alk

    @property
    def CT_molL(self) -> float:
        return self._CT

    @property
    def pH(self) -> float:
        H, pH = solve_pH_from_alkalinity(
            alk_eqL=self._alk, CT_molL=self._CT,
            K1=self.K1, K2=self.K2, Kw=self.Kw,
        )
        return pH

    @property
    def H_molL(self) -> float:
        H, _ = solve_pH_from_alkalinity(
            alk_eqL=self._alk, CT_molL=self._CT,
            K1=self.K1, K2=self.K2, Kw=self.Kw,
        )
        return H

    def step(
        self,
        *,
        dt_s: float,
        V_m3: float,
        Q_in_m3s: float,
        alk_in_eqL: float,
        CT_in_molL: float,
        u_base: float,
    ) -> BufferedHplusStep:
        if not _finite(dt_s) or dt_s <= 0:
            raise ValueError(f"dt_s must be > 0, got {dt_s!r}")
        if not _finite(V_m3) or V_m3 <= 0:
            raise ValueError(f"V_m3 must be > 0, got {V_m3!r}")
        if not _finite(Q_in_m3s) or Q_in_m3s < 0:
            raise ValueError(f"Q_in_m3s must be ≥ 0, got {Q_in_m3s!r}")
        if not _finite(alk_in_eqL) or not _finite(CT_in_molL):
            raise ValueError("alk_in / CT_in must be finite")
        if not _finite(u_base) or u_base < 0 or u_base > 1:
            raise ValueError(f"u_base must be in [0, 1], got {u_base!r}")

        V_L = V_m3 * 1000.0
        # CSTR transport
        d_alk = (Q_in_m3s / V_m3) * (alk_in_eqL - self._alk)
        d_CT  = (Q_in_m3s / V_m3) * (CT_in_molL - self._CT)
        # Strong base raises alkalinity; CO2 stripping not modelled (would
        # decrease CT slowly). For the IDS simulator that detail is overkill.
        d_alk += (u_base * self.n_dot_base_mol_s) / V_L

        self._alk = max(0.0, self._alk + dt_s * d_alk)
        self._CT  = max(0.0, self._CT  + dt_s * d_CT)

        H, pH = solve_pH_from_alkalinity(
            alk_eqL=self._alk, CT_molL=self._CT,
            K1=self.K1, K2=self.K2, Kw=self.Kw,
        )
        return BufferedHplusStep(H_molL=H, pH=pH, alk_eqL=self._alk, CT_molL=self._CT)

    def __repr__(self) -> str:
        return (
            f"BufferedHplusCSTR(Alk={self._alk*1e3:.3f} meq/L, "
            f"CT={self._CT*1e3:.3f} mmol/L, pH={self.pH:.3f})"
        )


# ---------------------------------------------------------------------------
# Free chlorine + demand state
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ChlorineDemandStep:
    Cf_mgL: float
    D_mgL: float
    HOCl_mgL: float
    OCl_mgL: float
    alpha_HOCl: float


class FreeChlorineDemandCSTR:
    """Stage 3 free chlorine + reactive demand state.

    Adds a separate ``D`` (chlorine demand, mg/L) state to the CSTR. The
    bulk decay rate ``k_b`` is augmented by a demand-driven term
    ``k_d · Cf · D`` so chlorine consumed by reactive species is tracked
    separately from passive bulk decay. As D depletes (or upstream water
    has lower demand), chlorine response stabilises — eliminating the
    saw-tooth pattern seen with the unbuffered minimum-tier model.

    State equations:

        d[Cf]/dt = (Q/V)([Cf]_in − [Cf])
                 + (u_cl · m_dot)/V_L
                 − k_b · [Cf]
                 − k_d · [Cf] · D

        d[D]/dt  = (Q/V)([D]_in − [D])
                 − k_d · [Cf] · D

    A new water packet (high D_in) refills demand; reactions with HOCl/OCl⁻
    deplete it. The form is symmetric with respect to Cf, so the model
    does not unphysically generate Cl from D.
    """

    __slots__ = (
        "_Cf", "_D", "m_dot_cl_mg_s", "k_b_per_s", "k_d_LpermgPers", "Ka_HOCl",
    )

    def __init__(
        self,
        *,
        Cf_init_mgL: float = 0.4,
        D_init_mgL: float = 0.5,
        m_dot_cl_mg_s: float = 3.0,
        k_b_per_s: float = 9.0e-4,
        k_d_LpermgPers: float = 5.0e-4,   # bimolecular reaction rate
        Ka_HOCl: float = DEFAULT_KA_HOCL,
    ):
        for k, v in [
            ("Cf_init_mgL", Cf_init_mgL),
            ("D_init_mgL", D_init_mgL),
            ("m_dot_cl_mg_s", m_dot_cl_mg_s),
            ("k_b_per_s", k_b_per_s),
            ("k_d_LpermgPers", k_d_LpermgPers),
        ]:
            if not _finite(v) or v < 0:
                raise ValueError(f"{k} must be ≥ 0, got {v!r}")
        if not _finite(Ka_HOCl) or Ka_HOCl <= 0:
            raise ValueError(f"Ka_HOCl must be > 0, got {Ka_HOCl!r}")
        self._Cf = clamp_chlorine_mgL(Cf_init_mgL)
        self._D  = max(0.0, D_init_mgL)
        self.m_dot_cl_mg_s = m_dot_cl_mg_s
        self.k_b_per_s = k_b_per_s
        self.k_d_LpermgPers = k_d_LpermgPers
        self.Ka_HOCl = Ka_HOCl

    @property
    def Cf_mgL(self) -> float:
        return self._Cf

    @property
    def D_mgL(self) -> float:
        return self._D

    def step(
        self,
        *,
        dt_s: float,
        V_m3: float,
        Q_in_m3s: float,
        Cf_in_mgL: float,
        D_in_mgL: float,
        u_cl: float,
        H_local_molL: float,
    ) -> ChlorineDemandStep:
        if not _finite(dt_s) or dt_s <= 0:
            raise ValueError(f"dt_s must be > 0, got {dt_s!r}")
        if not _finite(V_m3) or V_m3 <= 0:
            raise ValueError(f"V_m3 must be > 0, got {V_m3!r}")
        if not _finite(Q_in_m3s) or Q_in_m3s < 0:
            raise ValueError(f"Q_in_m3s must be ≥ 0, got {Q_in_m3s!r}")
        if not _finite(Cf_in_mgL) or Cf_in_mgL < 0:
            raise ValueError(f"Cf_in_mgL must be ≥ 0, got {Cf_in_mgL!r}")
        if not _finite(D_in_mgL) or D_in_mgL < 0:
            raise ValueError(f"D_in_mgL must be ≥ 0, got {D_in_mgL!r}")
        if not _finite(u_cl) or u_cl < 0 or u_cl > 1:
            raise ValueError(f"u_cl must be in [0, 1], got {u_cl!r}")
        if not _finite(H_local_molL) or H_local_molL <= 0:
            raise ValueError(f"H_local_molL must be > 0, got {H_local_molL!r}")

        V_L = V_m3 * 1000.0
        reaction = self.k_d_LpermgPers * self._Cf * self._D

        transport_Cf = (Q_in_m3s / V_m3) * (Cf_in_mgL - self._Cf)
        transport_D  = (Q_in_m3s / V_m3) * (D_in_mgL  - self._D)
        dose = (u_cl * self.m_dot_cl_mg_s) / V_L
        bulk = self.k_b_per_s * self._Cf

        dCf_dt = transport_Cf + dose - bulk - reaction
        dD_dt  = transport_D  - reaction

        self._Cf = clamp_chlorine_mgL(self._Cf + dt_s * dCf_dt)
        self._D  = max(0.0, self._D + dt_s * dD_dt)

        a = alpha_hocl(H_local_molL, self.Ka_HOCl)
        return ChlorineDemandStep(
            Cf_mgL=self._Cf, D_mgL=self._D,
            HOCl_mgL=a * self._Cf, OCl_mgL=(1.0 - a) * self._Cf,
            alpha_HOCl=a,
        )

    def __repr__(self) -> str:
        return (
            f"FreeChlorineDemandCSTR(Cf={self._Cf:.4f}, D={self._D:.4f}, "
            f"k_b={self.k_b_per_s} 1/s, k_d={self.k_d_LpermgPers})"
        )


# Re-exported for convenience and symmetry with units.py
__all__ = [
    "HplusCSTR", "HplusStep",
    "FreeChlorineCSTR", "ChlorineStep",
    "BufferedHplusCSTR", "BufferedHplusStep",
    "FreeChlorineDemandCSTR", "ChlorineDemandStep",
    "solve_pH_from_alkalinity",
    "DEFAULT_KA_HOCL", "EPS_H_MOLL", "H_MAX_MOLL",
    "DEFAULT_K1_CARB", "DEFAULT_K2_CARB", "DEFAULT_KW_WATER",
]
