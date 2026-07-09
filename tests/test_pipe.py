"""Tests for sim/physics/pipe.py — inter-stage pipe transport."""
import math

import pytest

from sim.physics.pipe import NSegmentPipe, PipeStep, PureDelayPipe


# ---------------------------------------------------------------------------
# PureDelayPipe
# ---------------------------------------------------------------------------

class TestPureDelayConstruction:
    def test_basic(self):
        p = PureDelayPipe(V_pipe_m3=0.05, c1_init=1e-7, c2_init=0.4)
        assert p.V_pipe_m3 == 0.05
        assert p.total_queued_volume_m3() == pytest.approx(0.05, rel=1e-12)

    @pytest.mark.parametrize("V", [0, -0.1, math.nan, math.inf])
    def test_bad_V(self, V):
        with pytest.raises(ValueError):
            PureDelayPipe(V_pipe_m3=V)

    def test_bad_init_concentrations(self):
        with pytest.raises(ValueError):
            PureDelayPipe(V_pipe_m3=0.05, c1_init=math.nan)


class TestPureDelayTransport:
    def test_residence_time_step_input(self):
        """A step input takes exactly V/Q seconds to fully traverse a pure-delay
        pipe — the initial fluid is the last to leave."""
        V = 0.05            # m³
        Q = 1e-3            # m³/s
        theta = V / Q       # 50 s
        dt = 0.5            # s; theta/dt = 100 packets to drain the original fill
        p = PureDelayPipe(V_pipe_m3=V, c1_init=1.0, c2_init=0.0)

        nsteps = int(round(theta / dt))   # 100
        # During the first 100 steps the outlet still draws from the original
        # 1.0-tagged fluid.
        for _ in range(nsteps):
            r = p.step(dt_s=dt, q_in_m3s=Q, c1_in=2.0, c2_in=0.0)
            assert r.c1_out == pytest.approx(1.0, rel=1e-9)
        # Step 101 onwards: the 2.0 packets have reached the tail.
        r = p.step(dt_s=dt, q_in_m3s=Q, c1_in=2.0, c2_in=0.0)
        assert r.c1_out == pytest.approx(2.0, rel=1e-9)

    def test_q_out_equals_q_in(self):
        p = PureDelayPipe(V_pipe_m3=0.1, c1_init=0.0)
        r = p.step(dt_s=0.5, q_in_m3s=2e-3, c1_in=1.0, c2_in=0.0)
        assert r.q_out_m3s == 2e-3

    def test_zero_flow_returns_tail_concentration(self):
        p = PureDelayPipe(V_pipe_m3=0.05, c1_init=0.7, c2_init=0.3)
        r = p.step(dt_s=1.0, q_in_m3s=0.0, c1_in=99.0, c2_in=99.0)
        assert r.c1_out == 0.7
        assert r.c2_out == 0.3

    def test_mass_conservation_closed_loop(self):
        """If the same concentration goes in and out, queued volume stays
        the same (within float epsilon)."""
        p = PureDelayPipe(V_pipe_m3=0.1, c1_init=1.0, c2_init=0.5)
        for _ in range(100):
            p.step(dt_s=0.1, q_in_m3s=1e-3, c1_in=1.0, c2_in=0.5)
        assert p.total_queued_volume_m3() == pytest.approx(0.1, rel=1e-9)

    def test_isolated_packets_produce_full_volume(self):
        """Inject 100% volume with new tracer; expect full overwrite at outlet."""
        p = PureDelayPipe(V_pipe_m3=0.01, c1_init=0.0)
        # Push 0.01 m³ in at 0.01 m³/s for 1 s
        r = p.step(dt_s=1.0, q_in_m3s=0.01, c1_in=5.0, c2_in=0.0)
        # The tail consumed 0.01 m³ of the *initial* 0.01 m³ packet → still 0
        assert r.c1_out == pytest.approx(0.0, rel=1e-9)
        # Now push another 0.01 m³ → tail now has fresh packet with c=5
        r = p.step(dt_s=1.0, q_in_m3s=0.01, c1_in=5.0, c2_in=0.0)
        assert r.c1_out == pytest.approx(5.0, rel=1e-9)


class TestPureDelayValidation:
    def test_bad_dt(self):
        p = PureDelayPipe(V_pipe_m3=0.05)
        with pytest.raises(ValueError):
            p.step(dt_s=0, q_in_m3s=1e-3, c1_in=0, c2_in=0)
        with pytest.raises(ValueError):
            p.step(dt_s=-1, q_in_m3s=1e-3, c1_in=0, c2_in=0)

    def test_negative_q_in_rejected(self):
        p = PureDelayPipe(V_pipe_m3=0.05)
        with pytest.raises(ValueError):
            p.step(dt_s=0.05, q_in_m3s=-1, c1_in=0, c2_in=0)


