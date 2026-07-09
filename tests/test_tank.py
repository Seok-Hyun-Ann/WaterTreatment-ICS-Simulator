"""Tests for sim/physics/tank.py — volume-state tank CSTR."""
import math

import pytest

from sim.physics.tank import Tank, TankStep


# ---------------------------------------------------------------------------
# Construction
# ---------------------------------------------------------------------------

class TestConstruction:
    def test_basic(self):
        t = Tank(area_m2=1.5, height_max_m=1.0, V_init_m3=0.75)
        assert t.area_m2 == 1.5
        assert t.height_max_m == 1.0
        assert t.V_max_m3 == 1.5 * 1.0
        assert t.V_m3 == 0.75
        assert t.h_m == 0.5

    def test_zero_volume_init(self):
        t = Tank(area_m2=2.0, height_max_m=0.5, V_init_m3=0.0)
        assert t.V_m3 == 0.0
        assert t.h_m == 0.0

    def test_full_init(self):
        t = Tank(area_m2=2.0, height_max_m=1.0, V_init_m3=2.0)
        assert t.V_m3 == 2.0
        assert t.h_m == 1.0

    @pytest.mark.parametrize("area", [0, -1, math.nan, math.inf])
    def test_bad_area_rejected(self, area):
        with pytest.raises(ValueError):
            Tank(area_m2=area, height_max_m=1.0, V_init_m3=0.5)

    @pytest.mark.parametrize("h_max", [0, -1, math.nan, math.inf])
    def test_bad_height_max_rejected(self, h_max):
        with pytest.raises(ValueError):
            Tank(area_m2=1.0, height_max_m=h_max, V_init_m3=0.5)

    @pytest.mark.parametrize("V_init", [-0.001, 1.6, math.nan, math.inf])
    def test_bad_volume_init_rejected(self, V_init):
        with pytest.raises(ValueError):
            Tank(area_m2=1.5, height_max_m=1.0, V_init_m3=V_init)


# ---------------------------------------------------------------------------
# Mass balance
# ---------------------------------------------------------------------------

class TestMassBalance:
    def test_steady_state_no_flow(self):
        t = Tank(area_m2=1.5, height_max_m=1.0, V_init_m3=0.75)
        for _ in range(100):
            r = t.step(dt_s=0.05, q_in_m3s=0.0, q_out_m3s=0.0)
        assert t.V_m3 == 0.75
        assert r.overflowed is False
        assert r.underflowed is False

    def test_balanced_flow_holds_volume(self):
        t = Tank(area_m2=1.5, height_max_m=1.0, V_init_m3=0.5)
        for _ in range(200):
            t.step(dt_s=0.05, q_in_m3s=8e-4, q_out_m3s=8e-4)
        assert t.V_m3 == pytest.approx(0.5, rel=1e-12)

    def test_filling_rate_correct(self):
        # 1.0e-3 m³/s in, 0 out → in 100 s tank gains 0.1 m³
        t = Tank(area_m2=1.5, height_max_m=1.0, V_init_m3=0.1)
        for _ in range(100):
            t.step(dt_s=1.0, q_in_m3s=1e-3, q_out_m3s=0.0)
        assert t.V_m3 == pytest.approx(0.2, rel=1e-12)
        assert t.h_m == pytest.approx(0.2 / 1.5, rel=1e-12)

    def test_emptying_rate_correct(self):
        t = Tank(area_m2=1.5, height_max_m=1.0, V_init_m3=0.5)
        for _ in range(100):
            t.step(dt_s=1.0, q_in_m3s=0.0, q_out_m3s=1e-3)
        assert t.V_m3 == pytest.approx(0.4, rel=1e-12)


# ---------------------------------------------------------------------------
# Boundary clipping & flags
# ---------------------------------------------------------------------------

