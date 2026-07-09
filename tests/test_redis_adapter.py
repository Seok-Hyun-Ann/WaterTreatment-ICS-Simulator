"""Tests for integration.redis_adapter — lightweight Redis bridge.

We use a minimal in-memory Redis-compatible mock so the test does not need
a real Redis. The adapter uses only ``set / hset / sadd / scard / get /
pipeline`` plus the pipeline ``set / execute`` chain — all easily mocked.
"""
from __future__ import annotations

from typing import Any, Dict, List

import pytest

from integration.redis_adapter import LegacyRedisAdapter
from sim.runtime import WTNIDSRuntime


# ---------------------------------------------------------------------------
# Tiny mock
# ---------------------------------------------------------------------------

class FakeRedis:
    def __init__(self) -> None:
        self.kv: Dict[str, str] = {}
        self.hashes: Dict[str, Dict[str, str]] = {}
        self.sets: Dict[str, set] = {}
        self.commands: List[tuple] = []

    # string ops
    def set(self, key: str, value: Any) -> None:
        self.commands.append(("set", key, value))
        self.kv[key] = str(value)

    def get(self, key: str) -> Any:
        return self.kv.get(key)

    # hash ops
    def hset(self, key: str, mapping: Dict[str, Any]) -> None:
        self.commands.append(("hset", key, dict(mapping)))
        self.hashes.setdefault(key, {}).update({k: str(v) for k, v in mapping.items()})

    def hgetall(self, key: str) -> Dict[str, str]:
        return dict(self.hashes.get(key, {}))

    # set ops
    def sadd(self, key: str, member: str) -> None:
        self.commands.append(("sadd", key, member))
        self.sets.setdefault(key, set()).add(member)

    def scard(self, key: str) -> int:
        return len(self.sets.get(key, set()))

    # pipeline
    def pipeline(self) -> "FakePipeline":
        return FakePipeline(self)


class FakePipeline:
    def __init__(self, parent: FakeRedis) -> None:
        self.parent = parent
        self._ops: List[tuple] = []

    def set(self, key: str, value: Any) -> "FakePipeline":
        self._ops.append(("set", key, value))
        return self

    def execute(self) -> None:
        for op in self._ops:
            if op[0] == "set":
                self.parent.set(op[1], op[2])
        self._ops = []


# ---------------------------------------------------------------------------
# Sync barriers
# ---------------------------------------------------------------------------

class TestSyncBarriers:
    def test_mark_ready_adds_to_set(self):
        r = FakeRedis()
        a = LegacyRedisAdapter(r)
        a.mark_ready("physics")
        assert "physics" in r.sets["sim:ready"]

    def test_start_simulation_sets_keys(self):
        r = FakeRedis()
        a = LegacyRedisAdapter(r)
        a.start_simulation(sim_start_ts=1000.5)
        assert r.kv["sim:tick"] == "0"
        assert r.kv["sim:state"] == "running"
        assert r.kv["sim:start_ts"].startswith("1000.5")


# ---------------------------------------------------------------------------
# publish() mirrors StateBuffer to Redis
# ---------------------------------------------------------------------------

class TestPublish:
    def _setup(self):
        rt = WTNIDSRuntime(seed=42)
        # Run 5 minutes warm-up so all PLC tag images populate
        rt.run(6000)
        r = FakeRedis()
        adapter = LegacyRedisAdapter(r)
        adapter.publish(rt, tick=6000)
        return rt, r

    def test_writes_sim_tick(self):
        _, r = self._setup()
        assert r.kv["sim:tick"] == "6000"

    def test_writes_per_plc_sensor_hash(self):
        _, r = self._setup()
        assert "sensor:plc1" in r.hashes
        assert "sensor:plc2" in r.hashes
        assert "sensor:plc3" in r.hashes
        # Sensor hash for plc2 must contain LIT201, AIT201, FIT201
        assert "LIT201" in r.hashes["sensor:plc2"]
        assert "AIT201" in r.hashes["sensor:plc2"]
        assert "FIT201" in r.hashes["sensor:plc2"]

    def test_writes_per_plc_actuator_hash(self):
        _, r = self._setup()
        assert "act:plc1" in r.hashes
        # Coil values are "0" or "1"
        assert r.hashes["act:plc1"]["MV101"] in ("0", "1")
        assert r.hashes["act:plc3"]["MV302"] in ("0", "1")

    def test_writes_setpoints(self):
        _, r = self._setup()
        assert "sp:plc2" in r.hashes
        assert "SP_PH201" in r.hashes["sp:plc2"]
        assert "sp:plc3" in r.hashes
        assert "SP_CL301" in r.hashes["sp:plc3"]

    def test_publish_label_emits_label_hash(self):
        _, r = self._setup()
        a = LegacyRedisAdapter(r)
        a.publish_label(tick=100, label=1, scenario="lit201_bias_high",
                        details="bias_LIT201_plus_120.0")
        h = r.hashes["sim:label"]
        assert h["tick"] == "100"
        assert h["label"] == "1"
        assert h["scenario"] == "lit201_bias_high"