# ---------------------------------------------------------------------------
# NSegmentPipe
# ---------------------------------------------------------------------------

class TestNSegmentConstruction:
    def test_basic(self):
        p = NSegmentPipe(V_pipe_m3=0.1, n_segments=5, c1_init=1.0)
        assert p.V_pipe_m3 == 0.1
        assert p.n_segments == 5
        assert p.V_seg_m3 == pytest.approx(0.02, rel=1e-12)
        assert p.c1_segments == [1.0] * 5

    @pytest.mark.parametrize("n", [0, -1, 0.5])
    def test_bad_n(self, n):
        with pytest.raises((ValueError, TypeError)):
            NSegmentPipe(V_pipe_m3=0.1, n_segments=n)

    def test_courant_violation_raises(self):
        # V_seg = 0.01 m³, Q*dt = 0.05 m³ → Cr = 5
        p = NSegmentPipe(V_pipe_m3=0.05, n_segments=5)
        with pytest.raises(ValueError, match="Courant"):
            p.step(dt_s=10.0, q_in_m3s=5e-3, c1_in=0, c2_in=0)


class TestNSegmentBehaviour:
    def test_propagates_step_input(self):
        # 5 segments, V_pipe=0.05 m³, Q=1e-3 m³/s, dt=0.5 s
        # V_seg = 0.01, Cr = 0.05 → step propagates ~5 % per dt per segment
        p = NSegmentPipe(V_pipe_m3=0.05, n_segments=5, c1_init=0.0)
        # Inject c1=1.0; observe outlet rises monotonically from 0
        prev = 0.0
        for _ in range(500):
            r = p.step(dt_s=0.5, q_in_m3s=1e-3, c1_in=1.0, c2_in=0.0)
            assert r.c1_out >= prev - 1e-12   # non-decreasing
            prev = r.c1_out
        # After many residence times, outlet → 1.0
        assert r.c1_out == pytest.approx(1.0, abs=1e-3)

    def test_n_one_is_single_cstr(self):
        """n=1 is just a single CSTR — known step response."""
        # CSTR step response: c(t) = c0 + (c_in - c0) * (1 - exp(-t/τ))
        # τ = V/Q = 0.05/1e-3 = 50 s. With dt=0.5, after many steps → c_in.
        p = NSegmentPipe(V_pipe_m3=0.05, n_segments=1, c1_init=0.0)
        for _ in range(1000):
            r = p.step(dt_s=0.5, q_in_m3s=1e-3, c1_in=1.0, c2_in=0.0)
        assert r.c1_out == pytest.approx(1.0, abs=1e-4)

    def test_q_out_equals_q_in(self):
        p = NSegmentPipe(V_pipe_m3=0.05, n_segments=3)
        r = p.step(dt_s=0.5, q_in_m3s=2e-3, c1_in=1.0, c2_in=0.0)
        assert r.q_out_m3s == 2e-3

    def test_two_tracers_independent(self):
        p = NSegmentPipe(V_pipe_m3=0.05, n_segments=3, c1_init=0.0, c2_init=10.0)
        # Inject c1=1.0 but leave c2=10 — c2 should stay flat
        for _ in range(500):
            r = p.step(dt_s=0.5, q_in_m3s=1e-3, c1_in=1.0, c2_in=10.0)
        assert r.c1_out == pytest.approx(1.0, abs=1e-3)
        assert r.c2_out == pytest.approx(10.0, abs=1e-9)


class TestNSegmentDeterminism:
    def test_same_inputs(self):
        p1 = NSegmentPipe(V_pipe_m3=0.05, n_segments=3, c1_init=0.5)
        p2 = NSegmentPipe(V_pipe_m3=0.05, n_segments=3, c1_init=0.5)
        for _ in range(100):
            r1 = p1.step(dt_s=0.5, q_in_m3s=1e-3, c1_in=2.0, c2_in=0.0)
            r2 = p2.step(dt_s=0.5, q_in_m3s=1e-3, c1_in=2.0, c2_in=0.0)
            assert r1 == r2
            assert p1.c1_segments == p2.c1_segments


# ---------------------------------------------------------------------------
# PipeStep dataclass
# ---------------------------------------------------------------------------

class TestPipeStep:
    def test_frozen(self):
        p = PureDelayPipe(V_pipe_m3=0.05)
        r = p.step(dt_s=0.5, q_in_m3s=1e-3, c1_in=0, c2_in=0)
        assert isinstance(r, PipeStep)
        from dataclasses import FrozenInstanceError
        with pytest.raises(FrozenInstanceError):
            r.q_out_m3s = 999.0  # type: ignore[misc]