class TestBoundaries:
    def test_overflow_clipped(self):
        # Tank near full, pump in 0.1 m³/s for 10 s → would overflow
        t = Tank(area_m2=1.0, height_max_m=1.0, V_init_m3=0.95)
        r = t.step(dt_s=10.0, q_in_m3s=0.1, q_out_m3s=0.0)
        assert r.overflowed is True
        assert r.underflowed is False
        assert t.V_m3 == 1.0
        assert r.V_m3 == 1.0
        # Outflow command was 0; the result reports the *commanded* outflow.
        assert r.q_out_clipped_m3s == 0.0

    def test_underflow_clipped(self):
        # Empty tank with outflow demand → q_out is back-corrected to zero
        t = Tank(area_m2=1.0, height_max_m=1.0, V_init_m3=0.0)
        r = t.step(dt_s=1.0, q_in_m3s=0.0, q_out_m3s=1e-3)
        assert r.underflowed is True
        assert r.overflowed is False
        assert t.V_m3 == 0.0
        # Effective outflow was zero (nothing to draw)
        assert r.q_out_clipped_m3s == 0.0

    def test_partial_underflow_uses_available_volume(self):
        # 0.005 m³ in tank, demand 0.01 m³/s for 1 s → can only deliver 0.005
        # plus inflow during that second.
        t = Tank(area_m2=1.0, height_max_m=1.0, V_init_m3=0.005)
        r = t.step(dt_s=1.0, q_in_m3s=0.0, q_out_m3s=0.01)
        assert r.underflowed is True
        # q_out_eff = q_in + V_old/dt = 0 + 0.005/1 = 0.005
        assert r.q_out_clipped_m3s == pytest.approx(0.005, rel=1e-12)
        assert t.V_m3 == 0.0

    def test_underflow_with_inflow(self):
        # If inflow matches the demanded outflow, the tank just stays at 0.
        t = Tank(area_m2=1.0, height_max_m=1.0, V_init_m3=0.0)
        r = t.step(dt_s=1.0, q_in_m3s=1e-3, q_out_m3s=1e-3)
        assert t.V_m3 == 0.0
        # Net is zero; technically not underflow because we don't go below 0.
        assert r.underflowed is False
        assert r.q_out_clipped_m3s == 1e-3

    def test_no_overflow_when_exactly_full(self):
        t = Tank(area_m2=1.0, height_max_m=1.0, V_init_m3=0.5)
        r = t.step(dt_s=1.0, q_in_m3s=0.5, q_out_m3s=0.0)
        assert t.V_m3 == 1.0
        assert r.overflowed is False  # exactly at V_max, not over


# ---------------------------------------------------------------------------
# Step argument validation
# ---------------------------------------------------------------------------

class TestStepValidation:
    def test_dt_must_be_positive(self):
        t = Tank(area_m2=1.0, height_max_m=1.0, V_init_m3=0.5)
        with pytest.raises(ValueError):
            t.step(dt_s=0.0, q_in_m3s=0, q_out_m3s=0)
        with pytest.raises(ValueError):
            t.step(dt_s=-1.0, q_in_m3s=0, q_out_m3s=0)
        with pytest.raises(ValueError):
            t.step(dt_s=math.nan, q_in_m3s=0, q_out_m3s=0)

    def test_flows_must_be_finite(self):
        t = Tank(area_m2=1.0, height_max_m=1.0, V_init_m3=0.5)
        with pytest.raises(ValueError):
            t.step(dt_s=0.05, q_in_m3s=math.inf, q_out_m3s=0)
        with pytest.raises(ValueError):
            t.step(dt_s=0.05, q_in_m3s=0, q_out_m3s=math.nan)


# ---------------------------------------------------------------------------
# Determinism
# ---------------------------------------------------------------------------

class TestDeterminism:
    def test_same_inputs_same_outputs(self):
        t1 = Tank(area_m2=1.5, height_max_m=1.0, V_init_m3=0.5)
        t2 = Tank(area_m2=1.5, height_max_m=1.0, V_init_m3=0.5)
        for _ in range(500):
            r1 = t1.step(dt_s=0.05, q_in_m3s=8e-4, q_out_m3s=7e-4)
            r2 = t2.step(dt_s=0.05, q_in_m3s=8e-4, q_out_m3s=7e-4)
            assert r1 == r2
            assert t1.V_m3 == t2.V_m3


# ---------------------------------------------------------------------------
# Returned dataclass shape
# ---------------------------------------------------------------------------

class TestTankStep:
    def test_is_frozen_dataclass(self):
        t = Tank(area_m2=1.0, height_max_m=1.0, V_init_m3=0.5)
        r = t.step(dt_s=0.05, q_in_m3s=0, q_out_m3s=0)
        assert isinstance(r, TankStep)
        from dataclasses import FrozenInstanceError
        with pytest.raises(FrozenInstanceError):
            r.V_m3 = 99.0  # type: ignore[misc]

    def test_height_consistency(self):
        t = Tank(area_m2=2.0, height_max_m=1.0, V_init_m3=0.0)
        r = t.step(dt_s=1.0, q_in_m3s=1.0, q_out_m3s=0.0)  # +1 m³ over 1 s
        assert r.V_m3 == 1.0
        assert r.h_m == 0.5  # 1 m³ in 2 m² area = 0.5 m
        assert t.h_m == 0.5
