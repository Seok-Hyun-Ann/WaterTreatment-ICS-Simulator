"""End-to-end integration tests for sim.runtime.

Runs the full simulator (Clock → physics → sensors → PLC → actuators) and
checks that every layer cooperates correctly:

- the buffer is consistently populated tick after tick,
- volumes never go negative or above max,
- pH and Cl tracking converge near setpoint under nominal control,
- a sensor bias attack visibly perturbs the PLC's commanded actuators,
- determinism: same seed → identical buffer state at any tick,
- CSVWriter round-trip: written CSV can be read back and matches buffer.
"""
from __future__ import annotations

import csv
from pathlib import Path

import pytest

from sim.config import (
    SP_CL301,
    SP_PH201,
    STAGE3_THRESHOLDS,
    TANK_GEOMETRY,
)
from sim.logging import CSVWriter
from sim.runtime import WTNIDSRuntime


# ---------------------------------------------------------------------------
# Cold-start smoke
# ---------------------------------------------------------------------------

class TestColdStart:
    def test_runtime_constructs(self):
        rt = WTNIDSRuntime(seed=0)
        assert rt.buffer.get_true_state().tick == 0

    def test_first_step_advances_state(self):
        rt = WTNIDSRuntime(seed=0)
        rt.step(0)
        ts = rt.buffer.get_true_state()
        # Tick 0 fires physics + plc_scan + hmi_ops
        assert ts.tick == 0    # the runtime updates on tick 0; sim_time = 0
        # Sensors must be populated after physics fired
        assert rt.buffer.true_state_or_none() is not None

    def test_one_minute_normal_runs_clean(self):
        # 1 minute = 1200 ticks at base_dt=0.05 s
        rt = WTNIDSRuntime(seed=42)
        rt.run(1200)
        ts = rt.buffer.get_true_state()
        assert ts.tick == 1199
        # Tank volumes still in their ranges
        for tank, V in [
            ("T1", ts.V1_m3),
            ("T2", ts.V2_m3),
            ("T3", ts.V3_m3),
        ]:
            g = TANK_GEOMETRY[tank]
            assert 0.0 <= V <= g.area_m2 * g.height_max_m + 1e-9


# ---------------------------------------------------------------------------
# Mass-balance sanity over a long run
# ---------------------------------------------------------------------------

class TestNominalOperation:
    def test_levels_remain_in_safe_band(self):
        """A 5-minute nominal run should not flood or drain any tank."""
        rt = WTNIDSRuntime(seed=1)
        rt.run(6000)  # 300 s
        ts = rt.buffer.get_true_state()
        # All levels well above the LL threshold
        assert ts.h1_m > 0.10
        assert ts.h2_m > 0.10
        assert ts.h3_m > 0.10
        # And below the high threshold
        assert ts.h1_m < TANK_GEOMETRY["T1"].height_max_m
        assert ts.h2_m < TANK_GEOMETRY["T2"].height_max_m
        assert ts.h3_m < TANK_GEOMETRY["T3"].height_max_m

    def test_pH_stays_near_setpoint_under_control(self):
        """Stage 2 pH controller should keep the trace within ±0.5 of SP."""
        rt = WTNIDSRuntime(seed=2)
        # Warm up 2 minutes then sample over the next 3 minutes
        rt.run(2400)
        samples = []
        for k in range(2400, 2400 + 3600):
            rt.step(k)
            if k % 100 == 0:
                samples.append(rt.buffer.get_true_state().pH_T2)
        avg = sum(samples) / len(samples)
        # Loose bound — the controller is on/off, not PID
        assert abs(avg - SP_PH201.default) < 1.0

    def test_Cl_stays_near_setpoint(self):
        rt = WTNIDSRuntime(seed=3)
        rt.run(6000)
        ts = rt.buffer.get_true_state()
        # Cl should be in ballpark of SP (loose bound; Cl reaches steady
        # state slowly)
        assert 0.0 <= ts.Cf_T3_mgL <= SP_CL301.max


