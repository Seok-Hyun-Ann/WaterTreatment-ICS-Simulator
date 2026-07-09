"""physics_v2 — drop-in replacement for the legacy physics container.

Runs the new :class:`~sim.runtime.WTNIDSRuntime` and mirrors every tick to
Redis using :class:`~integration.redis_adapter.LegacyRedisAdapter` so the
legacy plc / hmi / attacker / capture / dashboard containers continue to
work unchanged.

Environment variables (all optional, sensible defaults):
  REDIS_HOST              default "shared-state"
  REDIS_PORT              default "6379"
  SIM_TIMESTEP_SEC        default 0.05  (must match Clock.base_dt_s)
  CSV_WRITE_INTERVAL_TICKS default 20  (1 row per second)
  OUTPUT_DIR              default /data/output
  SEED                    default 0
  EXPECTED_READY_COUNT    default "6"  (kept for parity with legacy)
  CLOCK_MASTER            default "1"  (this container is the clock master)

This is a single-process implementation: physics, sensor, actuator, PLC
logic all run inside this one container. The legacy ``plc1`` / ``plc2`` /
``plc3`` / ``hmi1`` / ``hmi2`` containers can still be brought up — they
will see the Redis state mirrored from physics_v2 and proceed as usual.
This means the ATTACK SCENARIO TRAFFIC (Modbus FC05/06, scans, DoS,
ARP MitM) all works exactly like before.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

import redis

from sim.logging import CSVWriter
from sim.runtime import VALID_ACTUATORS, WTNIDSRuntime

from integration.redis_adapter import LegacyRedisAdapter


def _env(name: str, default: str) -> str:
    return os.getenv(name, default)


def _wait_until_running(adapter: LegacyRedisAdapter, *, expected_ready: int,
                         timeout_sec: float = 120.0) -> None:
    """If we are clock-master, mark ready and start the simulation when
    enough services have joined. Otherwise, wait until the master starts."""
    is_master = _env("CLOCK_MASTER", "1") == "1"
    adapter.mark_ready("physics")

    if is_master:
        deadline = time.time() + timeout_sec
        while True:
            ready = adapter.r.scard("sim:ready")
            if ready >= expected_ready:
                adapter.start_simulation(time.time())
                return
            if time.time() > deadline:
                # Don't block the simulator forever — start anyway and log
                print(f"[physics_v2] timeout waiting for {expected_ready} "
                      f"ready services (have {ready}); starting anyway.")
                adapter.start_simulation(time.time())
                return
            time.sleep(0.1)
    else:
        while adapter.r.get("sim:state") != "running":
            time.sleep(0.1)


def main() -> None:
    host = _env("REDIS_HOST", "shared-state")
    port = int(_env("REDIS_PORT", "6379"))
    expected_ready = int(_env("EXPECTED_READY_COUNT", "6"))
    csv_interval = int(_env("CSV_WRITE_INTERVAL_TICKS", "20"))
    output_dir = Path(_env("OUTPUT_DIR", "/data/output"))
    seed = int(_env("SEED", "0"))
    timestep = float(_env("SIM_TIMESTEP_SEC", "0.05"))
    chemistry_tier = _env("CHEMISTRY_TIER", "simple").strip().lower()
    if chemistry_tier not in ("simple", "buffered"):
        print(f"[physics_v2] WARNING: invalid CHEMISTRY_TIER {chemistry_tier!r}; "
              "falling back to 'simple'")
        chemistry_tier = "simple"

    output_dir.mkdir(parents=True, exist_ok=True)
    csv_path = output_dir / "process_data_v2.csv"
    label_path = output_dir / "labels_timeline_v2.csv"

    r = redis.Redis(host=host, port=port, decode_responses=True)
    adapter = LegacyRedisAdapter(r)

    print(f"[physics_v2] redis={host}:{port} seed={seed} dt={timestep}s "
          f"csv={csv_path}")
    _wait_until_running(adapter, expected_ready=expected_ready)
    print(f"[physics_v2] simulation start, runtime ticking forward")

    runtime = WTNIDSRuntime(seed=seed, chemistry_tier=chemistry_tier)
    print(f"[physics_v2] chemistry_tier={chemistry_tier}")
    if abs(runtime.clock.base_dt_s - timestep) > 1e-12:
        print(f"[physics_v2] WARNING: SIM_TIMESTEP_SEC ({timestep}) does not "
              f"match Clock base_dt_s ({runtime.clock.base_dt_s}). Using clock value.")
    timestep = runtime.clock.base_dt_s

    tick = 0
    next_csv_at = 0
    csv_writer = CSVWriter(csv_path, flush_every=200)

    # Attack monitor: at every PLC scan boundary (20 ticks) we read the
    # following redis hashes and mirror them onto the runtime hooks:
    #   attack:control            spoof scenarios (e.g. "lit201_bias_high")
    #   attack:actuator_force     hash {coil_name: 0/1, ...}
    #   attack:setpoint_override  hash {SP_PH201: float, SP_CL301: float}
    # Empty / removed entries auto-restore default operation.
    default_setpoint_pH = runtime.setpoint_pH
    default_setpoint_Cl = runtime.setpoint_Cl_mgL

    try:
        while True:
            cycle_start = time.time()

            # ---- Apply attack injections at every PLC scan boundary -------
            if tick % 20 == 0:
                _apply_attacks(runtime, r,
                               default_setpoint_pH=default_setpoint_pH,
                               default_setpoint_Cl=default_setpoint_Cl)

            runtime.step(tick)
            adapter.publish(runtime, tick)

            if tick >= next_csv_at:
                csv_writer.write_snapshot(
                    tick=tick, sim_time_s=runtime.clock.sim_time(tick),
                    buffer=runtime.buffer, scan_idx=tick // 20,
                )
                next_csv_at = tick + csv_interval

            tick += 1

            elapsed = time.time() - cycle_start
            sleep_for = timestep - elapsed
            if sleep_for > 0:
                time.sleep(sleep_for)
    finally:
        csv_writer.close()
        r.set("sim:state", "stopped")


# ---------------------------------------------------------------------------
# Attack-monitor helper
# ---------------------------------------------------------------------------

# Spoof scenario name → (sensor, bias) pairs.
SPOOF_SCENARIOS: dict[str, tuple[str, float]] = {
    "lit101_bias_high": ("LIT101",  150.0),
    "lit101_bias_low":  ("LIT101", -100.0),
    "lit201_bias_high": ("LIT201",  120.0),
    "lit201_bias_mid":  ("LIT201",   60.0),
    "lit201_bias_low":  ("LIT201",  -80.0),
    "lit301_bias_high": ("LIT301",  120.0),
    "lit301_bias_low":  ("LIT301", -100.0),
    "ait201_bias_high": ("AIT201",   2.0),
    "ait201_bias_low":  ("AIT201",  -1.5),
    "ait301_bias_high": ("AIT301",   0.30),
    "ait301_bias_low":  ("AIT301",  -0.25),
    "fit201_bias_high": ("FIT201",   0.30),
    "fit201_bias_low":  ("FIT201",  -0.25),
}


def _apply_attacks(runtime, r, *,
                   default_setpoint_pH, default_setpoint_Cl) -> None:
    """Read attack-related Redis hashes and mirror them onto runtime hooks.

    Empty / removed redis entries auto-restore default operation:
      * sensor bias  → cleared
      * actuator force → released
      * setpoint     → reset to default_setpoint_*
    """
    # ---- (1) Spoof / sensor bias (legacy attack:control) ------------------
    try:
        ctrl = r.hgetall("attack:control")
    except Exception:
        ctrl = {}
    if ctrl:
        action = ctrl.get("action", "")
        scenario = ctrl.get("scenario", "")
        if action == "trigger" and scenario in SPOOF_SCENARIOS:
            sensor, bias = SPOOF_SCENARIOS[scenario]
            runtime.set_sensor_bias(sensor, bias)
        elif action == "stop":
            runtime.clear_sensor_bias()

    # ---- (2) Actuator force (attack:actuator_force, v2 only) --------------
    try:
        force = r.hgetall("attack:actuator_force")
    except Exception:
        force = {}
    # Build the desired force-set from redis; coerce values to {0,1}
    desired: dict[str, int] = {}
    if isinstance(force, dict):
        for k, v in force.items():
            if k in VALID_ACTUATORS:
                try:
                    desired[k] = 1 if int(v) != 0 else 0
                except (TypeError, ValueError):
                    continue
    # Sync runtime force-state with redis: drop removed, add/update remaining
    for name in list(runtime.active_actuator_forces):
        if name not in desired:
            runtime.clear_actuator_force(name)
    for name, val in desired.items():
        runtime.set_actuator_force(name, val)

    # ---- (3) Setpoint override (attack:setpoint_override, v2 only) -------
    try:
        sp = r.hgetall("attack:setpoint_override")
    except Exception:
        sp = {}
    if not isinstance(sp, dict):
        sp = {}
    if "SP_PH201" in sp:
        try:
            runtime.setpoint_pH = float(sp["SP_PH201"])
        except (TypeError, ValueError):
            pass
    else:
        runtime.setpoint_pH = default_setpoint_pH
    if "SP_CL301" in sp:
        try:
            runtime.setpoint_Cl_mgL = float(sp["SP_CL301"])
        except (TypeError, ValueError):
            pass
    else:
        runtime.setpoint_Cl_mgL = default_setpoint_Cl


if __name__ == "__main__":
    main()
