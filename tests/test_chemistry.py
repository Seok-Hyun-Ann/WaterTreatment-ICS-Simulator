"""Tests for sim/physics/chemistry.py — [H+] CSTR + free Cl CSTR."""
import math

import pytest

from sim.physics.chemistry import (
    ChlorineStep,
    DEFAULT_KA_HOCL,
    EPS_H_MOLL,
    FreeChlorineCSTR,
    HplusCSTR,
    HplusStep,
)
from sim.units import alpha_hocl, ph_to_h


# ---------------------------------------------------------------------------
# HplusCSTR — construction
# ---------------------------------------------------------------------------

class TestHplusConstruction:
    def test_default_neutral(self):
        h = HplusCSTR()
        assert h.H_molL == pytest.approx(1e-7, rel=1e-12)
        assert h.pH == pytest.approx(7.0, rel=1e-12)

    def test_custom_init(self):
        h = HplusCSTR(H_init_molL=ph_to_h(6.5), n_dot_base_mol_s=2e-5)
        assert h.pH == pytest.approx(6.5, rel=1e-9)
        assert h.n_dot_base_mol_s == 2e-5

    @pytest.mark.parametrize("H", [0, -1, math.nan, math.inf])
    def test_bad_H_init(self, H):
        with pytest.raises(ValueError):
            HplusCSTR(H_init_molL=H)

    @pytest.mark.parametrize("n", [-1.0, math.nan, math.inf])
    def test_bad_n_dot(self, n):
        with pytest.raises(ValueError):
            HplusCSTR(n_dot_base_mol_s=n)


# ---------------------------------------------------------------------------
# HplusCSTR — step
# ---------------------------------------------------------------------------

class TestHplusStep:
    def test_no_dose_no_flow_holds_state(self):
        h = HplusCSTR(H_init_molL=ph_to_h(6.5))
        H0 = h.H_molL
        for _ in range(100):
            h.step(
                dt_s=0.05, V_m3=0.5, Q_in_m3s=0.0,
                H_in_molL=ph_to_h(6.5), u_base=0.0,
            )
        # No transport, no dose → H stays put
        assert h.H_molL == pytest.approx(H0, rel=1e-12)

    def test_inflow_drives_to_inflow_concentration(self):
        # H_in = 1e-6 (pH 6), tank starts at 1e-7 (pH 7), u_base=0
        # CSTR time constant τ = V/Q = 0.5 / 8e-4 = 625 s.
        # Run for 5τ to get near-exact convergence.
        h = HplusCSTR(H_init_molL=1e-7)
        n_steps = int(round(5 * 625 / 0.05))   # ~62500 steps
        for _ in range(n_steps):
            h.step(
                dt_s=0.05, V_m3=0.5, Q_in_m3s=8e-4,
                H_in_molL=1e-6, u_base=0.0,
            )
        assert h.H_molL == pytest.approx(1e-6, rel=1e-2)

    def test_base_dose_lowers_h(self):
        """With base dosing on, [H⁺] should decrease (pH rises)."""
        h = HplusCSTR(H_init_molL=ph_to_h(6.5), n_dot_base_mol_s=1.5e-5)
        ph_start = h.pH
        for _ in range(2000):
            h.step(
                dt_s=0.05, V_m3=0.5, Q_in_m3s=8e-4,
                H_in_molL=ph_to_h(6.5), u_base=1.0,
            )
        # Dose pushes pH up
        assert h.pH > ph_start + 0.5

    def test_base_dose_clamped_to_eps_floor(self):
        """Even with absurd dosing, [H⁺] must not go below EPS_H_MOLL."""
        h = HplusCSTR(H_init_molL=1e-7, n_dot_base_mol_s=1e3)  # huge
        for _ in range(100):
            h.step(
                dt_s=0.05, V_m3=0.001, Q_in_m3s=0.0,
                H_in_molL=1e-7, u_base=1.0,
            )
        assert h.H_molL >= EPS_H_MOLL
        assert h.pH <= 14.0 + 1e-12

    def test_partial_valve_proportional(self):
        # 50 % valve should produce roughly half the dose effect
        h_full = HplusCSTR(H_init_molL=1e-7, n_dot_base_mol_s=2e-5)
        h_half = HplusCSTR(H_init_molL=1e-7, n_dot_base_mol_s=2e-5)
        for _ in range(50):
            h_full.step(
                dt_s=0.05, V_m3=0.5, Q_in_m3s=0.0,
                H_in_molL=1e-7, u_base=1.0,
            )
            h_half.step(
                dt_s=0.05, V_m3=0.5, Q_in_m3s=0.0,
                H_in_molL=1e-7, u_base=0.5,
            )
        # At small Δt the H decrease is roughly linear in u_base; full > half
        # in pH change.
        dpH_full = h_full.pH - 7.0
        dpH_half = h_half.pH - 7.0
        assert dpH_full > dpH_half > 0

    @pytest.mark.parametrize("u", [-0.01, 1.01, math.nan, math.inf])
    def test_bad_u_rejected(self, u):
        h = HplusCSTR()
        with pytest.raises(ValueError):
            h.step(dt_s=0.05, V_m3=0.5, Q_in_m3s=0, H_in_molL=1e-7, u_base=u)

    def test_zero_volume_rejected(self):
        h = HplusCSTR()
        with pytest.raises(ValueError):
            h.step(dt_s=0.05, V_m3=0, Q_in_m3s=0, H_in_molL=1e-7, u_base=0)


