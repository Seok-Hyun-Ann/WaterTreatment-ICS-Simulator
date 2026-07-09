import os
import time

import redis


class SimSync:
    def __init__(self):
        host = os.getenv("REDIS_HOST", "shared-state")
        port = int(os.getenv("REDIS_PORT", "6379"))
        self.service_name = os.getenv("SERVICE_NAME", "unknown")
        self.expected_ready = int(os.getenv("EXPECTED_READY_COUNT", "1"))
        self.r = redis.Redis(host=host, port=port, decode_responses=True)

    def mark_ready(self):
        self.r.sadd("sim:ready", self.service_name)

    def get_ready_count(self) -> int:
        return int(self.r.scard("sim:ready"))

    def await_all_ready(self, timeout_sec: float = 120.0):
        start = time.time()
        while self.get_ready_count() < self.expected_ready:
            if time.time() - start > timeout_sec:
                raise TimeoutError("Timed out waiting for all services to become ready")
            time.sleep(0.1)

    def start_simulation(self):
        now = f"{time.time():.6f}"
        p = self.r.pipeline()
        p.set("sim:start_ts", now)
        p.set("sim:tick", "0")
        p.set("sim:state", "running")
        p.execute()

    def await_running(self, timeout_sec: float = 120.0):
        start = time.time()
        while self.r.get("sim:state") != "running":
            if time.time() - start > timeout_sec:
                raise TimeoutError("Timed out waiting for simulation start")
            time.sleep(0.1)

    def current_tick(self) -> int:
        val = self.r.get("sim:tick")
        return int(val) if val else 0

    def sleep_cycle(self, cycle_sec: float, cycle_start: float):
        elapsed = time.time() - cycle_start
        remain = cycle_sec - elapsed
        if remain > 0:
            time.sleep(remain)
