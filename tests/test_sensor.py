"""Tests for sim/physics/sensor.py — sensor dynamics + sample-and-hold."""
import math

import numpy as np
import pytest

from sim.physics.sensor import (
    DEFAULT_SENSOR_SPECS,
    SENSOR_NAMES,
    SensorBank,
    SensorSpec,
)
from sim.schema import MeasuredState, SensorInternalState, TrueState


def make_true_state(
    *,
    tick: int = 0,
    h1: float = 0.5,
    h2: float = 0.45,
    h3: float = 0.55,
    pH: float = 7.0,
    Cf: float = 0.4,
    q_in: float = 8e-4,
    q12: float = 7e-4,
    qout: float = 8e-4,
) -> TrueState:
    return TrueState(
        tick=tick, sim_time_s=tick * 0.05,
        V1_m3=h1 * 1.5, V2_m3=h2 * 1.5, V3_m3=h3 * 1.8,
        h1_m=h1, h2_m=h2, h3_m=h3,
        q_in_m3s=q_in, q12_m3s=q12, q23_m3s=q12, qout_m3s=qout,
        H_T2_molL=10.0 ** -pH, pH_T2=pH,
        Cf_T3_mgL=Cf, HOCl_T3_mgL=Cf * 0.7, OCl_T3_mgL=Cf * 0.3,
    )


# ---------------------------------------------------------------------------
# SensorSpec validation
# ---------------------------------------------------------------------------

class TestSensorSpec:
    def test_basic(self):
        s = SensorSpec(tau_s=2.0, noise_std=0.4)
        assert s.tau_s == 2.0
        assert s.noise_std == 0.4

    @pytest.mark.parametrize("v", [0, -1, math.nan])
    def test_bad_tau(self, v):
        with pytest.raises(ValueError):
            SensorSpec(tau_s=v)

    @pytest.mark.parametrize(
        "field", ["noise_std", "drift_std", "spike_prob", "spike_mag"]
    )
    def test_negative_field_rejected(self, field):
        with pytest.raises(ValueError):
            SensorSpec(tau_s=2.0, **{field: -0.1})

    def test_spike_prob_above_one_rejected(self):
        with pytest.raises(ValueError):
            SensorSpec(tau_s=2.0, spike_prob=1.5)

    def test_frozen(self):
        s = SensorSpec(tau_s=2.0)
        from dataclasses import FrozenInstanceError
        with pytest.raises(FrozenInstanceError):
            s.tau_s = 99.0  # type: ignore[misc]


# ---------------------------------------------------------------------------
# SensorBank construction
# ---------------------------------------------------------------------------

class TestConstruction:
    def test_basic(self):
        rng = np.random.default_rng(42)
        b = SensorBank(rng=rng)
        for name in SENSOR_NAMES:
            assert name in b.specs

    def test_rng_must_be_generator(self):
        with pytest.raises(TypeError):
            SensorBank(rng=42)  # type: ignore[arg-type]

    def test_missing_spec_rejected(self):
        rng = np.random.default_rng(0)
        partial = {n: DEFAULT_SENSOR_SPECS[n] for n in SENSOR_NAMES if n != "AIT201"}
        with pytest.raises(ValueError, match="missing"):
            SensorBank(rng=rng, specs=partial)

    def test_init_values(self):
        rng = np.random.default_rng(0)
        b = SensorBank(rng=rng, init_values={"LIT101": 500.0})
        # Internal state initialised
        ts = make_true_state(h1=0.5)  # 500 mm true
        result = b.step(tick=0, dt_s=0.05, true_state=ts)
        # First step has just one tiny advance from init=500 toward true=500;
        # they're identical so result should equal 500.
        assert result.LIT101_internal_mm == pytest.approx(500.0, rel=1e-9)


# ---------------------------------------------------------------------------
# 1st-order tracking
# ---------------------------------------------------------------------------

