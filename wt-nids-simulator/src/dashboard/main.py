"""Live SCADA + Network dashboard for the WT-NIDS simulator.

Reads runtime state from Redis (`sim:tick`, `sensor:plc{1,2,3}`, `act:plc{1,2,3}`,
`sim:label`, `sim:attack_state`) and pushes it to the browser as Server-Sent Events.

Run from the host with:
    docker compose up dashboard
Then open http://localhost:8080 from the Windows host browser.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path

import redis
from flask import Flask, Response, jsonify, render_template, request

from src.common.plant_config import (
    ACTUATOR_TAGS,
    SENSOR_TAGS,
    SUPPORTED_ATTACK_SCENARIOS,
)


REDIS_HOST = os.getenv("REDIS_HOST", "shared-state")
REDIS_PORT = int(os.getenv("REDIS_PORT", "6379"))
SSE_INTERVAL_SEC = float(os.getenv("DASHBOARD_SSE_INTERVAL_SEC", "0.2"))
HTTP_PORT = int(os.getenv("DASHBOARD_PORT", "8080"))

BASE_DIR = Path(__file__).parent
app = Flask(
    __name__,
    template_folder=str(BASE_DIR / "templates"),
    static_folder=str(BASE_DIR / "static"),
)


def _redis() -> redis.Redis:
    return redis.Redis(host=REDIS_HOST, port=REDIS_PORT, decode_responses=True)


def _read_snapshot(r: redis.Redis) -> dict:
    """Pull a single point-in-time snapshot of all dashboard data from Redis."""
    pipe = r.pipeline()
    pipe.get("sim:tick")
    pipe.get("sim:state")
    for plc_id in ("1", "2", "3"):
        pipe.hgetall(f"sensor:plc{plc_id}")
        pipe.hgetall(f"act:plc{plc_id}")
    pipe.hgetall("sim:label")
    pipe.hgetall("sim:attack_state")
    pipe.hgetall("sim:chem")          # Sprint 7 buffered chemistry diagnostics
    raw = pipe.execute()

    sim_tick = int(raw[0]) if raw[0] else 0
    sim_state = raw[1] or "idle"
    sensors = {"1": raw[2], "2": raw[4], "3": raw[6]}
    actuators = {"1": raw[3], "2": raw[5], "3": raw[7]}
    label = raw[8] or {}
    attack_state = raw[9] or {}
    chem = raw[10] or {}

    def _f(d: dict, k: str, default: float = 0.0) -> float:
        try:
            return float(d.get(k, default))
        except (TypeError, ValueError):
            return default

    def _b(d: dict, k: str) -> bool:
        v = d.get(k, "0")
        try:
            return bool(int(v))
        except (TypeError, ValueError):
            return False

    return {
        "tick": sim_tick,
        "state": sim_state,
        "sensors": {
            "LIT101": _f(sensors["1"], "LIT101"),
            "FIT101": _f(sensors["1"], "FIT101"),
            "LIT201": _f(sensors["2"], "LIT201"),
            "AIT201": _f(sensors["2"], "AIT201"),
            "FIT201": _f(sensors["2"], "FIT201"),
            "LIT301": _f(sensors["3"], "LIT301"),
            "AIT301": _f(sensors["3"], "AIT301"),
            "FIT301": _f(sensors["3"], "FIT301"),
        },
        "actuators": {
            "MV101": _b(actuators["1"], "MV101"),
            "P101":  _b(actuators["1"], "P101"),
            "P201":  _b(actuators["2"], "P201"),
            "MV201": _b(actuators["2"], "MV201"),
            "P301":  _b(actuators["3"], "P301"),
            "MV301": _b(actuators["3"], "MV301"),
            "MV302": _b(actuators["3"], "MV302"),
        },
        "label": {
            "label": int(label.get("label", "0") or 0),
            "scenario": label.get("scenario", "normal"),
            "details": label.get("details", ""),
        },
        "attack": {
            "enabled": (attack_state.get("enabled", "0") == "1"),
            "scenario": attack_state.get("scenario", "none"),
            "start_tick": int(attack_state.get("start_tick", "0") or 0),
            "duration_ticks": int(attack_state.get("duration_ticks", "0") or 0),
            "active": (attack_state.get("active", "0") == "1"),
        },
        "chem": {
            "tier": chem.get("tier", ""),
            "pH_T2_true":   _f(chem, "pH_T2_true"),
            "pH_T3_true":   _f(chem, "pH_T3_true"),
            "Cf_T3_true":   _f(chem, "Cf_T3_true"),
            "HOCl_T3":      _f(chem, "HOCl_T3_true"),
            "OCl_T3":       _f(chem, "OCl_T3_true"),
            "Alk_T2_meqL":  _f(chem, "Alk_T2_meqL"),
            "CT_T2_mmolL":  _f(chem, "CT_T2_mmolL"),
            "D_T3_mgL":     _f(chem, "D_T3_mgL"),
            "available":    bool(chem),
        },
    }


@app.route("/")
def index():
    return render_template(
        "index.html",
        scenarios=SUPPORTED_ATTACK_SCENARIOS,
        sensor_tags=SENSOR_TAGS,
        actuator_tags=ACTUATOR_TAGS,
    )


@app.route("/api/snapshot")
def api_snapshot():
    return jsonify(_read_snapshot(_redis()))


@app.route("/api/attack", methods=["POST"])
def api_attack():
    """Trigger or stop an attack via Redis attack:control hash.

    The physics service watches this key and applies the change at the next tick.
    """
    payload = request.get_json(silent=True) or {}
    action = (payload.get("action") or "").strip().lower()
    if action not in {"trigger", "stop", "clear"}:
        return jsonify({"ok": False, "error": "action must be trigger|stop|clear"}), 400

    cmd_id = f"ui-{uuid.uuid4().hex[:8]}"
    mapping = {"cmd_id": cmd_id, "action": action}
    if action == "trigger":
        scenario = (payload.get("scenario") or "").strip().lower()
        if scenario not in SUPPORTED_ATTACK_SCENARIOS:
            return jsonify({"ok": False, "error": f"unknown scenario: {scenario}"}), 400
        mapping["scenario"] = scenario
        mapping["start_tick"] = "now"
        mapping["duration_ticks"] = str(int(payload.get("duration_ticks") or 600))

    _redis().hset("attack:control", mapping=mapping)
    return jsonify({"ok": True, "cmd_id": cmd_id, "mapping": mapping})


@app.route("/events")
def events():
    """Server-Sent Events stream of dashboard snapshots."""

    def gen():
        r = _redis()
        last_tick = -1
        while True:
            try:
                snap = _read_snapshot(r)
            except redis.RedisError as e:
                yield f"event: error\ndata: {json.dumps({'error': str(e)})}\n\n"
                time.sleep(1.0)
                continue

            # Only push on tick change to avoid wasted bandwidth
            if snap["tick"] != last_tick:
                yield f"data: {json.dumps(snap)}\n\n"
                last_tick = snap["tick"]
            time.sleep(SSE_INTERVAL_SEC)

    return Response(gen(), mimetype="text/event-stream", headers={
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
        "Connection": "keep-alive",
    })


def main():
    app.run(host="0.0.0.0", port=HTTP_PORT, threaded=True, debug=False)


if __name__ == "__main__":
    main()
