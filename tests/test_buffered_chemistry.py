"""Tests for the buffered chemistry refinements:
  - solve_pH_from_alkalinity
  - BufferedHplusCSTR — Stage 2 alkalinity-buffered pH
  - FreeChlorineDemandCSTR — Stage 3 free chlorine with demand state
"""
import math

import pytest

from sim.physics.chemistry import (
    DEFAULT_K1_CARB,
    DEFAULT_K2_CARB,
    BufferedHplusCSTR,
    BufferedHplusStep,
    ChlorineDemandStep,
    FreeChlorineDemandCSTR,
    solve_pH_from_alkalinity,
)
from sim.units import alpha_hocl, ph_to_h


# ---------------------------------------------------------------------------
# solve_pH_from_alkalinity
# ---------------------------------------------------------------------------

class TestSolvePH:
    def test_pure_water_zero_alk_zero_ct(self):
        H, pH = solve_pH_from_alkalinity(alk_eqL=0.0, CT_molL=0.0)
        assert pH == pytest.approx(7.0, abs=0.05)

    def test_typical_drinking_water(self):
        # Alk ≈ 2 meq/L, CT ≈ 2 mmol/L gives a roughly neutral pH
        H, pH = solve_pH_from_alkalinity(alk_eqL=2.0e-3, CT_molL=2.0e-3)
        assert 6.5 <= pH <= 9.0

    def test_higher_alk_higher_pH(self):
        # Adding alkalinity increases buffering capacity but also pH
        _, pH_low = solve_pH_from_alkalinity(alk_eqL=1.0e-3, CT_molL=2.0e-3)
        _, pH_high = solve_pH_from_alkalinity(alk_eqL=4.0e-3, CT_molL=2.0e-3)
        assert pH_high > pH_low

    def test_acidic_alk_negative(self):
        # Negative alkalinity → strong acid → low pH
        _, pH = solve_pH_from_alkalinity(alk_eqL=-1.0e-3, CT_molL=2.0e-3)
        assert pH < 4.0

    def test_pH_clamped_in_range(self):
        # Even for absurd inputs, pH ∈ [0, 14]
        for alk in [-1.0, +1.0]:
            _, pH = solve_pH_from_alkalinity(alk_eqL=alk, CT_molL=1.0e-3)
            assert 0.0 <= pH <= 14.0


# ---------------------------------------------------------------------------
# BufferedHplusCSTR
# ---------------------------------------------------------------------------

class TestBufferedHplusConstruction:
    def test_basic(self):
        h = BufferedHplusCSTR()
        assert h.alk_eqL == pytest.approx(2.0e-3, rel=1e-9)
        assert h.CT_molL == pytest.approx(2.0e-3, rel=1e-9)
        # pH should be near-neutral with these inputs
        assert 6.5 <= h.pH <= 9.0

    @pytest.mark.parametrize("alk", [math.nan, math.inf, -math.inf])
    def test_bad_alk_init(self, alk):
        with pytest.raises(ValueError):
            BufferedHplusCSTR(alk_init_eqL=alk)

    @pytest.mark.parametrize("ct", [-0.001, math.nan])
    def test_bad_CT_init(self, ct):
        with pytest.raises(ValueError):
            BufferedHplusCSTR(CT_init_molL=ct)


class TestBufferedHplusStep:
    def test_no_dose_no_flow_holds_state(self):
        h = BufferedHplusCSTR(alk_init_eqL=2.5e-3, CT_init_molL=2.0e-3)
        pH0 = h.pH
        for _ in range(100):
            h.step(
                dt_s=0.05, V_m3=0.5, Q_in_m3s=0.0,
                alk_in_eqL=2.5e-3, CT_in_molL=2.0e-3, u_base=0.0,
            )
        assert h.pH == pytest.approx(pH0, rel=1e-9)

    def test_no_pH_spike_under_aggressive_dose(self):
        """The whole point of the buffered model: a base dose is buffered by
        alkalinity, so pH does not run away to 14."""
        h = BufferedHplusCSTR(
            alk_init_eqL=2.0e-3, CT_init_molL=2.0e-3,
            n_dot_base_mol_s=1.5e-5,
        )
        # Run with continuous valve open and tiny tank — old model would
        # spike to pH 14 in seconds
        for _ in range(20000):  # 20 000 × 0.05 s = 1000 s = 16.7 min
            h.step(
                dt_s=0.05, V_m3=0.5, Q_in_m3s=0.0,
                alk_in_eqL=2.0e-3, CT_in_molL=2.0e-3, u_base=1.0,
            )
        # pH rises but does NOT hit 14
        assert h.pH < 12.0
        # Alkalinity has accumulated
        assert h.alk_eqL > 2.0e-3

    def test_inflow_drives_alk_to_inflow(self):
        h = BufferedHplusCSTR(alk_init_eqL=1.0e-3, CT_init_molL=2.0e-3)
        # τ = V/Q = 0.5/8e-4 = 625 s; run 5τ
        for _ in range(int(5 * 625 / 0.05)):
            h.step(
                dt_s=0.05, V_m3=0.5, Q_in_m3s=8e-4,
                alk_in_eqL=3.0e-3, CT_in_molL=2.0e-3, u_base=0.0,
            )
        assert h.alk_eqL == pytest.approx(3.0e-3, rel=1e-2)