class TestFirstOrderTracking:
    def test_step_response_converges(self):
        # noise-free, drift-free spec
        spec = SensorSpec(tau_s=2.0)
        rng = np.random.default_rng(0)
        b = SensorBank(
            rng=rng,
            specs={n: spec for n in SENSOR_NAMES},
            init_values={n: 0.0 for n in SENSOR_NAMES},
        )
        ts = make_true_state(h1=0.5)  # → LIT101 = 500 mm
        # 5 τ = 10 s of physics → ~99 % converged
        for k in range(int(10.0 / 0.05)):
            r = b.step(tick=k, dt_s=0.05, true_state=ts)
        assert r.LIT101_internal_mm == pytest.approx(500.0, rel=1e-2)

    def test_tracking_no_overshoot(self):
        spec = SensorSpec(tau_s=5.0)
        rng = np.random.default_rng(0)
        b = SensorBank(
            rng=rng, specs={n: spec for n in SENSOR_NAMES},
            init_values={n: 0.0 for n in SENSOR_NAMES},
        )
        ts = make_true_state(h1=0.4)  # 400 mm
        for k in range(50):
            r = b.step(tick=k, dt_s=0.05, true_state=ts)
            assert r.LIT101_internal_mm <= 400.0 + 1e-9


# ---------------------------------------------------------------------------
# Determinism via seeded RNG
# ---------------------------------------------------------------------------