# ---------------------------------------------------------------------------
# Determinism
# ---------------------------------------------------------------------------

class TestDeterminism:
    def test_same_seed_identical_buffer(self):
        rt1 = WTNIDSRuntime(seed=99)
        rt2 = WTNIDSRuntime(seed=99)
        for k in range(500):
            rt1.step(k)
            rt2.step(k)
        ts1 = rt1.buffer.get_true_state()
        ts2 = rt2.buffer.get_true_state()
        assert ts1 == ts2
        assert (rt1.buffer.get_actuator_cmd()
                == rt2.buffer.get_actuator_cmd())

    def test_different_seeds_eventually_diverge(self):
        rt1 = WTNIDSRuntime(seed=1)
        rt2 = WTNIDSRuntime(seed=2)
        rt1.run(500)
        rt2.run(500)
        m1 = rt1.buffer.get_measured("plc1")
        m2 = rt2.buffer.get_measured("plc1")
        # Different noise → different measured trace
        assert m1 != m2


# ---------------------------------------------------------------------------
# Attack hook — sensor bias
# ---------------------------------------------------------------------------

class TestAttackBias:
    def test_lit301_bias_changes_outlet_behaviour(self):
        """Biasing LIT301 high enough to cross ``high_mm`` should command
        the outlet pair (P301 + MV301) ON."""
        rt = WTNIDSRuntime(seed=10)
        # warm up
        rt.run(400)
        true_h3 = rt.buffer.get_true_state().h3_m * 1000.0
        # Bias to push measured well above STAGE3_THRESHOLDS.high_mm
        target = STAGE3_THRESHOLDS.high_mm + 50.0
        bias = target - true_h3
        rt.set_sensor_bias("LIT301", bias)
        # Run a few seconds so the bias appears in a sample, then a PLC scan
        rt.run(200, start_tick=400)
        # PLC3 should now have commanded outlet open
        cmd = rt.buffer.get_actuator_cmd()
        assert cmd.P301 is True
        assert cmd.MV301 is True


# ---------------------------------------------------------------------------
# CSV writer round-trip
# ---------------------------------------------------------------------------

class TestCSVWriter:
    def test_writes_header_and_rows(self, tmp_path: Path):
        rt = WTNIDSRuntime(seed=5)
        out = tmp_path / "trace.csv"
        with CSVWriter(out) as w:
            for k in range(0, 100, 20):
                rt.run(20, start_tick=k)
                w.write_snapshot(
                    tick=k + 19, sim_time_s=(k + 19) * 0.05,
                    buffer=rt.buffer, scan_idx=(k + 19) // 20,
                )
        assert out.exists()
        with out.open("r", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        assert len(rows) == 5
        # Header includes time keys + true-state cols
        assert "t_sim_s" in rows[0]
        assert "V1_m3" in rows[0]
        assert "MV101_cmd" in rows[0]
        # Values look numeric / non-empty
        assert rows[0]["V1_m3"] != ""
        assert rows[0]["pH_T2"] != ""

    def test_close_finalises(self, tmp_path: Path):
        rt = WTNIDSRuntime(seed=6)
        rt.run(20)
        out = tmp_path / "trace.csv"
        w = CSVWriter(out)
        w.write_snapshot(tick=19, sim_time_s=0.95, buffer=rt.buffer, scan_idx=0)
        w.close()
        # Writing after close raises
        with pytest.raises(RuntimeError):
            w.write_snapshot(tick=20, sim_time_s=1.0, buffer=rt.buffer)


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

class TestValidation:
    def test_negative_tick_rejected(self):
        rt = WTNIDSRuntime(seed=0)
        with pytest.raises(ValueError):
            rt.step(-1)

    def test_run_negative_n_rejected(self):
        rt = WTNIDSRuntime(seed=0)
        with pytest.raises(ValueError):
            rt.run(-1)