# ---------------------------------------------------------------------------
# FreeChlorineCSTR — construction
# ---------------------------------------------------------------------------

class TestChlorineConstruction:
    def test_default(self):
        c = FreeChlorineCSTR()
        assert c.Cf_mgL == pytest.approx(0.4, rel=1e-12)
        assert c.Ka_HOCl == DEFAULT_KA_HOCL

    @pytest.mark.parametrize("v", [-0.1, math.nan, math.inf])
    def test_bad_init_Cf(self, v):
        with pytest.raises(ValueError):
            FreeChlorineCSTR(Cf_init_mgL=v)

    @pytest.mark.parametrize("v", [-1, math.nan])
    def test_bad_dose(self, v):
        with pytest.raises(ValueError):
            FreeChlorineCSTR(m_dot_cl_mg_s=v)

    @pytest.mark.parametrize("v", [-1e-3, math.nan])
    def test_bad_decay(self, v):
        with pytest.raises(ValueError):
            FreeChlorineCSTR(k_b_per_s=v)

    @pytest.mark.parametrize("v", [0, -1e-8, math.nan])
    def test_bad_Ka(self, v):
        with pytest.raises(ValueError):
            FreeChlorineCSTR(Ka_HOCl=v)


# ---------------------------------------------------------------------------
# FreeChlorineCSTR — step
# ---------------------------------------------------------------------------

