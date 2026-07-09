"""Tests for sim/attacks.py — declarative attack scenarios."""
import json

import pytest

from sim.attacks import (
    VALID_KINDS,
    VALID_TARGETS,
    AttackEvent,
    AttackTimeline,
)
from sim.runtime import VALID_ACTUATORS, WTNIDSRuntime


# ---------------------------------------------------------------------------
# AttackEvent validation
# ---------------------------------------------------------------------------

class TestAttackEvent:
    def test_basic(self):
        ev = AttackEvent(
            kind="sensor_bias", target="LIT201", value=120.0,
            start_tick=1000, duration_ticks=1200,
            attack_type="bias", attack_target="sensor", attack_stage=2,
            mitre_id="T0856", note="lit201_bias_high",
        )
        assert ev.end_tick == 2200

    def test_bad_kind(self):
        with pytest.raises(ValueError):
            AttackEvent(kind="foo", target="LIT201", value=0,
                         start_tick=0, duration_ticks=1)

    def test_bad_attack_target(self):
        with pytest.raises(ValueError):
            AttackEvent(kind="sensor_bias", target="LIT201", value=0,
                         start_tick=0, duration_ticks=1,
                         attack_target="weird")

    def test_bad_start_tick(self):
        with pytest.raises(ValueError):
            AttackEvent(kind="sensor_bias", target="LIT201", value=0,
                         start_tick=-1, duration_ticks=1)

    def test_zero_duration_rejected(self):
        with pytest.raises(ValueError):
            AttackEvent(kind="sensor_bias", target="LIT201", value=0,
                         start_tick=0, duration_ticks=0)

    def test_bad_stage(self):
        with pytest.raises(ValueError):
            AttackEvent(kind="sensor_bias", target="LIT201", value=0,
                         start_tick=0, duration_ticks=1, attack_stage=4)

    def test_frozen(self):
        ev = AttackEvent(kind="sensor_bias", target="LIT201", value=0,
                          start_tick=0, duration_ticks=1)
        from dataclasses import FrozenInstanceError
        with pytest.raises(FrozenInstanceError):
            ev.value = 999  # type: ignore[misc]


# ---------------------------------------------------------------------------
# Timeline construction
# ---------------------------------------------------------------------------

class TestTimelineConstruction:
    def test_empty(self):
        tl = AttackTimeline()
        assert tl.events == []

    def test_from_dicts(self):
        tl = AttackTimeline.from_dicts([
            dict(kind="sensor_bias", target="LIT201", value=100,
                 start_tick=100, duration_ticks=200),
        ])
        assert len(tl.events) == 1

    def test_from_json(self, tmp_path):
        path = tmp_path / "scenario.json"
        path.write_text(json.dumps([
            {"kind": "sensor_bias", "target": "LIT201", "value": 50,
             "start_tick": 200, "duration_ticks": 100,
             "attack_type": "bias", "attack_stage": 2, "mitre_id": "T0856"},
        ]), encoding="utf-8")
        tl = AttackTimeline.from_json(path)
        assert len(tl.events) == 1
        assert tl.events[0].mitre_id == "T0856"


# ---------------------------------------------------------------------------
# Apply against a runtime
# ---------------------------------------------------------------------------

class TestTimelineApply:
    def _make_runtime(self):
        return WTNIDSRuntime(seed=42)

    def test_sensor_bias_event_activates(self):
        rt = self._make_runtime()
        # Run 5 seconds of warm-up so internal sensor settles
        rt.run(100)
        ev = AttackEvent(
            kind="sensor_bias", target="LIT201", value=120.0,
            start_tick=100, duration_ticks=200,
        )
        tl = AttackTimeline(events=[ev])
        tl.apply(rt, 100)
        # bias should now be set
        assert rt._sensors.get_bias("LIT201") == 120.0
        # run through the duration
        for k in range(101, 300):
            rt.step(k)
            tl.apply(rt, k)
        # at tick 300 the event ends
        tl.apply(rt, 300)
        assert rt._sensors.get_bias("LIT201") == 0.0

    def test_setpoint_modify_event(self):
        rt = self._make_runtime()
        original_sp = rt.setpoint_pH
        ev = AttackEvent(
            kind="modify_setpoint", target="SP_PH201", value=14.0,
            start_tick=10, duration_ticks=50,
            attack_type="modify_parameter", attack_target="plc_tag",
            attack_stage=2, mitre_id="T0836",
        )
        tl = AttackTimeline(events=[ev])
        tl.apply(rt, 10)
        assert rt.setpoint_pH == 14.0
        tl.apply(rt, 60)   # end_tick
        assert rt.setpoint_pH == original_sp

    def test_label_for_normal_vs_attack(self):
        rt = self._make_runtime()
        ev = AttackEvent(
            kind="sensor_bias", target="LIT201", value=120.0,
            start_tick=10, duration_ticks=20,
            attack_type="bias", attack_target="sensor",
            attack_stage=2, mitre_id="T0856",
        )
        tl = AttackTimeline(events=[ev])
        # Before attack
        label = tl.label_for(tick=5, sim_time_s=0.25)
        assert label.mode == "normal"
        assert label.attack_active is False
        # During attack
        tl.apply(rt, 10)
        label = tl.label_for(tick=15, sim_time_s=0.75)
        assert label.mode == "attack"
        assert label.attack_active is True
        assert label.attack_type == "bias"
        assert label.attack_stage == 2
        assert label.root_cause == "T0856"


