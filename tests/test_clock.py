"""Tests for sim/clock.py — central tick scheduler.

Covers:
  - Constructor validation
  - Layer registration validation
  - 1000-tick call-count correctness for the default WT-NIDS registration
  - Phase offsets shift firing as expected
  - Event ordering matches registration order, deterministic across runs
  - sim_time is purely tick-derived (no wall-clock dependency)
  - Error handling for bad arguments

Plus a smoke test of the Runner skeleton against the clock.
"""
import pytest

from sim.clock import Clock, LayerSpec, make_default_clock, DEFAULT_BASE_DT_S
from sim.runner import Runner


# ---------------------------------------------------------------------------
# Construction & validation
# ---------------------------------------------------------------------------

class TestClockConstruction:
    def test_default_constructor(self):
        c = Clock()
        assert c.base_dt_s == DEFAULT_BASE_DT_S
        assert c.layers() == []

    def test_custom_base_dt(self):
        c = Clock(base_dt_s=0.01)
        assert c.base_dt_s == 0.01

    def test_zero_base_dt_rejected(self):
        with pytest.raises(ValueError):
            Clock(base_dt_s=0)

    def test_negative_base_dt_rejected(self):
        with pytest.raises(ValueError):
            Clock(base_dt_s=-0.05)


class TestLayerRegistration:
    def test_register_returns_spec(self):
        c = Clock()
        spec = c.register_layer("physics", period_ticks=1)
        assert isinstance(spec, LayerSpec)
        assert spec.name == "physics"
        assert spec.period_ticks == 1
        assert spec.phase_ticks == 0

    def test_duplicate_name_rejected(self):
        c = Clock()
        c.register_layer("a", 10)
        with pytest.raises(ValueError, match="already registered"):
            c.register_layer("a", 5)

    def test_empty_name_rejected(self):
        c = Clock()
        with pytest.raises(ValueError):
            c.register_layer("", 1)

    def test_period_below_one_rejected(self):
        c = Clock()
        with pytest.raises(ValueError):
            c.register_layer("a", 0)
        with pytest.raises(ValueError):
            c.register_layer("b", -3)

    def test_negative_phase_rejected(self):
        c = Clock()
        with pytest.raises(ValueError):
            c.register_layer("a", 10, phase_ticks=-1)

    def test_phase_at_or_above_period_rejected(self):
        c = Clock()
        with pytest.raises(ValueError):
            c.register_layer("a", 10, phase_ticks=10)
        with pytest.raises(ValueError):
            c.register_layer("b", 10, phase_ticks=11)

    def test_layers_returns_registration_order(self):
        c = Clock()
        c.register_layer("z", 1)
        c.register_layer("a", 2)
        c.register_layer("m", 3)
        assert [s.name for s in c.layers()] == ["z", "a", "m"]


# ---------------------------------------------------------------------------
# Firing rule (should_run)
# ---------------------------------------------------------------------------

class TestFiringRule:
    def test_physics_runs_every_tick(self):
        c = Clock()
        c.register_layer("physics", period_ticks=1)
        for t in range(100):
            assert c.should_run(t, "physics") is True

    def test_period_20_fires_at_correct_ticks(self):
        c = Clock()
        c.register_layer("a", period_ticks=20)
        # ticks 0, 20, 40, 60, ... fire; everything else does not
        for t in range(200):
            assert c.should_run(t, "a") is (t % 20 == 0)

    def test_phase_offset_shifts_firing(self):
        c = Clock()
        c.register_layer("a", period_ticks=10)
        c.register_layer("b", period_ticks=10, phase_ticks=3)
        # a fires at 0, 10, 20, ...
        # b fires at 3, 13, 23, ...
        assert c.should_run(0, "a") and not c.should_run(0, "b")
        assert not c.should_run(3, "a") and c.should_run(3, "b")
        assert c.should_run(10, "a") and not c.should_run(10, "b")
        assert not c.should_run(13, "a") and c.should_run(13, "b")

    def test_phase_offset_does_not_fire_before_phase(self):
        c = Clock()
        c.register_layer("a", period_ticks=10, phase_ticks=5)
        for t in range(5):
            assert c.should_run(t, "a") is False
        assert c.should_run(5, "a") is True


# ---------------------------------------------------------------------------
# events_at — ordering & determinism
# ---------------------------------------------------------------------------

class TestEventsAt:
    def test_returns_registration_order(self):
        c = Clock()
        c.register_layer("z", 1)
        c.register_layer("a", 1)
        c.register_layer("m", 1)
        assert c.events_at(0) == ["z", "a", "m"]
        assert c.events_at(5) == ["z", "a", "m"]

    def test_filters_by_period(self):
        c = Clock()
        c.register_layer("fast", 1)
        c.register_layer("slow", 10)
        # tick 0: both
        assert c.events_at(0) == ["fast", "slow"]
        # tick 1: fast only
        assert c.events_at(1) == ["fast"]
        # tick 10: both again
        assert c.events_at(10) == ["fast", "slow"]

    def test_deterministic_across_calls(self):
        c = make_default_clock()
        run1 = [c.events_at(t) for t in range(50)]
        run2 = [c.events_at(t) for t in range(50)]
        assert run1 == run2

    def test_deterministic_across_clocks(self):
        c1 = make_default_clock()
        c2 = make_default_clock()
        for t in [0, 1, 19, 20, 21, 39, 40, 41, 1199, 1200]:
            assert c1.events_at(t) == c2.events_at(t)


# ---------------------------------------------------------------------------
# 1000-tick call counts for the default WT-NIDS registration
# ---------------------------------------------------------------------------