# ---------------------------------------------------------------------------
# FreeChlorineDemandCSTR
# ---------------------------------------------------------------------------

class TestChlorineDemandConstruction:
    def test_basic(self):
        c = FreeChlorineDemandCSTR()
        assert c.Cf_mgL == pytest.approx(0.4, rel=1e-12)
        assert c.D_mgL == pytest.approx(0.5, rel=1e-12)

    @pytest.mark.parametrize("v", [-0.1, math.nan])
    def test_bad_init_Cf(self, v):
        with pytest.raises(ValueError):
            FreeChlorineDemandCSTR(Cf_init_mgL=v)

    @pytest.mark.parametrize("v", [-0.1, math.nan])
    def test_bad_init_D(self, v):
        with pytest.raises(ValueError):
            FreeChlorineDemandCSTR(D_init_mgL=v)


class TestChlorineDemandStep:
    def test_demand_consumes_chlorine(self):
        """With high D and no dose, Cf drops faster than bulk decay alone."""
        # Compare two cases: same Cf init, one with high D, one with D=0
        c_high = FreeChlorineDemandCSTR(
            Cf_init_mgL=1.0, D_init_mgL=2.0,
            k_b_per_s=0.0, k_d_LpermgPers=1e-3,
        )
        c_zero = FreeChlorineDemandCSTR(
            Cf_init_mgL=1.0, D_init_mgL=0.0,
            k_b_per_s=0.0, k_d_LpermgPers=1e-3,
        )
        for _ in range(2000):  # 100 s
            c_high.step(
                dt_s=0.05, V_m3=0.5, Q_in_m3s=0.0,
                Cf_in_mgL=0.0, D_in_mgL=0.0, u_cl=0.0, H_local_molL=1e-7,
            )
            c_zero.step(
                dt_s=0.05, V_m3=0.5, Q_in_m3s=0.0,
                Cf_in_mgL=0.0, D_in_mgL=0.0, u_cl=0.0, H_local_molL=1e-7,
            )
        assert c_high.Cf_mgL < c_zero.Cf_mgL
        # And D should have depleted
        assert c_high.D_mgL < 2.0

    def test_dose_replenishes_when_demand_low(self):
        c = FreeChlorineDemandCSTR(
            Cf_init_mgL=0.0, D_init_mgL=0.0,   # no demand
            m_dot_cl_mg_s=3.0, k_b_per_s=0.0, k_d_LpermgPers=0.0,
        )
        # 100 s of dose → ~0.6 mg/L (matches simple CSTR test)
        for _ in range(2000):
            c.step(
                dt_s=0.05, V_m3=0.5, Q_in_m3s=0.0,
                Cf_in_mgL=0.0, D_in_mgL=0.0, u_cl=1.0, H_local_molL=1e-7,
            )
        assert c.Cf_mgL == pytest.approx(0.6, rel=1e-3)

    def test_partition_matches_units(self):
        """HOCl/OCl⁻ partition equals the canonical helper byte-for-byte."""
        c = FreeChlorineDemandCSTR(Cf_init_mgL=1.0, k_b_per_s=0.0)
        for ph in [4.0, 6.5, 7.5, 9.0]:
            H = ph_to_h(ph)
            r = c.step(
                dt_s=0.05, V_m3=0.5, Q_in_m3s=0.0,
                Cf_in_mgL=0.0, D_in_mgL=0.0, u_cl=0.0, H_local_molL=H,
            )
            assert r.alpha_HOCl == pytest.approx(alpha_hocl(H), rel=1e-12)

    def test_clamped_at_zero(self):
        c = FreeChlorineDemandCSTR(
            Cf_init_mgL=0.001, D_init_mgL=10.0,
            k_b_per_s=10.0, k_d_LpermgPers=1.0,
        )
        for _ in range(100):
            c.step(
                dt_s=0.05, V_m3=0.5, Q_in_m3s=0.0,
                Cf_in_mgL=0.0, D_in_mgL=0.0, u_cl=0.0, H_local_molL=1e-7,
            )
        assert c.Cf_mgL >= 0.0
        assert c.D_mgL >= 0.0


# ---------------------------------------------------------------------------
# Result dataclasses are frozen
# ---------------------------------------------------------------------------

class TestResultDataclasses:
    def test_buffered_step_frozen(self):
        h = BufferedHplusCSTR()
        r = h.step(
            dt_s=0.05, V_m3=0.5, Q_in_m3s=0.0,
            alk_in_eqL=2e-3, CT_in_molL=2e-3, u_base=0.0,
        )
        from dataclasses import FrozenInstanceError
        with pytest.raises(FrozenInstanceError):
            r.pH = 99.0  # type: ignore[misc]

    def test_demand_step_frozen(self):
        c = FreeChlorineDemandCSTR()
        r = c.step(
            dt_s=0.05, V_m3=0.5, Q_in_m3s=0.0,
            Cf_in_mgL=0.0, D_in_mgL=0.0, u_cl=0.0, H_local_molL=1e-7,
        )
        from dataclasses import FrozenInstanceError
        with pytest.raises(FrozenInstanceError):
            r.Cf_mgL = 99.0  # type: ignore[misc]
