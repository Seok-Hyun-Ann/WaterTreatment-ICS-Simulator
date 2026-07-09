from dataclasses import dataclass
from typing import Tuple


@dataclass(frozen=True)
class RegisterMap:
    sensor_start: int = 0
    sensor_count: int = 4
    setpoint_base: int = 10
    coil_start: int = 0


REG_MAP = RegisterMap()

# Sensor and actuator tag definitions by PLC
SENSOR_TAGS: dict[str, Tuple[str, ...]] = {
    "1": ("LIT101", "FIT101"),
    "2": ("LIT201", "AIT201", "FIT201"),
    "3": ("LIT301", "AIT301", "FIT301"),
}

ACTUATOR_TAGS: dict[str, Tuple[str, ...]] = {
    "1": ("MV101", "P101"),
    "2": ("P201", "MV201"),
    "3": ("P301", "MV301", "MV302"),
}

# Default setpoints per PLC
DEFAULT_SETPOINTS: dict[str, dict[str, float]] = {
    "2": {"SP_PH201": 7.0},
    "3": {"SP_CL301": 0.5},
}

SETPOINT_TAG_BY_PLC: dict[str, str] = {
    "2": "SP_PH201",
    "3": "SP_CL301",
}

# Setpoint ranges (min, max) for validation
SETPOINT_RANGES: dict[str, Tuple[float, float]] = {
    "SP_PH201": (0.0, 14.0),
    "SP_CL301": (0.0, 5.0),
}

# Modbus register scaling factors (raw = value * scale)
SCALE: dict[str, float] = {
    "LIT": 10.0,
    "FIT": 100.0,
    "AIT_PH": 100.0,
    "AIT_CL": 100.0,
}

PLC_MODBUS_LAYOUT: dict[str, dict[str, int]] = {
    "1": {"sensor_start": 0, "sensor_count": 4, "coil_start": 0, "coil_count": 3, "setpoint_base": 10},
    "2": {"sensor_start": 100, "sensor_count": 4, "coil_start": 100, "coil_count": 3, "setpoint_base": 110},
    "3": {"sensor_start": 200, "sensor_count": 4, "coil_start": 200, "coil_count": 3, "setpoint_base": 210},
}

# Control logic thresholds by stage
THRESHOLDS: dict[str, dict[str, float]] = {
    "stage1": {"high": 800.0, "low": 250.0, "ll": 220.0, "peer_high": 760.0, "peer_resume": 700.0, "hysteresis": 10.0},
    "stage2": {"high": 800.0, "low": 250.0, "ll": 220.0, "peer_high": 760.0, "peer_resume": 700.0, "hysteresis": 10.0},
    "stage3": {"low": 260.0, "high": 750.0},
}

# CSV output header
CSV_HEADER = [
    "sim_tick",
    "H101_mm",
    "FIT101_m3h",
    "H201_mm",
    "pH201",
    "FIT201_m3h",
    "H301_mm",
    "Cl301_mgL",
    "FIT301_m3h",
]

# Tank physical parameters (area_m2, height_max_m, height_init_m)
TANK_PARAMS: dict[str, tuple[float, float, float]] = {
    "t1": (1.5, 1.0, 0.5),
    "t2": (1.5, 1.0, 0.45),
    "t3": (1.8, 1.2, 0.55),
}

# Flow rates (m3/s) when valves/pumps are ON
FLOW_RATES: dict[str, float] = {
    "inlet": 8.0e-4,
    "pump": 7.0e-4,
    "outlet": 8.0e-4,
}

# HMI setpoint write configuration
HMI_SETPOINT_CFG: dict[str, dict[str, int]] = {
    "SP_PH201": {"base_raw": 700, "variance": 5},  # 7.0 +/- 0.05
    "SP_CL301": {"base_raw": 50, "variance": 5},   # 0.50 +/- 0.05
}

# Default HMI write interval (ticks)
HMI_WRITE_INTERVAL_TICKS = 60

# Attack scenario parameters
ATTACK_PARAMS: dict[str, dict[str, float]] = {
    "lit201_bias_high": {"bias": 120.0},
    "lit201_bias_low": {"bias": -80.0},
    "lit201_bias_mid": {"bias": 60.0},
    "ait301_bias_low": {"bias": -0.25},
    "ait301_bias_high": {"bias": 0.3},
    "fit201_bias_low": {"bias": -0.25},
    "fit201_bias_high": {"bias": 0.3},
    "lit301_bias_high": {"bias": 120.0},
    "lit301_bias_low": {"bias": -100.0},
    "lit101_bias_high": {"bias": 150.0},
    "lit101_bias_low": {"bias": -100.0},
    "ait201_bias_high": {"bias": 2.0},
    "ait201_bias_low": {"bias": -1.5},
}

# Default attack duration (ticks)
DEFAULT_ATTACK_DURATION_TICKS = 600

# Per-sensor noise profiles — each physical sensor gets an independent instance with a unique seed
SENSOR_NOISE_PROFILES: dict[str, dict] = {
    "LIT101": {"std": 0.4,   "drift_std": 0.001,  "spike_prob": 0.0,   "spike_mag": 0.0,  "seed": 101},
    "LIT201": {"std": 0.4,   "drift_std": 0.001,  "spike_prob": 0.0,   "spike_mag": 0.0,  "seed": 102},
    "LIT301": {"std": 0.4,   "drift_std": 0.001,  "spike_prob": 0.0,   "spike_mag": 0.0,  "seed": 103},
    "FIT101": {"std": 0.01,  "drift_std": 0.0002, "spike_prob": 0.0,   "spike_mag": 0.0,  "seed": 104},
    "FIT201": {"std": 0.01,  "drift_std": 0.0002, "spike_prob": 0.0,   "spike_mag": 0.0,  "seed": 105},
    "FIT301": {"std": 0.01,  "drift_std": 0.0002, "spike_prob": 0.0,   "spike_mag": 0.0,  "seed": 106},
    "AIT201": {"std": 0.02,  "drift_std": 0.0001, "spike_prob": 0.001, "spike_mag": 0.15, "seed": 107},
    "AIT301": {"std": 0.005, "drift_std": 0.0002, "spike_prob": 0.001, "spike_mag": 0.05, "seed": 108},
}