class TestDefaultRegistrationCounts:
    def test_call_counts_over_1000_ticks(self):
        c = make_default_clock()
        counts = {s.name: 0 for s in c.layers()}
        for t in range(1000):
            for name in c.events_at(t):
                counts[name] += 1

        assert counts["physics"] == 1000               # every tick
        assert counts["plc1_scan"] == 50               # 0,20,...,980
        assert counts["plc2_scan"] == 50
        assert counts["plc3_scan"] == 50
        assert counts["hmi_ops"] == 50                 # phase=0, period=20
        # hmi_eng: phase=1, period=40 → 1,41,81,...,961 → 25 firings in [0,1000)
        assert counts["hmi_eng"] == 25
        # setpoint_write: period=1200 → only tick 0 in [0,1000)
        assert counts["setpoint_write"] == 1

    def test_event_ordering_at_tick_zero(self):
        c = make_default_clock()
        # At tick 0, all phase-0 layers fire in registration order.
        # hmi_eng has phase 1, setpoint_write has phase 0 (period 1200)
        # so it does fire at tick 0.
        events = c.events_at(0)
        assert events == [
            "physics", "plc1_scan", "plc2_scan", "plc3_scan",
            "hmi_ops", "setpoint_write",
        ]
        # hmi_eng absent because phase=1
        assert "hmi_eng" not in events

    def test_hmi_eng_fires_at_tick_one(self):
        c = make_default_clock()
        events = c.events_at(1)
        # only physics + hmi_eng (the rest are period 20 with phase 0)
        assert events == ["physics", "hmi_eng"]


# ---------------------------------------------------------------------------
# sim_time — purely tick-derived
# ---------------------------------------------------------------------------

class TestSimTime:
    def test_zero_tick_zero_time(self):
        c = Clock(base_dt_s=0.05)
        assert c.sim_time(0) == 0.0

    def test_linear_in_tick(self):
        c = Clock(base_dt_s=0.05)
        assert c.sim_time(1) == pytest.approx(0.05, rel=1e-12)
        assert c.sim_time(20) == pytest.approx(1.0, rel=1e-12)
        assert c.sim_time(1000) == pytest.approx(50.0, rel=1e-12)

    def test_independent_of_walltime(self):
        # Two clocks created at different wall-clock instants must yield
        # identical sim_time values for any given tick.
        c1 = Clock(base_dt_s=0.05)
        c2 = Clock(base_dt_s=0.05)
        for t in [0, 1, 100, 12345, 999_999]:
            assert c1.sim_time(t) == c2.sim_time(t)


# ---------------------------------------------------------------------------
# Error handling
# ---------------------------------------------------------------------------

class TestErrorHandling:
    def test_should_run_unknown_layer_raises_keyerror(self):
        c = Clock()
        c.register_layer("a", 1)
        with pytest.raises(KeyError):
            c.should_run(0, "nonexistent")

    def test_should_run_negative_tick_rejected(self):
        c = Clock()
        c.register_layer("a", 1)
        with pytest.raises(ValueError):
            c.should_run(-1, "a")

    def test_events_at_negative_tick_rejected(self):
        c = Clock()
        with pytest.raises(ValueError):
            c.events_at(-1)

    def test_sim_time_negative_tick_rejected(self):
        c = Clock()
        with pytest.raises(ValueError):
            c.sim_time(-1)


# ---------------------------------------------------------------------------
# Runner integration smoke tests
# ---------------------------------------------------------------------------

class TestRunner:
    def test_attach_and_run_invokes_handlers(self):
        c = make_default_clock()
        r = Runner(c)
        seen = {"physics": 0, "plc1_scan": 0, "hmi_ops": 0, "hmi_eng": 0}

        def make_handler(key):
            def _h(tick, sim_t):
                seen[key] += 1
            return _h

        for layer in seen:
            r.attach(layer, make_handler(layer))

        counts = r.run(1000)

        assert seen["physics"] == 1000
        assert seen["plc1_scan"] == 50
        assert seen["hmi_ops"] == 50
        assert seen["hmi_eng"] == 25
        # invocation counter (which counts every fire, attached or not)
        assert counts["plc2_scan"] == 50

    def test_run_without_handlers_still_counts(self):
        c = make_default_clock()
        r = Runner(c)
        counts = r.run(40)
        # In 40 ticks: physics=40, period-20 layers=2 each, hmi_eng=1 (tick 1)
        assert counts["physics"] == 40
        assert counts["plc1_scan"] == 2
        assert counts["hmi_eng"] == 1

    def test_run_negative_n_rejected(self):
        c = Clock()
        c.register_layer("a", 1)
        r = Runner(c)
        with pytest.raises(ValueError):
            r.run(-1)

    def test_attach_rejects_non_callable(self):
        r = Runner(Clock())
        with pytest.raises(TypeError):
            r.attach("a", 42)

    def test_handler_receives_tick_and_simtime(self):
        c = Clock(base_dt_s=0.05)
        c.register_layer("physics", 1)
        r = Runner(c)
        observed = []
        r.attach("physics", lambda t, s: observed.append((t, s)))
        r.run(5)
        assert observed == [
            (0, 0.0),
            (1, pytest.approx(0.05)),
            (2, pytest.approx(0.10)),
            (3, pytest.approx(0.15)),
            (4, pytest.approx(0.20)),
        ]

    def test_detach_stops_invocation(self):
        c = Clock()
        c.register_layer("physics", 1)
        r = Runner(c)
        calls = []
        r.attach("physics", lambda t, s: calls.append(t))
        r.run(5)
        r.detach("physics")
        r.run(5, start_tick=5)
        assert calls == [0, 1, 2, 3, 4]   # detach took effect
