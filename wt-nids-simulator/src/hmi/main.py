import os
import random
import time
from dataclasses import dataclass

from pymodbus import client as pymodbus_client

from src.common.plant_config import (
    HMI_DEFAULT_TARGETS,
    HMI_ROLE_SEEDS,
    HMI_SETPOINT_CFG,
    SETPOINT_TAG_BY_PLC,
    HMI_TIMING,
    HMI_WRITE_INTERVAL_TICKS,
    MODBUS_SERVER_CONFIG,
    PLC_MODBUS_LAYOUT,
)
from src.common.sim_sync import SimSync


@dataclass(frozen=True)
class Target:
    plc_id: str
    host: str
    port: int


def parse_targets(raw: str) -> list[Target]:
    targets = []
    default_port = MODBUS_SERVER_CONFIG["port"]
    for token in raw.split(","):
        token = token.strip()
        if not token:
            continue
        if ":" in token:
            host, port = token.split(":", 1)
            host = host.strip()
            if host.startswith("plc") and host[3:].isdigit():
                plc_id = host[3:]
            else:
                plc_id = str(len(targets) + 1)
            targets.append(Target(plc_id, host, int(port.strip())))
        else:
            host = token
            if host.startswith("plc") and host[3:].isdigit():
                plc_id = host[3:]
            else:
                plc_id = str(len(targets) + 1)
            targets.append(Target(plc_id, host, default_port))
    return targets


class HmiRuntime:
    def __init__(self):
        self.service_name = os.getenv("SERVICE_NAME", "hmi")
        self.role = os.getenv("HMI_ROLE", "ops")
        self.poll_interval = float(os.getenv("POLL_INTERVAL_SEC", "1.0"))
        self.targets = parse_targets(os.getenv("PLC_TARGETS", HMI_DEFAULT_TARGETS))
        seed = HMI_ROLE_SEEDS.get(self.role, HMI_ROLE_SEEDS["default"])
        self.random = random.Random(seed)
        timeout = HMI_TIMING["timeout_sec"]
        modbus_tcp_client = getattr(pymodbus_client, "ModbusTcpClient")
        self.clients = {(t.host, t.port): modbus_tcp_client(t.host, port=t.port, timeout=timeout) for t in self.targets}

        self.sync = SimSync()
        self.r = self.sync.r

    def _poll_plc(self, plc_id: str, host: str, port: int):
        c = self.clients[(host, port)]
        if not c.connected:
            c.connect()
        layout = PLC_MODBUS_LAYOUT[plc_id]

        # FC03 Holding Registers (0-3)
        hr = c.read_holding_registers(address=layout["sensor_start"], count=layout["sensor_count"], slave=1)

        # OPS는 coils도 조회 (FC01)
        co = None
        if self.role == "ops":
            co = c.read_coils(address=layout["coil_start"], count=layout["coil_count"], slave=1)

        payload = {
            f"{host}_tick": str(self.sync.current_tick()),
            f"{host}_hr": str(getattr(hr, "registers", [])),
        }
        if co is not None:
            payload[f"{host}_co"] = str(getattr(co, "bits", []))

        self.r.hset(f"hmi:{self.service_name}:snapshot", mapping=payload)

    def _maybe_write_setpoint(self, plc_id: str, host: str, port: int):
        # ENG HMI only: low-frequency write traffic to HR 10
        if self.role != "eng":
            return
        if self.sync.current_tick() % HMI_WRITE_INTERVAL_TICKS != 0:
            return

        c = self.clients[(host, port)]
        if not c.connected:
            c.connect()
        layout = PLC_MODBUS_LAYOUT[plc_id]

        setpoint_tag = SETPOINT_TAG_BY_PLC.get(plc_id)
        if setpoint_tag is None:
            return

        cfg = HMI_SETPOINT_CFG[setpoint_tag]
        raw_value = cfg["base_raw"] + self.random.randint(-cfg["variance"], cfg["variance"])
        c.write_register(address=layout["setpoint_base"], value=raw_value, slave=1)

    def run(self):
        self.sync.mark_ready()
        self.sync.await_running()

        # 초기 오프셋으로 폴링 패턴 분산
        timing = HMI_TIMING
        base_offset = timing["ops_base_offset"] if self.role == "ops" else timing["eng_base_offset"]

        while True:
            cycle_start = time.time()

            for idx, target in enumerate(self.targets):
                stagger = idx * timing["stagger_sec"] + base_offset
                time.sleep(stagger)
                plc_id, host, port = target.plc_id, target.host, target.port
                try:
                    self._poll_plc(plc_id, host, port)
                    self._maybe_write_setpoint(plc_id, host, port)
                except Exception as exc:  # noqa: BLE001
                    self.r.hset(
                        f"hmi:{self.service_name}:errors",
                        mapping={f"{host}:{port}": str(exc)},
                    )

            self.r.hset("heartbeat", self.service_name, int(time.time()))

            jitter = self.random.gauss(0.0, timing["jitter_std"])
            target_cycle = max(timing["min_cycle_sec"], self.poll_interval + jitter)
            self.sync.sleep_cycle(target_cycle, cycle_start)


def main():
    runtime = HmiRuntime()
    runtime.run()


if __name__ == "__main__":
    main()