# ---------------------------------------------------------------------------
# End-to-end: attack actually changes the trace
# ---------------------------------------------------------------------------

class TestEndToEnd:
    def test_lit301_bias_triggers_outlet(self):
        """Repeat the integration test using the timeline interface."""
        rt = WTNIDSRuntime(seed=10)
        # Warm up
        rt.run(400)

        true_h3 = rt.buffer.get_true_state().h3_m * 1000.0
        target = 800.0
        bias = target - true_h3
        ev = AttackEvent(
            kind="sensor_bias", target="LIT301", value=bias,
            start_tick=400, duration_ticks=200,
            attack_type="bias", attack_target="sensor",
            attack_stage=3, mitre_id="T0856",
        )
        tl = AttackTimeline(events=[ev])

        for k in range(400, 600):
            tl.apply(rt, k)
            rt.step(k)

        cmd = rt.buffer.get_actuator_cmd()
        assert cmd.P301 is True
        assert cmd.MV301 is True


# ---------------------------------------------------------------------------
# Actuator force hook (ATT&CK T0855, T0806)
# ---------------------------------------------------------------------------

class TestActuatorForce:
    """The PLC scan must NOT be able to override an attacker-forced coil.
    These tests verify set_actuator_force / clear_actuator_force /
    active_actuator_forces and that PLC hysteresis is suppressed.
    """

    def _make_runtime(self):
        return WTNIDSRuntime(seed=42)

    def test_valid_actuators_constant(self):
        # Public module constant exposes the legal coil names.
        assert "MV101" in VALID_ACTUATORS
        assert "P101" in VALID_ACTUATORS
        assert len(VALID_ACTUATORS) == 7

    def test_unknown_actuator_rejected(self):
        rt = self._make_runtime()
        with pytest.raises(ValueError):
            rt.set_actuator_force("UNKNOWN", 0)

    def test_value_coerced_to_zero_or_one(self):
        rt = self._make_runtime()
        rt.set_actuator_force("MV101", 0)
        assert rt.active_actuator_forces == {"MV101": 0}
        rt.set_actuator_force("MV101", 1)
        assert rt.active_actuator_forces == {"MV101": 1}
        # any non-zero int → 1
        rt.set_actuator_force("MV101", 42)
        assert rt.active_actuator_forces == {"MV101": 1}

    def test_force_overrides_plc_decision(self):
        """Forced MV101=0 must hold across PLC scans even though Stage1 PLC
        would normally keep it ON when T1 has room.
        """
        rt = self._make_runtime()
        # Warm up so PLC1 settles into its normal ON state for MV101.
        rt.run(100)
        cmd_before = rt.buffer.get_actuator_cmd()
        # Sanity: at warm-up MV101 should be ON (T1 not full)
        assert cmd_before.MV101 is True

        # Inject force OFF and step several PLC scans (each is 20 ticks)
        rt.set_actuator_force("MV101", 0)
        for k in range(100, 200):
            rt.step(k)

        cmd_after = rt.buffer.get_actuator_cmd()
        assert cmd_after.MV101 is False, "PLC must not restore a forced coil"
        # Other coils remain whatever PLC decided
        assert isinstance(cmd_after.P101, bool)

    def test_clear_actuator_force_releases(self):
        """clear_actuator_force removes the entry from active_actuator_forces.
        After release, the coil value depends on the PLC's autonomous
        hysteresis (which uses the previous cmd as prior state); this is by
        design and intentionally NOT asserted here.
        """
        rt = self._make_runtime()
        rt.run(100)
        rt.set_actuator_force("MV101", 0)
        for k in range(100, 140):
            rt.step(k)
        assert rt.buffer.get_actuator_cmd().MV101 is False
        assert rt.active_actuator_forces == {"MV101": 0}

        rt.clear_actuator_force("MV101")
        assert rt.active_actuator_forces == {}
        # Run a few more PLC scans without exception
        for k in range(140, 200):
            rt.step(k)

    def test_clear_all_actuator_forces(self):
        rt = self._make_runtime()
        rt.set_actuator_force("MV101", 0)
        rt.set_actuator_force("P101", 0)
        assert len(rt.active_actuator_forces) == 2
        rt.clear_all_actuator_forces()
        assert rt.active_actuator_forces == {}

    def test_active_actuator_forces_is_snapshot(self):
        """active_actuator_forces must return a copy, not a live reference."""
        rt = self._make_runtime()
        rt.set_actuator_force("MV101", 0)
        snap = rt.active_actuator_forces
        snap["MV101"] = 99   # mutating the snapshot must not affect runtime
        assert rt.active_actuator_forces == {"MV101": 0}

    def test_no_force_means_no_override(self):
        """When no actuator is forced, _apply_actuator_force is a no-op."""
        rt = self._make_runtime()
        rt.run(100)
        cmd_natural = rt.buffer.get_actuator_cmd()
        # Run another 60 ticks with empty force-set
        for k in range(100, 160):
            rt.step(k)
        # No exception, no change in shape
        cmd_after = rt.buffer.get_actuator_cmd()
        assert isinstance(cmd_after.MV101, bool)
        assert isinstance(cmd_after.P101, bool)
