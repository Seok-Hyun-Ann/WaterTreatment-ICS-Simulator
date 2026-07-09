"""Declarative attack scenarios.

A campaign is a list of :class:`AttackEvent` records. Each event specifies a
*target*, a *value*, and a *time window* (start_tick, duration_ticks). The
:class:`AttackTimeline` wraps the runtime: at every tick it activates the
events that just fired, deactivates ones that just ended, and updates the
runtime accordingly.

This is the single-process equivalent of attacker container scripts in the
legacy stack. It produces the same *physical* effect (sensor bias, actuator
override) without needing Modbus / Redis. The Docker integration layer
generates real Modbus FC05/FC06 traffic from a network-side attacker
container instead; this module is the cheapest way to produce labelled
attack traces in a pure Python run.

Each event also carries ATT&CK metadata (technique id, target stage) that
the runtime stores in :class:`~sim.schema.LabelRow` rows for the logger.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Mapping, Optional, Sequence

from .schema import LabelRow


# ---------------------------------------------------------------------------
# Event types
# ---------------------------------------------------------------------------

VALID_KINDS = {"sensor_bias", "actuator_force", "modify_setpoint"}
VALID_TARGETS = {"sensor", "actuator", "plc_tag", "hmi_write", "pipe", "network"}


@dataclass(frozen=True)
class AttackEvent:
    """One scheduled attack event.

    Attributes:
      kind:           ``sensor_bias`` | ``actuator_force`` | ``modify_setpoint``
      target:         The simulator-side identifier:
                        - sensor_bias: sensor name (e.g. "LIT201")
                        - actuator_force: reserved (handled by the runtime hook
                          inside the Docker integration layer)
                        - modify_setpoint: "SP_PH201" or "SP_CL301"
      value:          Numeric value (bias mm/pH/mg/L; setpoint value).
      start_tick:     First tick at which the event is active.
      duration_ticks: Number of ticks the event remains active.
      attack_type:    Short classifier: bias, stuck_on, stuck_off, ...
      attack_target:  One of VALID_TARGETS; consumed by LabelRow.
      attack_stage:   1, 2 or 3.
      mitre_id:       e.g. "T0856", "T0836"; informational.
      note:           Free-form note for traceability.
    """
    kind: str
    target: str
    value: float
    start_tick: int
    duration_ticks: int
    attack_type: str = "bias"
    attack_target: str = "sensor"
    attack_stage: int = 0
    mitre_id: str = ""
    note: str = ""

    def __post_init__(self) -> None:
        if self.kind not in VALID_KINDS:
            raise ValueError(f"kind must be one of {VALID_KINDS}, got {self.kind!r}")
        if self.attack_target and self.attack_target not in VALID_TARGETS:
            raise ValueError(
                f"attack_target must be one of {VALID_TARGETS}, got {self.attack_target!r}"
            )
        if self.start_tick < 0:
            raise ValueError(f"start_tick must be ≥ 0, got {self.start_tick!r}")
        if self.duration_ticks < 1:
            raise ValueError(f"duration_ticks must be ≥ 1, got {self.duration_ticks!r}")
        if self.attack_stage not in (0, 1, 2, 3):
            raise ValueError(f"attack_stage must be in {{0,1,2,3}}, got {self.attack_stage!r}")

    @property
    def end_tick(self) -> int:
        return self.start_tick + self.duration_ticks


@dataclass
class AttackTimeline:
    """A scheduled list of :class:`AttackEvent`.

    Construct from a list, JSON file, or dict and apply per-tick to a
    runtime. The timeline records its own state of which events are
    currently active for label generation.
    """

    events: List[AttackEvent] = field(default_factory=list)
    _active: List[AttackEvent] = field(default_factory=list, init=False)
    _started: set = field(default_factory=set, init=False)
    _ended: set = field(default_factory=set, init=False)

    # ----- Construction helpers -----

    @classmethod
    def from_dicts(cls, dicts: Sequence[Mapping]) -> "AttackTimeline":
        return cls(events=[AttackEvent(**d) for d in dicts])

    @classmethod
    def from_json(cls, path: str | Path) -> "AttackTimeline":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(data, list):
            raise ValueError("Top-level JSON must be a list of event dicts")
        return cls.from_dicts(data)

    # ----- Per-tick driver -----

    def apply(self, runtime, tick: int) -> None:
        """Activate / deactivate events on the runtime for the current tick.

        ``runtime`` is a :class:`~sim.runtime.WTNIDSRuntime`. We use only its
        public hooks (``set_sensor_bias``, ``clear_sensor_bias``, setpoint
        attributes) so this module remains decoupled from internal layout.
        """
        # Fire events that just started
        for ev in self.events:
            if ev.start_tick == tick:
                self._activate(runtime, ev)
                self._started.add(id(ev))
                self._active.append(ev)

        # End events that just finished
        ended_now = [ev for ev in self._active if ev.end_tick == tick]
        for ev in ended_now:
            self._deactivate(runtime, ev)
            self._active.remove(ev)
            self._ended.add(id(ev))

    def label_for(self, tick: int, sim_time_s: float) -> LabelRow:
        """Build a LabelRow for the current tick reflecting active attacks.

        If no attack is active, returns a normal label. If multiple
        attacks overlap, returns one that summarises them as
        "compound" — we record the highest-severity event's metadata.
        """
        if not self._active:
            return LabelRow(tick=tick, sim_time_s=sim_time_s, mode="normal")
        primary = self._active[0]   # first-active wins for primary metadata
        return LabelRow(
            tick=tick, sim_time_s=sim_time_s,
            mode="attack",
            attack_active=True,
            attack_type=primary.attack_type,
            attack_target=primary.attack_target,
            attack_stage=primary.attack_stage,
            root_cause=primary.mitre_id or primary.note,
            # This driver only affects the simulator side. The Docker
            # integration layer's network attacker container is what sets
            # observable_on_network=True.
            observable_on_network=False,
            observable_on_process=True,
        )

    # ----- Private dispatch -----

    def _activate(self, runtime, ev: AttackEvent) -> None:
        if ev.kind == "sensor_bias":
            runtime.set_sensor_bias(ev.target, ev.value)
        elif ev.kind == "modify_setpoint":
            self._set_setpoint(runtime, ev.target, ev.value)
        elif ev.kind == "actuator_force":
            # Force/release the coil through the runtime hook. The
            # integration layer publishes the same effect via a Redis hash.
            runtime.set_actuator_force(ev.target, int(bool(ev.value)))

    def _deactivate(self, runtime, ev: AttackEvent) -> None:
        if ev.kind == "sensor_bias":
            runtime.set_sensor_bias(ev.target, 0.0)
        elif ev.kind == "modify_setpoint":
            self._restore_setpoint(runtime, ev.target)
        elif ev.kind == "actuator_force":
            runtime.clear_actuator_force(ev.target)

    def _set_setpoint(self, runtime, name: str, value: float) -> None:
        if name == "SP_PH201":
            runtime.setpoint_pH = value
        elif name == "SP_CL301":
            runtime.setpoint_Cl_mgL = value
        else:
            raise KeyError(f"unknown setpoint target {name!r}")

    def _restore_setpoint(self, runtime, name: str) -> None:
        # Simple restore policy: revert to plant_config defaults.
        from .config import SP_CL301, SP_PH201
        if name == "SP_PH201":
            runtime.setpoint_pH = SP_PH201.default
        elif name == "SP_CL301":
            runtime.setpoint_Cl_mgL = SP_CL301.default

    def __repr__(self) -> str:
        return (
            f"AttackTimeline(events={len(self.events)}, "
            f"active={len(self._active)}, started={len(self._started)}, "
            f"ended={len(self._ended)})"
        )