class TestDeterminism:
    def test_same_seed_identical_outputs(self):
        ts = make_true_state(h1=0.5)
        rng1 = np.random.default_rng(123)
        rng2 = np.random.default_rng(123)
        b1 = SensorBank(rng=rng1)
        b2 = SensorBank(rng=rng2)
        for k in range(100):
            r1 = b1.step(tick=k, dt_s=0.05, true_state=ts)
            r2 = b2.step(tick=k, dt_s=0.05, true_state=ts)
            assert r1 == r2
            if k % 20 == 0:
                m1 = b1.sample(tick=k, scan_idx=k // 20, internal=r1)
                m2 = b2.sample(tick=k, scan_idx=k // 20, internal=r2)
                assert m1 == m2

    def test_different_seeds_produce_different_samples(self):
        """Internal 1st-order state is deterministic given true input;
        randomness shows up at sample time (drift + Gaussian + spike)."""
        ts = make_true_state(h1=0.5)
        b1 = SensorBank(rng=np.random.default_rng(1))
        b2 = SensorBank(rng=np.random.default_rng(2))
        last1 = last2 = None
        for k in range(50):
            r1 = b1.step(tick=k, dt_s=0.05, true_state=ts)
            r2 = b2.step(tick=k, dt_s=0.05, true_state=ts)
            last1, last2 = r1, r2
        m1 = b1.sample(tick=49, scan_idx=0, internal=last1)
        m2 = b2.sample(tick=49, scan_idx=0, internal=last2)
        # Same internal trajectory, but noise differs between seeds
        assert m1.LIT101_meas != m2.LIT101_meas


# ---------------------------------------------------------------------------
# Sample-and-hold
# ---------------------------------------------------------------------------

class TestSampleAndHold:
    def test_returns_measured_state(self):
        b = SensorBank(rng=np.random.default_rng(0))
        ts = make_true_state(h1=0.5)
        internal = b.step(tick=0, dt_s=0.05, true_state=ts)
        m = b.sample(tick=0, scan_idx=0, internal=internal)
        assert isinstance(m, MeasuredState)
        assert m.scan_idx == 0
        # All 8 sensor fields populated
        assert hasattr(m, "LIT101_meas")
        assert hasattr(m, "AIT301_meas")

    def test_sample_uses_passed_internal(self):
        """Sample should use the *argument* internal, not self._z."""
        b = SensorBank(rng=np.random.default_rng(0))
        ts = make_true_state(h1=0.5)
        internal = b.step(tick=0, dt_s=0.05, true_state=ts)
        # Construct a fake internal with very different LIT101
        fake_internal = SensorInternalState(
            tick=internal.tick,
            LIT101_internal_mm=9999.0,
            LIT201_internal_mm=internal.LIT201_internal_mm,
            LIT301_internal_mm=internal.LIT301_internal_mm,
            AIT201_internal_pH=internal.AIT201_internal_pH,
            AIT301_internal_mgL=internal.AIT301_internal_mgL,
            FIT101_internal_m3h=internal.FIT101_internal_m3h,
            FIT201_internal_m3h=internal.FIT201_internal_m3h,
            FIT301_internal_m3h=internal.FIT301_internal_m3h,
        )
        m = b.sample(tick=0, scan_idx=0, internal=fake_internal)
        # Noise std for LIT101 = 0.4 → sample is ≈ 9999 ± a few
        assert abs(m.LIT101_meas - 9999.0) < 50.0

    def test_zero_noise_zero_drift_pure_passthrough(self):
        zero_spec = SensorSpec(tau_s=2.0)
        b = SensorBank(
            rng=np.random.default_rng(0),
            specs={n: zero_spec for n in SENSOR_NAMES},
            init_values={n: 100.0 for n in SENSOR_NAMES},
        )
        # Use init value as effectively "true" by stepping with same value
        ts = make_true_state(h1=0.1)  # 100 mm true
        for k in range(200):
            internal = b.step(tick=k, dt_s=0.05, true_state=ts)
        m = b.sample(tick=200, scan_idx=10, internal=internal)
        # No noise, no drift: measured == internal
        assert m.LIT101_meas == pytest.approx(internal.LIT101_internal_mm, abs=1e-9)


# ---------------------------------------------------------------------------
# Bias control
# ---------------------------------------------------------------------------

class TestBias:
    def test_bias_added_to_sample(self):
        zero_spec = SensorSpec(tau_s=2.0)
        b = SensorBank(
            rng=np.random.default_rng(0),
            specs={n: zero_spec for n in SENSOR_NAMES},
            init_values={n: 100.0 for n in SENSOR_NAMES},
        )
        ts = make_true_state(h1=0.1)
        for k in range(200):
            internal = b.step(tick=k, dt_s=0.05, true_state=ts)
        m_clean = b.sample(tick=200, scan_idx=10, internal=internal)
        b.set_bias("LIT201", 120.0)
        m_biased = b.sample(tick=200, scan_idx=11, internal=internal)
        # LIT201 biased +120; others unchanged
        assert m_biased.LIT201_meas == pytest.approx(m_clean.LIT201_meas + 120.0, abs=1e-9)
        assert m_biased.LIT101_meas == pytest.approx(m_clean.LIT101_meas, abs=1e-9)

    def test_clear_bias_restores(self):
        b = SensorBank(rng=np.random.default_rng(0))
        b.set_bias("LIT201", 50.0)
        assert b.get_bias("LIT201") == 50.0
        b.clear_bias()
        assert b.get_bias("LIT201") == 0.0

    def test_unknown_bias_target(self):
        b = SensorBank(rng=np.random.default_rng(0))
        with pytest.raises(KeyError):
            b.set_bias("NONEXISTENT", 1.0)
        with pytest.raises(KeyError):
            b.get_bias("NONEXISTENT")


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

class TestValidation:
    def test_step_negative_tick(self):
        b = SensorBank(rng=np.random.default_rng(0))
        with pytest.raises(ValueError):
            b.step(tick=-1, dt_s=0.05, true_state=make_true_state())

    def test_step_bad_dt(self):
        b = SensorBank(rng=np.random.default_rng(0))
        with pytest.raises(ValueError):
            b.step(tick=0, dt_s=0, true_state=make_true_state())

    def test_step_wrong_state_type(self):
        b = SensorBank(rng=np.random.default_rng(0))
        with pytest.raises(TypeError):
            b.step(tick=0, dt_s=0.05, true_state={"h1_m": 0.5})  # type: ignore[arg-type]

    def test_sample_negative_scan_idx(self):
        b = SensorBank(rng=np.random.default_rng(0))
        ts = make_true_state()
        internal = b.step(tick=0, dt_s=0.05, true_state=ts)
        with pytest.raises(ValueError):
            b.sample(tick=0, scan_idx=-1, internal=internal)

    def test_sample_wrong_internal_type(self):
        b = SensorBank(rng=np.random.default_rng(0))
        with pytest.raises(TypeError):
            b.sample(tick=0, scan_idx=0, internal={"LIT101": 0.0})  # type: ignore[arg-type]