class TestChlorineStep:
    def test_decay_only(self):
        # No flow, no dose; chlorine decays exponentially
        c = FreeChlorineCSTR(Cf_init_mgL=1.0, k_b_per_s=1e-3)
        # τ = 1/k_b = 1000 s. After 1000 s expect Cf ≈ 1.0/e
        for _ in range(20000):
            c.step(
                dt_s=0.05, V_m3=0.5, Q_in_m3s=0.0,
                Cf_in_mgL=0.0, u_cl=0.0, H_local_molL=1e-7,
            )
        # 20000 * 0.05 = 1000 s
        assert c.Cf_mgL == pytest.approx(1.0 / math.e, abs=2e-3)

    def test_dose_raises_concentration(self):
        c = FreeChlorineCSTR(Cf_init_mgL=0.0, m_dot_cl_mg_s=3.0, k_b_per_s=0.0)
        # No decay, no inflow concentration; dose only
        for _ in range(2000):
            c.step(
                dt_s=0.05, V_m3=0.5, Q_in_m3s=0.0,
                Cf_in_mgL=0.0, u_cl=1.0, H_local_molL=1e-7,
            )
        # Tank volume 0.5 m³ = 500 L. dose rate 3 mg/s ⇒ 0.006 mg/L/s
        # over 100 s → 0.6 mg/L
        assert c.Cf_mgL == pytest.approx(0.6, rel=1e-3)

    def test_inflow_concentration_drives_state(self):
        c = FreeChlorineCSTR(Cf_init_mgL=0.0, k_b_per_s=0.0)
        # CSTR τ = V/Q = 0.5/8e-4 = 625 s. Run 5τ = 3125 s for ~99 % convergence.
        n_steps = int(round(5 * 625 / 0.05))   # ~62500 steps
        for _ in range(n_steps):
            c.step(
                dt_s=0.05, V_m3=0.5, Q_in_m3s=8e-4,
                Cf_in_mgL=0.5, u_cl=0.0, H_local_molL=1e-7,
            )
        assert c.Cf_mgL == pytest.approx(0.5, rel=1e-2)

    def test_decays_to_essentially_zero(self):
        # Aggressive decay (k_b=10 1/s, τ=0.1 s); after 100 × 0.05 s = 5 s = 50τ
        # the concentration must be vanishingly small (and never negative).
        c = FreeChlorineCSTR(Cf_init_mgL=0.001, k_b_per_s=10.0)
        for _ in range(100):
            c.step(
                dt_s=0.05, V_m3=0.5, Q_in_m3s=0.0,
                Cf_in_mgL=0.0, u_cl=0.0, H_local_molL=1e-7,
            )
        assert c.Cf_mgL >= 0.0
        assert c.Cf_mgL < 1e-20

    def test_no_negative_values_under_aggressive_decay(self):
        # If decay overshoots in a single step (k_b·dt > 1), Cf must clamp
        # to >= 0, never become negative.
        c = FreeChlorineCSTR(Cf_init_mgL=0.5, k_b_per_s=100.0)
        for _ in range(50):
            c.step(
                dt_s=0.05, V_m3=0.5, Q_in_m3s=0.0,
                Cf_in_mgL=0.0, u_cl=0.0, H_local_molL=1e-7,
            )
            assert c.Cf_mgL >= 0.0

    def test_partition_low_ph_all_hocl(self):
        c = FreeChlorineCSTR(Cf_init_mgL=1.0, k_b_per_s=0.0)
        r = c.step(
            dt_s=0.05, V_m3=0.5, Q_in_m3s=0.0,
            Cf_in_mgL=0.0, u_cl=0.0, H_local_molL=ph_to_h(4.0),
        )
        # Almost all HOCl
        assert r.alpha_HOCl == pytest.approx(1.0, abs=1e-3)
        assert r.HOCl_mgL == pytest.approx(r.Cf_mgL, abs=1e-3)
        assert r.OCl_mgL == pytest.approx(0.0, abs=1e-3)

    def test_partition_high_ph_all_ocl(self):
        c = FreeChlorineCSTR(Cf_init_mgL=1.0, k_b_per_s=0.0)
        r = c.step(
            dt_s=0.05, V_m3=0.5, Q_in_m3s=0.0,
            Cf_in_mgL=0.0, u_cl=0.0, H_local_molL=ph_to_h(11.0),
        )
        assert r.alpha_HOCl < 0.005
        assert r.OCl_mgL == pytest.approx(r.Cf_mgL, abs=1e-3)

    def test_partition_at_pka_is_half(self):
        c = FreeChlorineCSTR(Cf_init_mgL=2.0, k_b_per_s=0.0, Ka_HOCl=DEFAULT_KA_HOCL)
        pKa = -math.log10(DEFAULT_KA_HOCL)
        r = c.step(
            dt_s=0.05, V_m3=0.5, Q_in_m3s=0.0,
            Cf_in_mgL=0.0, u_cl=0.0, H_local_molL=ph_to_h(pKa),
        )
        assert r.alpha_HOCl == pytest.approx(0.5, abs=1e-6)
        assert r.HOCl_mgL == pytest.approx(r.OCl_mgL, abs=1e-6)
        assert r.HOCl_mgL + r.OCl_mgL == pytest.approx(r.Cf_mgL, rel=1e-12)

    def test_partition_matches_units_helper(self):
        """The chemistry-side partition must equal units.alpha_hocl exactly."""
        c = FreeChlorineCSTR(Cf_init_mgL=1.0, k_b_per_s=0.0)
        for ph in [4.0, 6.5, 7.5, 8.5, 11.0]:
            H = ph_to_h(ph)
            r = c.step(
                dt_s=0.05, V_m3=0.5, Q_in_m3s=0.0,
                Cf_in_mgL=0.0, u_cl=0.0, H_local_molL=H,
            )
            expected = alpha_hocl(H, DEFAULT_KA_HOCL)
            assert r.alpha_HOCl == pytest.approx(expected, rel=1e-12)

    @pytest.mark.parametrize("u", [-0.01, 1.01, math.nan])
    def test_bad_u_rejected(self, u):
        c = FreeChlorineCSTR()
        with pytest.raises(ValueError):
            c.step(
                dt_s=0.05, V_m3=0.5, Q_in_m3s=0.0,
                Cf_in_mgL=0.0, u_cl=u, H_local_molL=1e-7,
            )

    def test_bad_H_local_rejected(self):
        c = FreeChlorineCSTR()
        with pytest.raises(ValueError):
            c.step(
                dt_s=0.05, V_m3=0.5, Q_in_m3s=0.0,
                Cf_in_mgL=0.0, u_cl=0.0, H_local_molL=0.0,
            )


# ---------------------------------------------------------------------------
# Result dataclasses
# ---------------------------------------------------------------------------

class TestResultDataclasses:
    def test_hplus_step_frozen(self):
        h = HplusCSTR()
        r = h.step(dt_s=0.05, V_m3=0.5, Q_in_m3s=0, H_in_molL=1e-7, u_base=0)
        from dataclasses import FrozenInstanceError
        with pytest.raises(FrozenInstanceError):
            r.H_molL = 99.0  # type: ignore[misc]

    def test_chlorine_step_frozen(self):
        c = FreeChlorineCSTR()
        r = c.step(
            dt_s=0.05, V_m3=0.5, Q_in_m3s=0,
            Cf_in_mgL=0, u_cl=0, H_local_molL=1e-7,
        )
        from dataclasses import FrozenInstanceError
        with pytest.raises(FrozenInstanceError):
            r.Cf_mgL = 99.0  # type: ignore[misc]
