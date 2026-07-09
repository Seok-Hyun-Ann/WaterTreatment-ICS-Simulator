from __future__ import annotations

import redis


class RedisState:
    def __init__(self, client: redis.Redis):
        self.r = client

    def sensor_key(self, plc_id: str) -> str:
        return f"sensor:plc{plc_id}"

    def actuator_key(self, plc_id: str) -> str:
        return f"act:plc{plc_id}"

    def setpoint_key(self, plc_id: str) -> str:
        return f"sp:plc{plc_id}"

    def read_sensors(self, plc_id: str) -> dict:
        return self.r.hgetall(self.sensor_key(plc_id))

    def write_actuators(self, plc_id: str, mapping: dict):
        self.r.hset(self.actuator_key(plc_id), mapping=mapping)
