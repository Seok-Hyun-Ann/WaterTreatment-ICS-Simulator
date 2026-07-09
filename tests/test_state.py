"""Tests for sim/state.py — StateBuffer and PLCScanContext."""
import pytest

from sim.schema import (
    ActuatorActual,
    ActuatorCmd,
    HMIVisible,
    LabelRow,
    MeasuredState,
    SensorInternalState,
    TrueState,
)
from sim.state import StateBuffer, PLCScanContext, NOT_SET, _NotSet


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def make_true_state(tick=0, sim_time_s=0.0) -> TrueState:
    return TrueState(
        tick=tick, sim_time_s=sim_time_s,
        V1_m3=0.75, V2_m3=0.675, V3_m3=0.99,
        h1_m=0.5, h2_m=0.45, h3_m=0.55,
        q_in_m3s=8.0e-4, q12_m3s=7.0e-4, q23_m3s=7.0e-4, qout_m3s=8.0e-4,
        H_T2_molL=1e-7, pH_T2=7.0,
        Cf_T3_mgL=0.4, HOCl_T3_mgL=0.3, OCl_T3_mgL=0.1,
    )


def make_measured(scan_idx=0, sim_time_s=0.0) -> MeasuredState:
    return MeasuredState(
        scan_idx=scan_idx, sim_time_s=sim_time_s,
        LIT101_meas=500.0, FIT101_meas=2.88,
        LIT201_meas=450.0, AIT201_meas=7.0, FIT201_meas=2.51,
        LIT301_meas=550.0, AIT301_meas=0.4, FIT301_meas=2.74,
    )


def make_actuator_cmd(scan_idx=0, sim_time_s=0.0, **overrides) -> ActuatorCmd:
    base = dict(
        scan_idx=scan_idx, sim_time_s=sim_time_s,
        MV101=True, P101=True, P201=True,
        MV201=False, P301=False, MV301=False, MV302=False,
    )
    base.update(overrides)
    return ActuatorCmd(**base)


def make_actuator_actual(tick=0) -> ActuatorActual:
    return ActuatorActual(
        tick=tick, sim_time_s=tick * 0.05,
        MV101=1.0, P101=1.0, P201=1.0,
        MV201=0.0, P301=0.0, MV301=0.0, MV302=0.0,
    )


def make_sensor_internal(tick=0) -> SensorInternalState:
    return SensorInternalState(
        tick=tick,
        LIT101_internal_mm=500.0, LIT201_internal_mm=450.0, LIT301_internal_mm=550.0,
        AIT201_internal_pH=7.0, AIT301_internal_mgL=0.4,
        FIT101_internal_m3h=2.88, FIT201_internal_m3h=2.51, FIT301_internal_m3h=2.74,
    )


# ---------------------------------------------------------------------------
# StateBuffer — TrueState
# ---------------------------------------------------------------------------

class TestStateBufferTrueState:
    def test_unset_get_raises(self):
        buf = StateBuffer()
        with pytest.raises(RuntimeError, match="TrueState has not been set"):
            buf.get_true_state()

    def test_or_none_returns_none_when_unset(self):
        buf = StateBuffer()
        assert buf.true_state_or_none() is None

    def test_set_and_get_roundtrip(self):
        buf = StateBuffer()
        s = make_true_state(tick=10, sim_time_s=0.5)
        buf.set_true_state(s)
        out = buf.get_true_state()
        assert out is s
        assert out.tick == 10
        assert out.sim_time_s == 0.5

    def test_set_overwrites(self):
        buf = StateBuffer()
        buf.set_true_state(make_true_state(tick=1))
        buf.set_true_state(make_true_state(tick=2))
        assert buf.get_true_state().tick == 2

    def test_set_rejects_wrong_type(self):
        buf = StateBuffer()
        with pytest.raises(TypeError, match="TrueState"):
            buf.set_true_state(make_measured())  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# StateBuffer — MeasuredState (per PLC)
# ---------------------------------------------------------------------------

class TestStateBufferMeasured:
    def test_unset_per_plc_raises(self):
        buf = StateBuffer()
        with pytest.raises(RuntimeError):
            buf.get_measured("plc1")

    def test_unknown_plc_raises_keyerror(self):
        buf = StateBuffer()
        with pytest.raises(KeyError):
            buf.set_measured("plc99", make_measured())
        with pytest.raises(KeyError):
            buf.get_measured("plc4")

    def test_per_plc_isolation(self):
        buf = StateBuffer()
        m1 = make_measured(scan_idx=1)
        m2 = make_measured(scan_idx=2)
        buf.set_measured("plc1", m1)
        buf.set_measured("plc2", m2)
        assert buf.get_measured("plc1").scan_idx == 1
        assert buf.get_measured("plc2").scan_idx == 2
        # plc3 still unset
        with pytest.raises(RuntimeError):
            buf.get_measured("plc3")

    def test_wrong_type_rejected(self):
        buf = StateBuffer()
        with pytest.raises(TypeError):
            buf.set_measured("plc1", make_true_state())  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# StateBuffer — Actuator cmd / actual
# ---------------------------------------------------------------------------

