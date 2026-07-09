import os
import threading
import time

from pymodbus.datastore import ModbusSequentialDataBlock, ModbusServerContext, ModbusSlaveContext
from pymodbus import server as pymodbus_server

from src.common.plant_config import (
    ACTUATOR_DEFAULTS,
    ACTUATOR_TAGS,
    DEFAULT_SETPOINTS,
    MODBUS_SERVER_CONFIG,
    PLC_DEADBANDS,
    PLC_HYSTERESIS_DEFAULT,
    PLC_REGISTER_LIMITS,
    PLC_MODBUS_LAYOUT,
    PLC_SENSOR_DEFAULTS,
    SCALE,
    SENSOR_REGISTER_LAYOUT,
    SETPOINT_SCALE_KEY,
    SETPOINT_TAG_BY_PLC,
    SETPOINT_RANGES,
    THRESHOLDS,
)
from src.common.redis_state import RedisState
from src.common.sim_sync import SimSync


def fval(h: dict, key: str, default: float) -> float:
    v = h.get(key)
    return float(v) if v is not None else default


def clamp_int(v: float, lo: int, hi: int) -> int:
    iv = int(round(v))
    if iv < lo:
        return lo
    if iv > hi:
        return hi
    return iv


class PLCRuntime:
    def __init__(self):
        self.plc_id = os.getenv("PLC_ID", "1")
        self.cycle = float(os.getenv("CONTROL_CYCLE_SEC", "1.0"))
        self.layout = PLC_MODBUS_LAYOUT[self.plc_id]

        self.sync = SimSync()
        self.r = self.sync.r
        self.state = RedisState(self.r)

        cfg = MODBUS_SERVER_CONFIG
        self.store = ModbusSlaveContext(
            co=ModbusSequentialDataBlock(0, [0] * cfg["coil_block_size"]),
            di=ModbusSequentialDataBlock(0, [0] * cfg["di_block_size"]),
            hr=ModbusSequentialDataBlock(0, [0] * cfg["hr_block_size"]),
            ir=ModbusSequentialDataBlock(0, [0] * cfg["ir_block_size"]),
        )
        self.context = ModbusServerContext(slaves=self.store, single=True)
        self._logic_by_plc = {
            "1": lambda s1, s2, s3: self._logic_plc1(s1, s2),
            "2": lambda s1, s2, s3: self._logic_plc2(s2, s3),
            "3": lambda s1, s2, s3: self._logic_plc3(s3),
        }

        # Shadow registers for external-write detection
        self._shadow_coils: dict[int, int] = {}
        self._shadow_sensor_hrs: dict[int, int] = {}
        self._shadow_initialized = False

    def _read_sensors(self):
        s1 = self.state.read_sensors("1")
        s2 = self.state.read_sensors("2")
        s3 = self.state.read_sensors("3")
        return s1, s2, s3

    def _seed_holding_registers(self):
        setpoint_tag = SETPOINT_TAG_BY_PLC.get(self.plc_id)
        if setpoint_tag is None:
            return

        default_setpoint = DEFAULT_SETPOINTS[self.plc_id][setpoint_tag]
        scale_key = SETPOINT_SCALE_KEY[setpoint_tag]

        self.store.setValues(
            3,
            self.layout["setpoint_base"],
            [int(default_setpoint * SCALE[scale_key])],
        )

    def _update_registers_from_sensors(self, s1: dict, s2: dict, s3: dict):
        sensors_by_plc = {"1": s1, "2": s2, "3": s3}
        sensors = sensors_by_plc[self.plc_id]
        defaults = PLC_SENSOR_DEFAULTS
        register_count = self.layout["sensor_count"]

        values = []
        for tag, scale_key, limits_key in SENSOR_REGISTER_LAYOUT[self.plc_id]:
            lo, hi = PLC_REGISTER_LIMITS[limits_key]
            val = clamp_int(fval(sensors, tag, defaults[tag]) * SCALE[scale_key], lo, hi)
            values.append(val)

        values += [0] * (register_count - len(values))
        self.store.setValues(3, self.layout["sensor_start"], values)

    def _read_setpoints(self):
        setpoint_tag = SETPOINT_TAG_BY_PLC.get(self.plc_id)
        if setpoint_tag is None:
            return

        sp_raw = self.store.getValues(3, self.layout["setpoint_base"], count=1)[0]
        scale_key = SETPOINT_SCALE_KEY[setpoint_tag]
        sp_min, sp_max = SETPOINT_RANGES[setpoint_tag]
        sp = max(sp_min, min(sp_max, sp_raw / SCALE[scale_key]))
        self.r.hset(f"sp:plc{self.plc_id}", mapping={setpoint_tag: f"{sp:.3f}"})

    def _logic_plc1(self, s1: dict, s2: dict) -> dict:
        defaults = PLC_SENSOR_DEFAULTS
        lit101 = fval(s1, "LIT101", defaults["LIT101"])
        lit201 = fval(s2, "LIT201", defaults["LIT201"])
        t = THRESHOLDS["stage1"]
        mv101 = 0 if lit101 >= t["high"] else 1
        if lit101 <= t["low"]:
            mv101 = 1

        p101 = 1
        if lit101 <= t["ll"] or lit201 >= t["peer_high"]:
            p101 = 0
        elif lit101 > (t["low"] + t.get("hysteresis", PLC_HYSTERESIS_DEFAULT)) and lit201 < t["peer_resume"]:
            p101 = 1
        return {"MV101": mv101, "P101": p101}

    def _logic_plc2(self, s2: dict, s3: dict) -> dict:
        defaults = PLC_SENSOR_DEFAULTS
        lit201 = fval(s2, "LIT201", defaults["LIT201"])
        ph201 = fval(s2, "AIT201", defaults["AIT201"])
        lit301 = fval(s3, "LIT301", defaults["LIT301"])
        sp_ph = fval(self.r.hgetall("sp:plc2"), "SP_PH201", defaults["SP_PH201"])

        t = THRESHOLDS["stage2"]
        p201 = 1
        if lit201 <= t["ll"] or lit301 >= t["peer_high"]:
            p201 = 0
        elif lit201 > (t["low"] + t.get("hysteresis", PLC_HYSTERESIS_DEFAULT)) and lit301 < t["peer_resume"]:
            p201 = 1

        db = PLC_DEADBANDS["PH"]
        mv201 = 1 if ph201 < (sp_ph - db) else 0
        if ph201 > (sp_ph + db):
            mv201 = 0
        return {"P201": p201, "MV201": mv201}

    def _logic_plc3(self, s3: dict) -> dict:
        defaults = PLC_SENSOR_DEFAULTS
        lit301 = fval(s3, "LIT301", defaults["LIT301"])
        cl301 = fval(s3, "AIT301", defaults["AIT301"])
        sp_cl = fval(self.r.hgetall("sp:plc3"), "SP_CL301", defaults["SP_CL301"])

        t = THRESHOLDS["stage3"]
        prev = self.r.hgetall(self.state.actuator_key("3"))
        p301 = int(prev.get("P301", ACTUATOR_DEFAULTS["P301"]))
        mv301 = int(prev.get("MV301", ACTUATOR_DEFAULTS["MV301"]))
        if lit301 <= t["low"]:
            p301 = 0
            mv301 = 0
        elif lit301 >= t["high"]:
            p301 = 1
            mv301 = 1

        db = PLC_DEADBANDS["CL"]
        mv302 = 1 if cl301 < (sp_cl - db) else 0
        if cl301 > sp_cl:
            mv302 = 0
        return {"P301": p301, "MV301": mv301, "MV302": mv302}

    def _publish_actuators(self, cmds: dict):
        self.state.write_actuators(self.plc_id, {k: int(v) for k, v in cmds.items()})

        # mirror to coils for HMI read
        for i, v in enumerate(cmds.values()):
            self.store.setValues(1, self.layout["coil_start"] + i, [int(v)])

    # --- Shadow-based external write detection ---

    def _detect_coil_overrides(self) -> dict[str, int]:
        """Compare current Modbus coils with shadow to detect external FC05 writes.
        Returns {actuator_tag: override_value} for any externally changed coils."""
        if not self._shadow_initialized:
            return {}
        overrides = {}
        tags = ACTUATOR_TAGS[self.plc_id]
        base = self.layout["coil_start"]
        for i, tag in enumerate(tags):
            addr = base + i
            current = self.store.getValues(1, addr, count=1)[0]
            shadow = self._shadow_coils.get(addr)
            if shadow is not None and current != shadow:
                overrides[tag] = int(current)
        return overrides

    def _detect_sensor_overrides(self, s1: dict, s2: dict, s3: dict) -> tuple[dict, dict, dict]:
        """Compare current Modbus sensor HRs with shadow to detect external FC06 writes.
        If overridden, reverse-scale the raw HR value back to engineering units
        and inject into the appropriate sensor dict."""
        if not self._shadow_initialized:
            return s1, s2, s3
        base = self.layout["sensor_start"]
        layout = SENSOR_REGISTER_LAYOUT[self.plc_id]
        sensors_by_plc = {"1": s1, "2": s2, "3": s3}
        target = sensors_by_plc[self.plc_id]
        modified = False
        for i, (tag, scale_key, _limits_key) in enumerate(layout):
            addr = base + i
            current = self.store.getValues(3, addr, count=1)[0]
            shadow = self._shadow_sensor_hrs.get(addr)
            if shadow is not None and current != shadow:
                eng_value = current / SCALE[scale_key]
                if not modified:
                    target = dict(target)  # copy on first modification
                    modified = True
                target[tag] = eng_value
        if modified:
            sensors_by_plc[self.plc_id] = target
            return sensors_by_plc["1"], sensors_by_plc["2"], sensors_by_plc["3"]
        return s1, s2, s3

    def _save_shadow_coils(self):
        """Snapshot current Modbus coil values into shadow."""
        tags = ACTUATOR_TAGS[self.plc_id]
        base = self.layout["coil_start"]
        for i in range(len(tags)):
            addr = base + i
            self._shadow_coils[addr] = self.store.getValues(1, addr, count=1)[0]

    def _save_shadow_sensors(self):
        """Snapshot current Modbus sensor HR values into shadow."""
        layout = SENSOR_REGISTER_LAYOUT[self.plc_id]
        base = self.layout["sensor_start"]
        for i in range(len(layout)):
            addr = base + i
            self._shadow_sensor_hrs[addr] = self.store.getValues(3, addr, count=1)[0]
        self._shadow_initialized = True

    def control_loop(self):
        self._seed_holding_registers()

        while True:
            started = time.time()
            s1, s2, s3 = self._read_sensors()

            # Detect external FC06 writes to sensor HRs (before we overwrite them)
            s1, s2, s3 = self._detect_sensor_overrides(s1, s2, s3)

            self._update_registers_from_sensors(s1, s2, s3)
            self._save_shadow_sensors()

            self._read_setpoints()

            logic_fn = self._logic_by_plc.get(self.plc_id)
            if logic_fn is None:
                raise ValueError(f"Unsupported PLC_ID: {self.plc_id}")
            cmds = logic_fn(s1, s2, s3)

            # Detect external FC05 writes to coils (before we overwrite them)
            coil_overrides = self._detect_coil_overrides()
            if coil_overrides:
                cmds.update(coil_overrides)

            self._publish_actuators(cmds)
            self._save_shadow_coils()

            self.r.hset("heartbeat", f"plc{self.plc_id}", int(time.time()))
            self.sync.sleep_cycle(self.cycle, started)

    def run(self):
        self.sync.mark_ready()
        self.sync.await_running()

        thread = threading.Thread(target=self.control_loop, daemon=True)
        thread.start()

        start_tcp_server = getattr(pymodbus_server, "StartTcpServer")
        start_tcp_server(context=self.context, address=("0.0.0.0", MODBUS_SERVER_CONFIG["port"]))


def main():
    runtime = PLCRuntime()
    runtime.run()


if __name__ == "__main__":
    main()
