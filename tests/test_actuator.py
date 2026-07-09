"""Tests for sim/actuator.py — actuator 1st-order ramp dynamics."""
import math

import pytest

from sim.actuator import (
    ACTUATOR_NAMES,
    DEFAULT_RAMP_SPECS,
    ActuatorRamp,
    RampSpec,
)
from sim.schema import ActuatorActual, ActuatorCmd


def make_cmd(**overrides) -> ActuatorCmd:
    base = dict(
        scan_idx=0, sim_time_s=0.0,
        MV101=False, P101=False, P201=False, MV201=False,
        P301=False, MV301=False, MV302=False,
    )
    base.update(overrides)
    return ActuatorCmd(**base)


# ---------------------------------------------------------------------------
# RampSpec
# ---------------------------------------------------------------------------

class TestRampSpec:
    def test_basic(self):
        s = RampSpec(tau_open_s=1.0, tau_close_s=0.5)
        assert s.tau_open_s == 1.0
        assert s.tau_close_s == 0.5

    @pytest.mark.parametrize("tau", [0, -1, math.nan, math.inf])
    def test_bad_tau_open(self, tau):
        with pytest.raises(ValueError):
            RampSpec(tau_open_s=tau, tau_close_s=1.0)

    @pytest.mark.parametrize("tau", [0, -1, math.nan, math.inf])
    def test_bad_tau_close(self, tau):
        with pytest.raises(ValueError):
            RampSpec(tau_open_s=1.0, tau_close_s=tau)

    def test_frozen(self):
        s = RampSpec(tau_open_s=1.0, tau_close_s=0.5)
        from dataclasses import FrozenInstanceError
        with pytest.raises(FrozenInstanceError):
            s.tau_open_s = 99.0  # type: ignore[misc]


# ---------------------------------------------------------------------------
# ActuatorRamp construction
# ---------------------------------------------------------------------------

class TestRampConstruction:
    def test_default_specs_cover_all_actuators(self):
        for name in ACTUATOR_NAMES:
            assert name in DEFAULT_RAMP_SPECS

    def test_default_init_starts_closed(self):
        r = ActuatorRamp()
        for name in ACTUATOR_NAMES:
            assert r.actual_fraction(name) == 0.0

    def test_missing_spec_rejected(self):
        partial = {n: DEFAULT_RAMP_SPECS[n] for n in ACTUATOR_NAMES if n != "P101"}
        with pytest.raises(ValueError, match="missing"):
            ActuatorRamp(specs=partial)

    def test_unknown_actuator_query_raises(self):
        r = ActuatorRamp()
        with pytest.raises(KeyError):
            r.actual_fraction("NONEXISTENT")


# ---------------------------------------------------------------------------
# Single-actuator dynamics
# ---------------------------------------------------------------------------

class TestRampDynamics:
    def test_command_on_drives_to_one(self):
        # Use τ_open=1.0 s; after 5 τ position should be ~99 % open
        r = ActuatorRamp()
        cmd = make_cmd(MV101=True)
        for k in range(int(5.0 / 0.05)):  # 5 s of physics
            r.step(tick=k, dt_s=0.05, cmd=cmd)
        # default MV101 tau_open = 1.5 s → 5/1.5 ≈ 3.3 τ → ~96% open
        assert r.actual_fraction("MV101") > 0.95

    def test_command_off_drives_to_zero(self):
        r = ActuatorRamp()
        # First fully open
        for k in range(200):
            r.step(tick=k, dt_s=0.05, cmd=make_cmd(MV101=True))
        assert r.actual_fraction("MV101") > 0.99
        # Now close
        for k in range(200, 400):
            r.step(tick=k, dt_s=0.05, cmd=make_cmd(MV101=False))
        # MV101 tau_close = 0.8 s → 10s = 12.5 τ → essentially 0
        assert r.actual_fraction("MV101") < 0.01

    def test_open_then_close_uses_correct_tau(self):
        """Asymmetry is observable: open and close trajectories differ."""
        r = ActuatorRamp(specs={
            **DEFAULT_RAMP_SPECS,
            "MV101": RampSpec(tau_open_s=2.0, tau_close_s=0.5),
        })
        # Open for 0.5 s
        for k in range(10):
            r.step(tick=k, dt_s=0.05, cmd=make_cmd(MV101=True))
        u_open = r.actual_fraction("MV101")
        # Close for 0.5 s — with 4× faster tau, the close should overshoot
        # the open progress fraction
        for k in range(10, 20):
            r.step(tick=k, dt_s=0.05, cmd=make_cmd(MV101=False))
        u_close = r.actual_fraction("MV101")
        # Roughly 1 - exp(-0.5/2.0) = 0.221 open
        # then 0.221 * exp(-0.5/0.5) = 0.221 * 0.368 ≈ 0.081
        assert 0.20 < u_open < 0.25
        assert u_close < 0.10
        assert u_close < u_open

    def test_partial_command_change_does_not_overshoot(self):
        r = ActuatorRamp()
        cmd = make_cmd(MV101=True)
        for k in range(100):
            r.step(tick=k, dt_s=0.05, cmd=cmd)
            assert 0.0 <= r.actual_fraction("MV101") <= 1.0


class TestRampMultiActuator:
    def test_independent_actuators(self):
        """One actuator opening shouldn't affect any other's state."""
        r = ActuatorRamp()
        cmd = make_cmd(MV101=True, P201=True)  # only these two
        for k in range(100):
            r.step(tick=k, dt_s=0.05, cmd=cmd)
        for name in ACTUATOR_NAMES:
            if name in ("MV101", "P201"):
                assert r.actual_fraction(name) > 0.5
            else:
                assert r.actual_fraction(name) == 0.0

    def test_returns_actuator_actual_with_all_fields(self):
        r = ActuatorRamp()
        cmd = make_cmd(MV101=True)
        result = r.step(tick=10, dt_s=0.05, cmd=cmd)
        assert isinstance(result, ActuatorActual)
        assert result.tick == 10
        assert result.sim_time_s == 10 * 0.05
        # All 7 fields populated
        for name in ACTUATOR_NAMES:
            assert hasattr(result, name)


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

class TestStepValidation:
    def test_dt_must_be_positive(self):
        r = ActuatorRamp()
        cmd = make_cmd()
        with pytest.raises(ValueError):
            r.step(tick=0, dt_s=0, cmd=cmd)
        with pytest.raises(ValueError):
            r.step(tick=0, dt_s=-1, cmd=cmd)

    def test_negative_tick_rejected(self):
        r = ActuatorRamp()
        with pytest.raises(ValueError):
            r.step(tick=-1, dt_s=0.05, cmd=make_cmd())

    def test_wrong_cmd_type_rejected(self):
        r = ActuatorRamp()
        with pytest.raises(TypeError):
            r.step(tick=0, dt_s=0.05, cmd={"MV101": True})  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Determinism
# ---------------------------------------------------------------------------

class TestDeterminism:
    def test_same_inputs_same_outputs(self):
        r1 = ActuatorRamp()
        r2 = ActuatorRamp()
        cmd_seq = [make_cmd(MV101=(k > 50)) for k in range(200)]
        for k, cmd in enumerate(cmd_seq):
            a1 = r1.step(tick=k, dt_s=0.05, cmd=cmd)
            a2 = r2.step(tick=k, dt_s=0.05, cmd=cmd)
            assert a1 == a2