class TestStateBufferActuator:
    def test_cmd_roundtrip(self):
        buf = StateBuffer()
        cmd = make_actuator_cmd(scan_idx=5)
        buf.set_actuator_cmd(cmd)
        assert buf.get_actuator_cmd() is cmd
        assert buf.actuator_cmd_or_none() is cmd

    def test_actual_roundtrip(self):
        buf = StateBuffer()
        a = make_actuator_actual(tick=7)
        buf.set_actuator_actual(a)
        assert buf.get_actuator_actual() is a
        assert buf.actuator_actual_or_none() is a

    def test_unset_raises(self):
        buf = StateBuffer()
        with pytest.raises(RuntimeError):
            buf.get_actuator_cmd()
        with pytest.raises(RuntimeError):
            buf.get_actuator_actual()


# ---------------------------------------------------------------------------
# StateBuffer — Sensor internal, PLC tag image, HMI visible, labels
# ---------------------------------------------------------------------------

class TestStateBufferOther:
    def test_sensor_internal_roundtrip(self):
        buf = StateBuffer()
        s = make_sensor_internal(tick=3)
        buf.set_sensor_internal(s)
        assert buf.get_sensor_internal() is s

    def test_plc_tag_image_defensive_copy_on_set(self):
        """Mutating the original dict after set must not affect the buffer."""
        buf = StateBuffer()
        original = {"LIT101": 500.0, "FIT101": 2.88}
        buf.set_plc_tag_image("plc1", original)
        original["LIT101"] = 9999.0  # mutate after set
        assert buf.get_plc_tag_image("plc1")["LIT101"] == 500.0

    def test_plc_tag_image_defensive_copy_on_get(self):
        """Mutating the returned dict must not affect the buffer."""
        buf = StateBuffer()
        buf.set_plc_tag_image("plc1", {"LIT101": 500.0})
        snap = buf.get_plc_tag_image("plc1")
        snap["LIT101"] = 9999.0
        assert buf.get_plc_tag_image("plc1")["LIT101"] == 500.0

    def test_plc_tag_images_returns_only_set_slots(self):
        buf = StateBuffer()
        buf.set_plc_tag_image("plc2", {"LIT201": 450.0})
        all_imgs = buf.plc_tag_images()
        assert set(all_imgs.keys()) == {"plc2"}
        assert all_imgs["plc2"]["LIT201"] == 450.0

    def test_hmi_visible_per_role(self):
        buf = StateBuffer()
        v_ops = HMIVisible(poll_idx=1, sim_time_s=1.0, role="ops")
        v_eng = HMIVisible(poll_idx=2, sim_time_s=2.0, role="eng")
        buf.set_hmi_visible("ops", v_ops)
        buf.set_hmi_visible("eng", v_eng)
        assert buf.get_hmi_visible("ops") is v_ops
        assert buf.get_hmi_visible("eng") is v_eng

    def test_unknown_hmi_role_raises(self):
        buf = StateBuffer()
        with pytest.raises(KeyError):
            buf.set_hmi_visible("admin", HMIVisible(poll_idx=0, sim_time_s=0, role="admin"))
        with pytest.raises(KeyError):
            buf.get_hmi_visible("admin")

    def test_labels_append_and_count(self):
        buf = StateBuffer()
        assert buf.label_count() == 0
        for i in range(3):
            buf.append_label(LabelRow(tick=i, sim_time_s=i * 0.05))
        assert buf.label_count() == 3
        rows = buf.labels()
        assert [r.tick for r in rows] == [0, 1, 2]
        # defensive copy: mutating the returned list is fine but doesn't alter buffer
        rows.clear()
        assert buf.label_count() == 3

    def test_label_wrong_type_rejected(self):
        buf = StateBuffer()
        with pytest.raises(TypeError):
            buf.append_label("not a label")  # type: ignore[arg-type]

    def test_repr_summarizes_state(self):
        buf = StateBuffer()
        s = repr(buf)
        assert "StateBuffer" in s and "labels=0" in s

        buf.set_true_state(make_true_state())
        buf.set_measured("plc1", make_measured())
        buf.append_label(LabelRow(tick=0, sim_time_s=0))
        s2 = repr(buf)
        assert "true=set" in s2
        assert "measured=1/3" in s2
        assert "labels=1" in s2


# ---------------------------------------------------------------------------
# NOT_SET sentinel
# ---------------------------------------------------------------------------

class TestNotSetSentinel:
    def test_singleton(self):
        assert NOT_SET is _NotSet()
        assert _NotSet() is _NotSet()

    def test_repr(self):
        assert repr(NOT_SET) == "<NOT_SET>"


# ---------------------------------------------------------------------------
# PLCScanContext
# ---------------------------------------------------------------------------

