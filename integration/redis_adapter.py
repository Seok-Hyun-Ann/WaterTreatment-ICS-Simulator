"""Map between :class:`~sim.state.StateBuffer` and the legacy Redis schema.

The legacy ``wt-nids-simulator`` stack uses these Redis keys:

  * ``sim:tick``                  — string int, monotonic
  * ``sim:state``                 — "running" | "idle"
  * ``sensor:plc{1,2,3}``         — hash of sensor values (LIT mm, FIT m³/h, AIT pH/mg/L)
  * ``act:plc{1,2,3}``            — hash of actuator coils (0/1)
  * ``sp:plc{2,3}``               — hash of setpoint values
  * ``sim:label``                 — hash with label/scenario/details for current tick
  * ``sim:attack_state``          — physics-level attack window
  * ``sim:ready``, ``sim:start_ts`` — sync barriers

This adapter writes these keys from the new core's StateBuffer + the
runtime's setpoint attributes, so the legacy plc / hmi / attacker /
capture / dashboard containers don't need any change.

The adapter is a thin translation layer:

    runtime.step(tick)                       → state lives in StateBuffer
    adapter.publish(runtime, tick)            → mirrored to Redis hashes
"""
from __future__ import annotations

from typing import Any

from sim.runtime import WTNIDSRuntime


class LegacyRedisAdapter:
    """Translate StateBuffer → legacy Redis hashes.

    The Redis client is passed in to keep this module importable without
    a Redis package installed (tests use a mock client).
    """

    def __init__(self, redis_client: Any):
        self.r = redis_client

    # ------------------------------------------------------------------
    # Sync barriers (mark physics_v2 as ready to start)
    # ------------------------------------------------------------------

    def mark_ready(self, service_name: str = "physics") -> None:
        self.r.sadd("sim:ready", service_name)

    def start_simulation(self, sim_start_ts: float) -> None:
        # Legacy sim_sync.SimSync.start_simulation behaviour
        pipe = self.r.pipeline()
        pipe.set("sim:start_ts", f"{sim_start_ts:.6f}")
        pipe.set("sim:tick", "0")
        pipe.set("sim:state", "running")
        pipe.execute()

    # ------------------------------------------------------------------
    # Per-tick publish
    # ------------------------------------------------------------------

    def publish(self, runtime: WTNIDSRuntime, tick: int) -> None:
        """Mirror current StateBuffer + setpoint config to Redis."""
        self.r.set("sim:tick", str(tick))

        # Sensors — the legacy schema expects per-PLC hashes with the same
        # tag names the original simulator uses. We pull the PLC tag images
        # from the buffer (already populated by the runtime).
        for plc_id in ("plc1", "plc2", "plc3"):
            try:
                img = runtime.buffer.get_plc_tag_image(plc_id)
            except RuntimeError:
                continue
            sensor_hash = self._sensors_only(plc_id, img)
            actuator_hash = self._actuators_only(plc_id, img)
            if sensor_hash:
                self.r.hset(f"sensor:{plc_id}", mapping=self._stringify(sensor_hash))
            if actuator_hash:
                self.r.hset(f"act:{plc_id}", mapping=self._stringify(actuator_hash))

        # Setpoints
        self.r.hset("sp:plc2", mapping={"SP_PH201": f"{runtime.setpoint_pH:.3f}"})
        self.r.hset("sp:plc3", mapping={"SP_CL301": f"{runtime.setpoint_Cl_mgL:.3f}"})

        # Buffered chemistry diagnostics — extra hash so the legacy
        # schema is unchanged but the dashboard can opt-in.
        try:
            ts = runtime.buffer.get_true_state()
        except RuntimeError:
            return
        chem: dict = {
            "tier": runtime.chemistry_tier,
            "pH_T2_true": f"{ts.pH_T2:.4f}",
            "Cf_T3_true": f"{ts.Cf_T3_mgL:.4f}",
            "HOCl_T3_true": f"{ts.HOCl_T3_mgL:.4f}",
            "OCl_T3_true":  f"{ts.OCl_T3_mgL:.4f}",
            "H_T2_molL":    f"{ts.H_T2_molL:.6e}",
        }
        if ts.Alk_T2_eqL is not None:
            chem["Alk_T2_meqL"] = f"{ts.Alk_T2_eqL * 1000:.4f}"
        if ts.CT_T2_molL is not None:
            chem["CT_T2_mmolL"] = f"{ts.CT_T2_molL * 1000:.4f}"
        if ts.D_T3_mgL is not None:
            chem["D_T3_mgL"] = f"{ts.D_T3_mgL:.4f}"
        if ts.H_T3_molL is not None:
            import math
            pH_T3 = -math.log10(max(ts.H_T3_molL, 1e-14))
            chem["pH_T3_true"] = f"{pH_T3:.4f}"
            chem["H_T3_molL"]  = f"{ts.H_T3_molL:.6e}"
        self.r.hset("sim:chem", mapping=chem)

    def publish_label(self, tick: int, *, label: int, scenario: str, details: str) -> None:
        self.r.hset("sim:label", mapping={
            "tick": str(tick),
            "label": str(label),
            "scenario": scenario,
            "details": details,
        })

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    @staticmethod
    def _sensors_only(plc_id: str, img: dict) -> dict:
        keys_for = {
            "plc1": ("LIT101", "FIT101"),
            "plc2": ("LIT201", "AIT201", "FIT201"),
            "plc3": ("LIT301", "AIT301", "FIT301"),
        }[plc_id]
        return {k: img[k] for k in keys_for if k in img}

    @staticmethod
    def _actuators_only(plc_id: str, img: dict) -> dict:
        keys_for = {
            "plc1": ("MV101", "P101"),
            "plc2": ("P201", "MV201"),
            "plc3": ("P301", "MV301", "MV302"),
        }[plc_id]
        return {k: int(img[k]) for k in keys_for if k in img}

    @staticmethod
    def _stringify(d: dict) -> dict:
        out = {}
        for k, v in d.items():
            if isinstance(v, bool):
                out[k] = "1" if v else "0"
            elif isinstance(v, float):
                out[k] = f"{v:.4f}"
            else:
                out[k] = str(v)
        return out
