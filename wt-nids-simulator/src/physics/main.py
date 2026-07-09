import csv
import os
import time
from dataclasses import dataclass
from pathlib import Path

from src.common.plant_config import (
    ACTUATOR_DEFAULTS,
    ACTUATOR_TAGS,
    ATTACK_PARAMS,
    CONVERSION_FACTORS,
    CSV_HEADER,
    DEFAULT_ATTACK_DURATION_TICKS,
    FLOW_RATES,
    LABEL_CSV_HEADER,
    MODEL_DEFAULTS,
    PHYSICS_CONSTANTS,
    SENSOR_TAGS,
    SENSOR_NOISE_PROFILES,
    SUPPORTED_ATTACK_SCENARIOS,
    TANK_PARAMS,
)
from src.common.redis_state import RedisState
from src.common.sim_sync import SimSync
from src.physics.models import ChlorineModel, FirstOrderSensor, PHModel, SensorNoise, Tank


@dataclass(frozen=True)
class AttackPlan:
    enabled: bool
    scenario: str
    start_tick: int
    duration_ticks: int

    def is_active(self, tick: int) -> bool:
        if not self.enabled:
            return False
        if tick < self.start_tick:
            return False
        return tick < (self.start_tick + self.duration_ticks)


class PhysicsRuntime:
    def __init__(self):
        self.sync = SimSync()
        self.r = self.sync.r
        self.state = RedisState(self.r)

        self.timestep = float(os.getenv("SIM_TIMESTEP_SEC", "0.05"))
        self.csv_interval_ticks = int(os.getenv("CSV_WRITE_INTERVAL_TICKS", "20"))
        self.output_dir = Path(os.getenv("OUTPUT_DIR", "/data/output"))

        self.attack_plan = self._load_attack_plan()
        self.last_control_cmd_id = ""

        self._init_csv_writers()
        self._init_tanks()
        self._init_models()
        self._init_noise_profiles()

    def _load_attack_plan(self) -> AttackPlan:
        enabled = os.getenv("ATTACK_ENABLED", "0") == "1"
        scenario = os.getenv("ATTACK_SCENARIO", "none").strip().lower()
        start_tick = int(os.getenv("ATTACK_START_TICK", "0"))
        duration_ticks = int(os.getenv("ATTACK_DURATION_TICKS", "0"))
        if scenario not in SUPPORTED_ATTACK_SCENARIOS:
            enabled = False
            scenario = "none"
        return AttackPlan(enabled=enabled, scenario=scenario, start_tick=start_tick, duration_ticks=duration_ticks)

    def _init_csv_writers(self):
        self.csv_path, self.fallback_csv_path = self._init_csv_path("process_data.csv", CSV_HEADER)
        self.active_csv_path = self.csv_path
        self.label_path, self.fallback_label_path = self._init_csv_path(
            "labels_timeline.csv", LABEL_CSV_HEADER
        )
        self.active_label_path = self.label_path

    def _init_csv_path(self, csv_filename: str, header: list[str]) -> tuple[Path, Path]:
        self.output_dir.mkdir(parents=True, exist_ok=True)
        csv_path = self.output_dir / csv_filename
        fallback_csv_path = Path("/tmp") / csv_filename

        try:
            self._ensure_csv_header(csv_path, header)
            return csv_path, fallback_csv_path
        except PermissionError:
            try:
                if csv_path.exists():
                    csv_path.unlink()
                self._ensure_csv_header(csv_path, header)
                return csv_path, fallback_csv_path
            except Exception:
                self._ensure_csv_header(fallback_csv_path, header)
                return fallback_csv_path, fallback_csv_path

    def _ensure_csv_header(self, path: Path, header: list[str]):
        if not path.exists():
            with path.open("w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow(header)

    def _init_tanks(self):
        t1_params = TANK_PARAMS["t1"]
        t2_params = TANK_PARAMS["t2"]
        t3_params = TANK_PARAMS["t3"]

        self.t1 = Tank(area_m2=t1_params[0], height_max_m=t1_params[1], height_init_m=t1_params[2])
        self.t2 = Tank(area_m2=t2_params[0], height_max_m=t2_params[1], height_init_m=t2_params[2])
        self.t3 = Tank(area_m2=t3_params[0], height_max_m=t3_params[1], height_init_m=t3_params[2])

    def _init_models(self):
        self.ph_model = PHModel(
            ph_init=PHYSICS_CONSTANTS["ph_init"],
            tau_sec=MODEL_DEFAULTS["ph_tau_sec"],
            dose_target=MODEL_DEFAULTS["ph_dose_target"],
            ph_min=MODEL_DEFAULTS["ph_min"],
            ph_max=MODEL_DEFAULTS["ph_max"],
        )
        self.cl_model = ChlorineModel(
            cl_init_mg_l=PHYSICS_CONSTANTS["cl_init_mg_l"],
            decay_per_sec=MODEL_DEFAULTS["cl_decay_per_sec"],
            dose_rate_on=MODEL_DEFAULTS["cl_dose_rate_on"],
            cl_min=MODEL_DEFAULTS["cl_min"],
            cl_max=MODEL_DEFAULTS["cl_max"],
        )

        self.ph_sensor_dyn = FirstOrderSensor(
            tau_sec=PHYSICS_CONSTANTS["ph_sensor_tau_sec"], init_value=PHYSICS_CONSTANTS["ph_init"]
        )
        self.cl_sensor_dyn = FirstOrderSensor(
            tau_sec=PHYSICS_CONSTANTS["cl_sensor_tau_sec"], init_value=PHYSICS_CONSTANTS["cl_init_mg_l"]
        )

    def _init_noise_profiles(self):
        self.sensor_noise: dict[str, SensorNoise] = {
            tag: self._create_noise(profile)
            for tag, profile in SENSOR_NOISE_PROFILES.items()
        }

    def _create_noise(self, profile: dict) -> SensorNoise:
        return SensorNoise(
            std=profile["std"],
            drift_std=profile["drift_std"],
            spike_prob=profile["spike_prob"],
            spike_mag=profile["spike_mag"],
            seed=profile["seed"],
        )

    def _read_bool_hash(self, key: str, field: str, default: int) -> bool:
        val = self.r.hget(key, field)
        if val is None:
            self.r.hset(key, field, default)
            return bool(default)
        return bool(int(val))

    def _parse_int(self, value: str | None, default: int) -> int:
        if value is None:
            return default
        try:
            return int(value)
        except ValueError:
            return default

    def _update_attack_plan_from_control(self, tick: int) -> None:
        control = self.r.hgetall("attack:control")
        cmd_id = control.get("cmd_id", "")
        if not cmd_id or cmd_id == self.last_control_cmd_id:
            return

        action = control.get("action", "").strip().lower()
        updated = self.attack_plan

        if action == "trigger":
            scenario = control.get("scenario", self.attack_plan.scenario).strip().lower()
            if scenario in SUPPORTED_ATTACK_SCENARIOS:
                start_raw = control.get("start_tick", "now").strip().lower()
                start_tick = tick if start_raw in ("", "now") else self._parse_int(start_raw, tick)
                duration_ticks = max(1, self._parse_int(control.get("duration_ticks"), DEFAULT_ATTACK_DURATION_TICKS))
                updated = AttackPlan(
                    enabled=True,
                    scenario=scenario,
                    start_tick=start_tick,
                    duration_ticks=duration_ticks,
                )
        elif action in {"stop", "clear"}:
            updated = AttackPlan(enabled=False, scenario="none", start_tick=tick, duration_ticks=0)

        self.attack_plan = updated
        self.last_control_cmd_id = cmd_id

        self.r.hset(
            "sim:attack_control_ack",
            mapping={
                "cmd_id": cmd_id,
                "action": action,
                "applied_tick": str(tick),
                "enabled": "1" if updated.enabled else "0",
                "scenario": updated.scenario,
                "start_tick": str(updated.start_tick),
                "duration_ticks": str(updated.duration_ticks),
            },
        )

    def _apply_attack_on_actuators(self, tick: int, actuators: dict[str, bool]) -> tuple[dict[str, bool], str]:
        if not self.attack_plan.is_active(tick):
            return actuators, ""
        updated = dict(actuators)
        details = ""

        if self.attack_plan.scenario == "mv201_stuck_on":
            updated["mv201"] = True
            details = "force_mv201_on"
        elif self.attack_plan.scenario == "mv302_stuck_on":
            updated["mv302"] = True
            details = "force_mv302_on"
        elif self.attack_plan.scenario == "p201_stuck_off":
            updated["p201"] = False
            details = "force_p201_off"
        elif self.attack_plan.scenario == "mv101_stuck_off":
            updated["mv101"] = False
            details = "force_mv101_off"
        elif self.attack_plan.scenario == "p301_stuck_off":
            updated["p301"] = False
            details = "force_p301_off"
        return updated, details

    def _apply_attack_on_sensors(self, tick: int, sensors: dict[str, float]) -> tuple[dict[str, float], str]:
        if not self.attack_plan.is_active(tick):
            return sensors, ""
        updated = dict(sensors)
        details = ""

        scenario = self.attack_plan.scenario
        if scenario in ATTACK_PARAMS:
            bias = ATTACK_PARAMS[scenario]["bias"]
            # Extract sensor tag from scenario name (e.g. "lit201_bias_high" -> "lit201")
            parts = scenario.split("_bias_")
            if len(parts) == 2:
                tag = parts[0]
                if tag in updated:
                    updated[tag] = max(0.0, updated[tag] + bias)
                    sign = "plus" if bias >= 0 else "minus"
                    details = f"bias_{tag}_{sign}_{abs(bias)}"
        return updated, details

    def _read_actuators(self) -> dict[str, bool]:
        state: dict[str, bool] = {}
        for plc_id, actuator_tags in ACTUATOR_TAGS.items():
            key = self.state.actuator_key(plc_id)
            for tag in actuator_tags:
                default = ACTUATOR_DEFAULTS[tag]
                state[tag.lower()] = self._read_bool_hash(key, tag, default)
        return state

    def _calculate_flows(self, actuators: dict[str, bool]) -> dict[str, float]:
        mv101 = actuators["mv101"]
        p101 = actuators["p101"]
        p201 = actuators["p201"]
        p301 = actuators["p301"]
        mv301 = actuators["mv301"]

        t1_has_liquid = self.t1.height_m > 0.0
        t2_has_liquid = self.t2.height_m > 0.0
        t3_has_liquid = self.t3.height_m > 0.0

        t1_can_fill = self.t1.height_m < self.t1.height_max_m
        t2_can_fill = self.t2.height_m < self.t2.height_max_m
        t3_can_fill = self.t3.height_m < self.t3.height_max_m

        return {
            "q_in_1": FLOW_RATES["inlet"] if (mv101 and t1_can_fill) else 0.0,
            "q_12": FLOW_RATES["pump"] if (p101 and t1_has_liquid and t2_can_fill) else 0.0,
            "q_23": FLOW_RATES["pump"] if (p201 and t2_has_liquid and t3_can_fill) else 0.0,
            "q_out_3": FLOW_RATES["outlet"] if (p301 and mv301 and t3_has_liquid) else 0.0,
        }

    def _step_physics(self, flows: dict[str, float]) -> tuple[float, float, float]:
        dt = self.timestep
        h1 = self.t1.step(q_in_m3s=flows["q_in_1"], q_out_m3s=flows["q_12"], dt_sec=dt)
        h2 = self.t2.step(q_in_m3s=flows["q_12"], q_out_m3s=flows["q_23"], dt_sec=dt)
        h3 = self.t3.step(q_in_m3s=flows["q_23"], q_out_m3s=flows["q_out_3"], dt_sec=dt)
        return h1, h2, h3

    def _step_chemistry(self, mv201: bool, mv302: bool) -> tuple[float, float, float, float]:
        dt = self.timestep

        ph_true = self.ph_model.step(
            base_dose_on=mv201, inflow_ph=PHYSICS_CONSTANTS["inflow_ph"], dt_sec=dt
        )
        ph_measured = self.ph_sensor_dyn.step(ph_true, dt)

        cl_true = self.cl_model.step(dosing_on=mv302, dt_sec=dt)
        cl_measured = self.cl_sensor_dyn.step(cl_true, dt)

        return ph_true, ph_measured, cl_true, cl_measured

    def _apply_sensor_noise(self, h1: float, h2: float, h3: float, flows: dict[str, float]) -> dict[str, float]:
        m_to_mm = CONVERSION_FACTORS["m_to_mm"]
        m3s_to_m3h = CONVERSION_FACTORS["m3s_to_m3h"]
        n = self.sensor_noise

        return {
            "lit101": max(0.0, n["LIT101"].apply(h1 * m_to_mm, dt_sec=self.timestep)),
            "lit201": max(0.0, n["LIT201"].apply(h2 * m_to_mm, dt_sec=self.timestep)),
            "lit301": max(0.0, n["LIT301"].apply(h3 * m_to_mm, dt_sec=self.timestep)),
            "fit101": max(0.0, n["FIT101"].apply(flows["q_in_1"] * m3s_to_m3h, dt_sec=self.timestep)),
            "fit201": max(0.0, n["FIT201"].apply(flows["q_12"] * m3s_to_m3h, dt_sec=self.timestep)),
            "fit301": max(0.0, n["FIT301"].apply(flows["q_out_3"] * m3s_to_m3h, dt_sec=self.timestep)),
        }

    def _apply_analyzer_noise(self, ph_measured: float, cl_measured: float) -> tuple[float, float]:
        n = self.sensor_noise
        ait201 = min(
            MODEL_DEFAULTS["ph_max"],
            max(MODEL_DEFAULTS["ph_min"], n["AIT201"].apply(ph_measured, dt_sec=self.timestep)),
        )
        ait301 = max(MODEL_DEFAULTS["cl_min"], n["AIT301"].apply(cl_measured, dt_sec=self.timestep))
        return ait201, ait301

    def _publish_sensors(self, sensors: dict[str, float], ait201: float, ait301: float):
        sensor_values = dict(sensors)
        sensor_values["ait201"] = ait201
        sensor_values["ait301"] = ait301

        all_mapping: dict[str, str] = {}
        for plc_id, tags in SENSOR_TAGS.items():
            plc_mapping: dict[str, str] = {}
            for tag in tags:
                key = tag.lower()
                value = sensor_values[key]
                if tag.startswith("LIT"):
                    formatted = f"{value:.3f}"
                else:
                    formatted = f"{value:.4f}"
                plc_mapping[tag] = formatted
                all_mapping[tag] = formatted

            self.r.hset(self.state.sensor_key(plc_id), mapping=plc_mapping)

        self.r.hset("sensor:all", mapping=all_mapping)

    def _write_csv_row(self, csv_path: Path, fallback_path: Path, row: list, header: list[str]) -> Path:
        try:
            with csv_path.open("a", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow(row)
            return csv_path
        except PermissionError:
            if csv_path != fallback_path:
                try:
                    if csv_path.exists():
                        csv_path.unlink()
                    self._ensure_csv_header(csv_path, header)
                    with csv_path.open("a", newline="", encoding="utf-8") as f:
                        writer = csv.writer(f)
                        writer.writerow(row)
                    return csv_path
                except Exception:
                    pass

            self._ensure_csv_header(fallback_path, header)
            with fallback_path.open("a", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow(row)
            return fallback_path

    def _write_outputs(self, tick: int, sensors: dict[str, float], ait201: float, ait301: float, detail: str):
        if tick % self.csv_interval_ticks != 0:
            return

        row = [
            tick,
            f"{sensors['lit101']:.3f}",
            f"{sensors['fit101']:.4f}",
            f"{sensors['lit201']:.3f}",
            f"{ait201:.4f}",
            f"{sensors['fit201']:.4f}",
            f"{sensors['lit301']:.3f}",
            f"{ait301:.4f}",
            f"{sensors['fit301']:.4f}",
        ]
        self.active_csv_path = self._write_csv_row(
            self.active_csv_path, self.fallback_csv_path, row, CSV_HEADER
        )

        label = 1 if self.attack_plan.is_active(tick) else 0
        label_row = [tick, label, self.attack_plan.scenario if label else "normal", detail]
        self.active_label_path = self._write_csv_row(
            self.active_label_path, self.fallback_label_path, label_row, LABEL_CSV_HEADER
        )

        self.r.hset(
            "sim:label",
            mapping={
                "tick": str(tick),
                "label": str(label),
                "scenario": self.attack_plan.scenario if label else "normal",
                "details": detail,
            },
        )
        self.r.hset(
            "sim:attack_state",
            mapping={
                "enabled": "1" if self.attack_plan.enabled else "0",
                "scenario": self.attack_plan.scenario,
                "start_tick": str(self.attack_plan.start_tick),
                "duration_ticks": str(self.attack_plan.duration_ticks),
                "active": "1" if self.attack_plan.is_active(tick) else "0",
            },
        )

    def step(self, tick: int) -> None:
        self._update_attack_plan_from_control(tick)

        actuator_state = self._read_actuators()
        actuator_state, attack_detail_act = self._apply_attack_on_actuators(tick, actuator_state)

        flows = self._calculate_flows(actuator_state)
        h1, h2, h3 = self._step_physics(flows)

        _, ph_measured, _, cl_measured = self._step_chemistry(
            actuator_state["mv201"], actuator_state["mv302"]
        )

        sensor_state = self._apply_sensor_noise(h1, h2, h3, flows)
        ait201, ait301 = self._apply_analyzer_noise(ph_measured, cl_measured)

        sensor_state_with_analyzers = {
            **sensor_state,
            "ait201": ait201,
            "ait301": ait301,
        }
        sensor_state_with_analyzers, attack_detail_sensor = self._apply_attack_on_sensors(
            tick, sensor_state_with_analyzers
        )

        self._publish_sensors(
            sensor_state_with_analyzers,
            sensor_state_with_analyzers["ait201"],
            sensor_state_with_analyzers["ait301"],
        )

        detail = attack_detail_act or attack_detail_sensor
        self._write_outputs(
            tick,
            sensor_state_with_analyzers,
            sensor_state_with_analyzers["ait201"],
            sensor_state_with_analyzers["ait301"],
            detail,
        )

    def run(self):
        self.sync.mark_ready()
        if os.getenv("CLOCK_MASTER", "0") == "1":
            self.sync.await_all_ready()
            self.sync.start_simulation()
        else:
            self.sync.await_running()

        tick = 0
        while True:
            started = time.time()
            self.step(tick)
            tick += 1
            self.r.set("sim:tick", tick)
            self.sync.sleep_cycle(self.timestep, started)


def main():
    runtime = PhysicsRuntime()
    runtime.run()


if __name__ == "__main__":
    main()