class TestPLCScanContextBasics:
    def test_begin_captures_input_image(self):
        meas = make_measured(scan_idx=10, sim_time_s=0.5)
        ctx = PLCScanContext.begin(
            scan_idx=10, sim_time_s=0.5, plc_id="plc1", measured=meas,
        )
        assert ctx.input_image is meas
        assert ctx.scan_idx == 10
        assert ctx.plc_id == "plc1"
        assert ctx.committed is False
        assert ctx.staged() == {}

    def test_begin_rejects_negative_scan(self):
        with pytest.raises(ValueError):
            PLCScanContext.begin(
                scan_idx=-1, sim_time_s=0.0, plc_id="plc1", measured=make_measured(),
            )

    def test_begin_rejects_negative_time(self):
        with pytest.raises(ValueError):
            PLCScanContext.begin(
                scan_idx=0, sim_time_s=-0.1, plc_id="plc1", measured=make_measured(),
            )

    def test_begin_rejects_unknown_plc(self):
        with pytest.raises(KeyError):
            PLCScanContext.begin(
                scan_idx=0, sim_time_s=0.0, plc_id="plc9", measured=make_measured(),
            )

    def test_begin_rejects_wrong_input_type(self):
        with pytest.raises(TypeError):
            PLCScanContext.begin(
                scan_idx=0, sim_time_s=0.0, plc_id="plc1",
                measured=make_true_state(),  # type: ignore[arg-type]
            )


class TestPLCScanContextWrite:
    def _make(self) -> PLCScanContext:
        return PLCScanContext.begin(
            scan_idx=0, sim_time_s=0.0, plc_id="plc1", measured=make_measured(),
        )

    def test_write_appears_in_staging(self):
        ctx = self._make()
        ctx.write("MV101", True)
        ctx.write("P101", False)
        assert ctx.staged() == {"MV101": True, "P101": False}

    def test_write_rejects_non_bool(self):
        ctx = self._make()
        with pytest.raises(TypeError):
            ctx.write("MV101", 1)  # type: ignore[arg-type]

    def test_write_rejects_empty_name(self):
        ctx = self._make()
        with pytest.raises(ValueError):
            ctx.write("", True)

    def test_staged_is_defensive_copy(self):
        ctx = self._make()
        ctx.write("MV101", True)
        view = ctx.staged()
        view["MV101"] = False
        assert ctx.staged()["MV101"] is True


class TestPLCScanContextCommit:
    def _make(self) -> PLCScanContext:
        return PLCScanContext.begin(
            scan_idx=5, sim_time_s=0.25, plc_id="plc1", measured=make_measured(),
        )

    def test_commit_with_no_prior_defaults_unwritten_to_false(self):
        ctx = self._make()
        ctx.write("MV101", True)
        cmd = ctx.commit()
        assert isinstance(cmd, ActuatorCmd)
        assert cmd.MV101 is True
        # all other coils default False
        for name in ("P101", "P201", "MV201", "P301", "MV301", "MV302"):
            assert getattr(cmd, name) is False
        assert cmd.scan_idx == 5
        assert cmd.sim_time_s == 0.25

    def test_commit_with_prior_preserves_unwritten(self):
        ctx = self._make()
        prior = make_actuator_cmd(scan_idx=4, P301=True, MV301=True)
        ctx.write("MV101", False)  # only override MV101
        cmd = ctx.commit(prior=prior)
        assert cmd.MV101 is False  # written
        assert cmd.P301 is True    # preserved from prior
        assert cmd.MV301 is True   # preserved from prior

    def test_double_commit_raises(self):
        ctx = self._make()
        ctx.commit()
        with pytest.raises(RuntimeError, match="already committed"):
            ctx.commit()

    def test_write_after_commit_raises(self):
        ctx = self._make()
        ctx.commit()
        with pytest.raises(RuntimeError, match="already committed"):
            ctx.write("MV101", True)

    def test_committed_flag_flips(self):
        ctx = self._make()
        assert ctx.committed is False
        ctx.commit()
        assert ctx.committed is True


# ---------------------------------------------------------------------------
# End-to-end: input image is frozen even if Buffer changes mid-scan
# ---------------------------------------------------------------------------

class TestInputImageFrozenness:
    def test_input_image_is_frozen_dataclass(self):
        """Even if someone tries to mutate the input image they get TypeError."""
        meas = make_measured()
        ctx = PLCScanContext.begin(
            scan_idx=0, sim_time_s=0.0, plc_id="plc1", measured=meas,
        )
        # MeasuredState is frozen; assignment must fail
        from dataclasses import FrozenInstanceError
        with pytest.raises(FrozenInstanceError):
            ctx.input_image.LIT101_meas = 9999.0  # type: ignore[misc]

    def test_buffer_overwrite_does_not_affect_open_scan(self):
        """If the Buffer's MeasuredState slot is replaced after a scan
        captured its input image, the scan's view is unaffected."""
        buf = StateBuffer()
        m1 = make_measured(scan_idx=1, sim_time_s=0.05)
        buf.set_measured("plc1", m1)

        ctx = PLCScanContext.begin(
            scan_idx=1, sim_time_s=0.05, plc_id="plc1",
            measured=buf.get_measured("plc1"),
        )

        # New measurement arrives mid-scan
        buf.set_measured("plc1", make_measured(scan_idx=2, sim_time_s=0.10))

        # Scan still sees the original snapshot
        assert ctx.input_image.scan_idx == 1
        assert ctx.input_image.sim_time_s == 0.05
