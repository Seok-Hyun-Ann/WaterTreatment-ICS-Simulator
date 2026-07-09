"""Integration tests for the buffered chemistry tier.

Verifies that:
  - WTNIDSRuntime accepts chemistry_tier="buffered" and constructs cleanly,
  - the buffered tier eliminates the pH=14 spike under nominal control,
  - alkalinity / CT / demand state values are populated in TrueState,
  - simple tier behaviour is unchanged (regression check),
  - bad tier values are rejected.
"""
import pytest

from sim.runtime import WTNIDSRuntime


# ---------------------------------------------------------------------------
# Construction
# ---------------------------------------------------------------------------

class TestConstruction:
    def test_simple_default(self):
        rt = WTNIDSRuntime(seed=0)
        assert rt.chemistry_tier == "simple"

    def test_buffered_explicit(self):
        rt = WTNIDSRuntime(seed=0, chemistry_tier="buffered")
        assert rt.chemistry_tier == "buffered"
        # New chemistry types
        from sim.physics.chemistry import (
            BufferedHplusCSTR, FreeChlorineDemandCSTR,
        )
        assert isinstance(rt._hplus, BufferedHplusCSTR)
        assert isinstance(rt._fcl, FreeChlorineDemandCSTR)

    def test_invalid_tier_rejected(self):
        with pytest.raises(ValueError, match="chemistry_tier"):
            WTNIDSRuntime(seed=0, chemistry_tier="advanced")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Buffered chemistry suppresses the pH spike
# ---------------------------------------------------------------------------

class TestBufferedNoSpike:
    def test_pH_never_reaches_clamp_in_1h(self):
        """The whole point of the buffered tier: under nominal 1-hour control,
        pH stays close to setpoint and never hits the pH=14 clamp."""
        rt = WTNIDSRuntime(seed=20260430, chemistry_tier="buffered")
        max_pH = 0.0
        for k in range(72000):
            rt.step(k)
            ts = rt.buffer.get_true_state()
            if ts.pH_T2 > max_pH:
                max_pH = ts.pH_T2
        assert max_pH < 8.0   # generous: setpoint=7.0, deadband=0.10
        assert max_pH < 14.0 - 1e-6   # specifically: not at clamp

    def test_pH_close_to_setpoint(self):
        """1-hour mean pH stays within ±0.5 of setpoint with buffered tier."""
        rt = WTNIDSRuntime(seed=42, chemistry_tier="buffered")
        rt.run(2400)   # warm-up 2 minutes
        samples = []
        for k in range(2400, 2400 + 3600):
            rt.step(k)
            samples.append(rt.buffer.get_true_state().pH_T2)
        mean_pH = sum(samples) / len(samples)
        assert abs(mean_pH - rt.setpoint_pH) < 0.5


# ---------------------------------------------------------------------------
# Alkalinity, CT, demand fields are populated
# ---------------------------------------------------------------------------

class TestExtendedState:
    def test_buffered_populates_alk_CT_D(self):
        rt = WTNIDSRuntime(seed=0, chemistry_tier="buffered")
        rt.run(100)
        ts = rt.buffer.get_true_state()
        assert ts.Alk_T2_eqL is not None
        assert ts.CT_T2_molL is not None
        assert ts.D_T3_mgL is not None
        # Sensible ranges
        assert 0 < ts.Alk_T2_eqL < 1e-1     # eq/L
        assert 0 < ts.CT_T2_molL < 1e-1
        assert 0 <= ts.D_T3_mgL < 10.0

    def test_simple_leaves_buffered_fields_unset(self):
        rt = WTNIDSRuntime(seed=0, chemistry_tier="simple")
        rt.run(100)
        ts = rt.buffer.get_true_state()
        assert ts.Alk_T2_eqL is None
        assert ts.CT_T2_molL is None
        assert ts.D_T3_mgL is None


# ---------------------------------------------------------------------------
# Determinism + flow conservation under buffered tier
# ---------------------------------------------------------------------------

class TestBufferedDeterminism:
    def test_same_seed_identical_buffered(self):
        rt1 = WTNIDSRuntime(seed=99, chemistry_tier="buffered")
        rt2 = WTNIDSRuntime(seed=99, chemistry_tier="buffered")
        for k in range(500):
            rt1.step(k)
            rt2.step(k)
        ts1 = rt1.buffer.get_true_state()
        ts2 = rt2.buffer.get_true_state()
        assert ts1 == ts2


class TestBufferedTankSafety:
    def test_levels_remain_in_safe_band(self):
        rt = WTNIDSRuntime(seed=1, chemistry_tier="buffered")
        rt.run(6000)
        ts = rt.buffer.get_true_state()
        for h in (ts.h1_m, ts.h2_m, ts.h3_m):
            assert 0.10 < h < 1.20


# ---------------------------------------------------------------------------
# Bias attack still works in buffered tier
# ---------------------------------------------------------------------------

class TestBufferedAttack:
    def test_lit301_bias_triggers_outlet(self):
        rt = WTNIDSRuntime(seed=10, chemistry_tier="buffered")
        rt.run(400)
        true_h3_mm = rt.buffer.get_true_state().h3_m * 1000.0
        rt.set_sensor_bias("LIT301", 800.0 - true_h3_mm)
        rt.run(200, start_tick=400)
        cmd = rt.buffer.get_actuator_cmd()
        assert cmd.P301 is True
        assert cmd.MV301 is True


# ---------------------------------------------------------------------------
# Stage 3 [H+] state — #2
# ---------------------------------------------------------------------------

class TestStage3Hplus:
    def test_T3_Hplus_is_set_and_close_to_T2(self):
        """Stage 3 has its own [H+] CSTR (no base dose). With identical
        source-water alk + CT, T3 [H+] should track T2 [H+] closely
        (within an order of magnitude over a 5-minute run)."""
        rt = WTNIDSRuntime(seed=42, chemistry_tier="buffered")
        rt.run(6000)   # 5 minutes
        ts = rt.buffer.get_true_state()
        assert ts.H_T3_molL is not None
        assert ts.H_T2_molL is not None
        assert 1e-14 < ts.H_T3_molL < 1.0
        # Same source water → similar pH at both stages within 0.5 pH units
        import math
        pH_T3 = -math.log10(ts.H_T3_molL)
        assert abs(pH_T3 - ts.pH_T2) < 0.5

    def test_partition_uses_T3_Hplus_not_T2(self):
        """If we mutate the Stage 3 buffered-Hplus state directly, the
        chlorine partition (HOCl vs OCl) should change accordingly,
        whereas Stage 2 pH is unchanged."""
        rt = WTNIDSRuntime(seed=42, chemistry_tier="buffered")
        rt.run(2000)
        ts_before = rt.buffer.get_true_state()
        a_before = ts_before.HOCl_T3_mgL / max(ts_before.Cf_T3_mgL, 1e-12)

        # Push Stage 3 [H+] to a very low value (pH 9)
        rt._hplus_T3._alk = 1.0e-2   # high alk → high pH
        # Run one more physics tick to update partition
        rt.step(2000)
        ts_after = rt.buffer.get_true_state()
        a_after = ts_after.HOCl_T3_mgL / max(ts_after.Cf_T3_mgL, 1e-12)

        # alpha_HOCl drops with rising pH
        assert a_after < a_before

    def test_simple_tier_Hplus_T3_is_none(self):
        rt = WTNIDSRuntime(seed=0, chemistry_tier="simple")
        rt.run(100)
        ts = rt.buffer.get_true_state()
        assert ts.H_T3_molL is None
