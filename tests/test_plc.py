"""Tests for the sim/plc/ package — three-stage PLC control logic."""
import pytest

from sim.config import (
    SP_CL301,
    SP_PH201,
    STAGE1_THRESHOLDS as T1,
    STAGE2_THRESHOLDS as T2,
    STAGE3_THRESHOLDS as T3,
)
from sim.plc import Stage1PLC, Stage2PLC, Stage3PLC
from sim.schema import ActuatorCmd, MeasuredState


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_measured(*, lit101=500.0, fit101=2.88, lit201=450.0, ait201=7.0,
                   fit201=2.51, lit301=550.0, ait301=0.4, fit301=2.74,
                   scan_idx=0, sim_time_s=0.0) -> MeasuredState:
    return MeasuredState(
        scan_idx=scan_idx, sim_time_s=sim_time_s,
        LIT101_meas=lit101, FIT101_meas=fit101,
        LIT201_meas=lit201, AIT201_meas=ait201, FIT201_meas=fit201,
        LIT301_meas=lit301, AIT301_meas=ait301, FIT301_meas=fit301,
    )


def make_cmd(scan_idx=0, sim_time_s=0.0, **overrides) -> ActuatorCmd:
    base = dict(
        scan_idx=scan_idx, sim_time_s=sim_time_s,
        MV101=False, P101=False, P201=False, MV201=False,
        P301=False, MV301=False, MV302=False,
    )
    base.update(overrides)
    return ActuatorCmd(**base)


# ---------------------------------------------------------------------------
# Stage 1 PLC
# ---------------------------------------------------------------------------

class TestStage1MV101:
    def test_opens_when_below_low(self):
        plc = Stage1PLC()
        meas = make_measured(lit101=T1.low_mm - 5.0)
        cmd = plc.scan(0, 0.0, meas, prior_cmd=make_cmd(MV101=False))
        assert cmd.MV101 is True

    def test_closes_when_above_high(self):
        plc = Stage1PLC()
        meas = make_measured(lit101=T1.high_mm + 5.0)
        cmd = plc.scan(0, 0.0, meas, prior_cmd=make_cmd(MV101=True))
        assert cmd.MV101 is False

    def test_holds_in_band(self):
        plc = Stage1PLC()
        meas = make_measured(lit101=500.0)  # well inside band
        cmd_open = plc.scan(0, 0.0, meas, prior_cmd=make_cmd(MV101=True))
        assert cmd_open.MV101 is True
        cmd_closed = plc.scan(0, 0.0, meas, prior_cmd=make_cmd(MV101=False))
        assert cmd_closed.MV101 is False


class TestStage1P101Hysteresis:
    """Hysteresis with prior memory: behaviour that the reference simulator
    lacked."""

    def test_off_at_ll(self):
        plc = Stage1PLC()
        meas = make_measured(lit101=T1.ll_mm - 1.0, lit201=400.0)
        cmd = plc.scan(0, 0.0, meas, prior_cmd=make_cmd(P101=True))
        assert cmd.P101 is False

    def test_off_when_peer_full(self):
        plc = Stage1PLC()
        meas = make_measured(lit101=500.0, lit201=T1.peer_high_mm + 5.0)
        cmd = plc.scan(0, 0.0, meas, prior_cmd=make_cmd(P101=True))
        assert cmd.P101 is False

    def test_on_when_clear_above_low_plus_hysteresis(self):
        plc = Stage1PLC()
        # T1 well above low+hysteresis, T2 below resume
        meas = make_measured(
            lit101=T1.low_mm + T1.hysteresis_mm + 5.0,
            lit201=T1.peer_resume_mm - 5.0,
        )
        cmd = plc.scan(0, 0.0, meas, prior_cmd=make_cmd(P101=False))
        assert cmd.P101 is True

    def test_holds_in_dead_zone(self):
        """Between LL and (low+hyst), prior state is preserved.

        The reference simulator flipped P101 to True in this band; this
        implementation keeps the prior coil value.
        """
        plc = Stage1PLC()
        meas = make_measured(
            lit101=T1.low_mm + 1.0,        # above LL but below low+hyst
            lit201=T1.peer_resume_mm - 5.0,
        )
        cmd_off = plc.scan(0, 0.0, meas, prior_cmd=make_cmd(P101=False))
        assert cmd_off.P101 is False    # reference simulator flipped to True
        cmd_on = plc.scan(0, 0.0, meas, prior_cmd=make_cmd(P101=True))
        assert cmd_on.P101 is True


class TestStage1NoChatter:
    """Sanity: a sequence of measurements that hovers around `low_mm` does
    not flip P101 every scan when its prior is preserved."""

    def test_no_chatter_at_low_threshold(self):
        plc = Stage1PLC()
        prior = make_cmd(P101=False)
        flips = 0
        for k, lit in enumerate([T1.low_mm + 1, T1.low_mm - 1] * 20):
            meas = make_measured(lit101=lit, lit201=400.0, scan_idx=k)
            cmd = plc.scan(k, k * 1.0, meas, prior_cmd=prior)
            if cmd.P101 != prior.P101:
                flips += 1
            prior = cmd
        # Hovering around `low` (below low+hyst) keeps prior; only LL crosses
        # would flip. None here ⇒ 0 flips.
        assert flips == 0


# ---------------------------------------------------------------------------
# Stage 2 PLC
# ---------------------------------------------------------------------------