# Sensor register layout per PLC: ordered list of (tag, SCALE key, PLC_REGISTER_LIMITS key)
# Determines which sensors are written to Modbus holding registers, in what order.
SENSOR_REGISTER_LAYOUT: dict[str, list[tuple[str, str, str]]] = {
    "1": [
        ("LIT101", "LIT",    "LIT"),
        ("FIT101", "FIT",    "FIT"),
    ],
    "2": [
        ("LIT201", "LIT",    "LIT"),
        ("AIT201", "AIT_PH", "AIT_PH"),
        ("FIT201", "FIT",    "FIT"),
    ],
    "3": [
        ("LIT301", "LIT",    "LIT"),
        ("AIT301", "AIT_CL", "AIT_CL"),
        ("FIT301", "FIT",    "FIT"),
    ],
}

# Setpoint tag → Modbus SCALE key mapping (avoids hardcoded if/else in PLC logic)
SETPOINT_SCALE_KEY: dict[str, str] = {
    "SP_PH201": "AIT_PH",
    "SP_CL301": "AIT_CL",
}

# PLC control logic default sensor values
PLC_SENSOR_DEFAULTS: dict[str, float] = {
    "LIT101": 500.0,
    "LIT201": 500.0,
    "LIT301": 550.0,
    "AIT201": 7.0,
    "AIT301": 0.5,
    "FIT101": 0.0,
    "FIT201": 0.0,
    "FIT301": 0.0,
    "SP_PH201": 7.0,
    "SP_CL301": 0.5,
}

ACTUATOR_DEFAULTS: dict[str, int] = {
    "MV101": 1,
    "P101": 1,
    "P201": 1,
    "MV201": 0,
    "P301": 0,
    "MV301": 0,
    "MV302": 0,
}

# PLC deadband values
PLC_DEADBANDS: dict[str, float] = {
    "PH": 0.10,
    "CL": 0.15,
}

# Physical model constants
PHYSICS_CONSTANTS: dict[str, float] = {
    "inflow_ph": 6.8,
    "ph_init": 6.8,
    "cl_init_mg_l": 0.4,
    "ph_sensor_tau_sec": 20.0,
    "cl_sensor_tau_sec": 15.0,
}

# Unit conversion factors
CONVERSION_FACTORS: dict[str, float] = {
    "m_to_mm": 1000.0,
    "m3s_to_m3h": 3600.0,
}

# Modbus server configuration
MODBUS_SERVER_CONFIG: dict[str, int] = {
    "coil_block_size": 512,
    "hr_block_size": 512,
    "di_block_size": 32,
    "ir_block_size": 32,
    "port": 502,
}

# PLC register value limits
PLC_REGISTER_LIMITS: dict[str, tuple[int, int]] = {
    "LIT": (0, 65535),
    "FIT": (0, 65535),
    "AIT_PH": (0, 1400),
    "AIT_CL": (0, 1000),
    "UINT16": (0, 65535),
}

# Fallback hysteresis for level control when stage-specific value is missing
PLC_HYSTERESIS_DEFAULT = 10.0

# HMI timing configuration
HMI_TIMING: dict[str, float] = {
    "timeout_sec": 1.0,
    "ops_base_offset": 0.0,
    "eng_base_offset": 0.05,
    "stagger_sec": 0.1,
    "jitter_std": 0.01,
    "min_cycle_sec": 0.1,
}

# HMI defaults
HMI_DEFAULT_TARGETS = "plc1:502,plc2:502,plc3:502"
HMI_ROLE_SEEDS: dict[str, int] = {
    "ops": 42,
    "eng": 84,
    "default": 99,
}

# Attack scenarios and output schemas
SUPPORTED_ATTACK_SCENARIOS: tuple[str, ...] = (
    "mv201_stuck_on",
    "mv302_stuck_on",
    "p201_stuck_off",
    "mv101_stuck_off",
    "p301_stuck_off",
    "lit201_bias_high",
    "lit201_bias_low",
    "lit201_bias_mid",
    "ait301_bias_low",
    "ait301_bias_high",
    "fit201_bias_low",
    "fit201_bias_high",
    "lit301_bias_high",
    "lit301_bias_low",
    "lit101_bias_high",
    "lit101_bias_low",
    "ait201_bias_high",
    "ait201_bias_low",
)

LABEL_CSV_HEADER = ["sim_tick", "label", "scenario", "details"]

# Process model defaults
MODEL_DEFAULTS: dict[str, float] = {
    "ph_dose_target": 8.2,
    "ph_tau_sec": 12.0,  # time constant for pH first-order response (seconds)
    "ph_min": 0.0,
    "ph_max": 14.0,
    "cl_dose_rate_on": 0.003,  # mg/L/s - dosing rate when MV302 is ON
    "cl_decay_per_sec": 9.0e-4,  # /s - first-order decay constant
    "cl_min": 0.0,
    "cl_max": 5.0,
}