class TestStage2P201:
    def test_off_at_ll(self):
        plc = Stage2PLC()
        meas = make_measured(lit201=T2.ll_mm - 1.0, lit301=500.0)
        cmd = plc.scan(0, 0.0, meas, prior_cmd=make_cmd(P201=True))
        assert cmd.P201 is False

    def test_holds_in_dead_zone(self):
        plc = Stage2PLC()
        meas = make_measured(
            lit201=T2.low_mm + 2.0,    # above LL, below low+hyst
            lit301=T2.peer_resume_mm - 5.0,
        )
        cmd_off = plc.scan(0, 0.0, meas, prior_cmd=make_cmd(P201=False))
        assert cmd_off.P201 is False
        cmd_on = plc.scan(0, 0.0, meas, prior_cmd=make_cmd(P201=True))
        assert cmd_on.P201 is True


class TestStage2MV201Deadband:
    def test_opens_below_setpoint_minus_deadband(self):
        plc = Stage2PLC()
        meas = make_measured(ait201=SP_PH201.default - 0.2)  # well below SP
        cmd = plc.scan(0, 0.0, meas, prior_cmd=make_cmd(MV201=False))
        assert cmd.MV201 is True

    def test_closes_above_setpoint_plus_deadband(self):
        plc = Stage2PLC()
        meas = make_measured(ait201=SP_PH201.default + 0.2)
        cmd = plc.scan(0, 0.0, meas, prior_cmd=make_cmd(MV201=True))
        assert cmd.MV201 is False

    def test_holds_inside_deadband(self):
        plc = Stage2PLC()
        meas = make_measured(ait201=SP_PH201.default + 0.05)
        # Inside deadband: prior preserved (no chatter).
        cmd_open = plc.scan(0, 0.0, meas, prior_cmd=make_cmd(MV201=True))
        assert cmd_open.MV201 is True
        cmd_closed = plc.scan(0, 0.0, meas, prior_cmd=make_cmd(MV201=False))
        assert cmd_closed.MV201 is False

    def test_custom_setpoint(self):
        plc = Stage2PLC()
        meas = make_measured(ait201=8.0)
        # SP=8.0 with default deadband 0.10 → meas at exactly SP
        cmd = plc.scan(0, 0.0, meas, prior_cmd=make_cmd(MV201=False),
                        setpoint_pH=8.0)
        # On boundary: hold prior
        assert cmd.MV201 is False


# ---------------------------------------------------------------------------
# Stage 3 PLC
# ---------------------------------------------------------------------------

class TestStage3OutletPair:
    def test_both_close_when_low(self):
        plc = Stage3PLC()
        meas = make_measured(lit301=T3.low_mm - 1.0)
        cmd = plc.scan(0, 0.0, meas, prior_cmd=make_cmd(P301=True, MV301=True))
        assert cmd.P301 is False
        assert cmd.MV301 is False

    def test_both_open_when_high(self):
        plc = Stage3PLC()
        meas = make_measured(lit301=T3.high_mm + 1.0)
        cmd = plc.scan(0, 0.0, meas, prior_cmd=make_cmd(P301=False, MV301=False))
        assert cmd.P301 is True
        assert cmd.MV301 is True

    def test_holds_in_band(self):
        plc = Stage3PLC()
        meas = make_measured(lit301=500.0)  # between low and high
        cmd1 = plc.scan(0, 0.0, meas, prior_cmd=make_cmd(P301=False, MV301=False))
        assert cmd1.P301 is False and cmd1.MV301 is False
        cmd2 = plc.scan(0, 0.0, meas, prior_cmd=make_cmd(P301=True, MV301=True))
        assert cmd2.P301 is True and cmd2.MV301 is True


class TestStage3MV302:
    def test_opens_below_setpoint(self):
        plc = Stage3PLC()
        meas = make_measured(ait301=SP_CL301.default - 0.2)
        cmd = plc.scan(0, 0.0, meas, prior_cmd=make_cmd(MV302=False))
        assert cmd.MV302 is True

    def test_closes_above_setpoint(self):
        plc = Stage3PLC()
        meas = make_measured(ait301=SP_CL301.default + 0.2)
        cmd = plc.scan(0, 0.0, meas, prior_cmd=make_cmd(MV302=True))
        assert cmd.MV302 is False


# ---------------------------------------------------------------------------
# Cross-PLC integration smoke test
# ---------------------------------------------------------------------------

class TestPLCIntegration:
    def test_three_plcs_independent(self):
        """Each PLC produces only its own coils; the others stay at prior."""
        p1, p2, p3 = Stage1PLC(), Stage2PLC(), Stage3PLC()
        meas = make_measured()
        prior = make_cmd(MV101=True, P101=True, P201=True,
                          MV201=False, P301=False, MV301=False, MV302=False)
        c1 = p1.scan(0, 0.0, meas, prior_cmd=prior)
        c2 = p2.scan(0, 0.0, meas, prior_cmd=prior)
        c3 = p3.scan(0, 0.0, meas, prior_cmd=prior)
        # Each PLC commits all 7 coils (input image semantics) — non-owned
        # coils equal their prior value.
        assert c1.MV101 is True and c1.P101 is True
        assert c1.P201 is True   # preserved from prior (not owned by PLC1)
        assert c2.P201 is True
        assert c3.MV302 is False
