"""Central tick scheduler.

A single-process Clock that tells callers which simulator layers are due to
run at each integer tick. Time is purely tick-derived (no wall-clock), so
two runs with identical registrations and identical input produce identical
event sequences forever.

Design memo: ``docs/time_layers.md``

Usage:

    >>> from sim.clock import Clock
    >>> c = Clock(base_dt_s=0.05)
    >>> c.register_layer("physics",   period_ticks=1)
    >>> c.register_layer("plc1_scan", period_ticks=20)
    >>> c.register_layer("hmi_eng",   period_ticks=40, phase_ticks=1)
    >>> c.events_at(0)
    ['physics', 'plc1_scan']
    >>> c.events_at(1)
    ['physics', 'hmi_eng']
    >>> c.sim_time(40)
    2.0

Invariants enforced by this module:
  - No ``time.time()`` or ``time.sleep()`` calls — purely tick-driven.
  - No randomness; same inputs → same outputs forever.
  - Layer registration order defines event ordering at any tick.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Mapping


DEFAULT_BASE_DT_S: float = 0.05  # 50 ms physics step


@dataclass(frozen=True)
class LayerSpec:
    """Description of a single registered layer.

    Attributes:
        name:        Human-readable identifier; must be unique within a Clock.
        period_ticks: Fires every `period_ticks` ticks. Must be ≥ 1.
        phase_ticks: First firing tick (and offset from period boundary).
                     Must satisfy 0 ≤ phase_ticks < period_ticks.
    """
    name: str
    period_ticks: int
    phase_ticks: int = 0


class Clock:
    """Single-process tick scheduler.

    Layers register themselves with a (period, phase) pair. The Clock answers
    two questions cheaply:
      - `should_run(tick, layer)`: is this layer due at this tick?
      - `events_at(tick)`: which layers are due, in registration order?

    Plus a `sim_time(tick)` derivation so the rest of the simulator never
    references wall-clock time.
    """

    def __init__(self, base_dt_s: float = DEFAULT_BASE_DT_S):
        if base_dt_s <= 0:
            raise ValueError(
                f"base_dt_s must be > 0 seconds, got {base_dt_s!r}"
            )
        self.base_dt_s: float = base_dt_s
        # Insertion-ordered list — drives deterministic event ordering.
        self._layers: List[LayerSpec] = []
        self._by_name: dict[str, LayerSpec] = {}

    # ----- Registration -----

    def register_layer(
        self,
        name: str,
        period_ticks: int,
        phase_ticks: int = 0,
    ) -> LayerSpec:
        """Register a new layer. Returns the LayerSpec for inspection."""
        if not isinstance(name, str) or not name:
            raise ValueError(f"Layer name must be a non-empty string, got {name!r}")
        if name in self._by_name:
            raise ValueError(f"Layer {name!r} already registered")
        if not isinstance(period_ticks, int) or period_ticks < 1:
            raise ValueError(
                f"period_ticks must be a positive int, got {period_ticks!r}"
            )
        if not isinstance(phase_ticks, int) or phase_ticks < 0:
            raise ValueError(
                f"phase_ticks must be a non-negative int, got {phase_ticks!r}"
            )
        if phase_ticks >= period_ticks:
            raise ValueError(
                f"phase_ticks ({phase_ticks}) must be < period_ticks ({period_ticks})"
            )

        spec = LayerSpec(name=name, period_ticks=period_ticks, phase_ticks=phase_ticks)
        self._layers.append(spec)
        self._by_name[name] = spec
        return spec

    # ----- Queries -----

    def should_run(self, tick: int, layer_name: str) -> bool:
        """Return True iff `layer_name` is due to fire at this tick."""
        if not isinstance(tick, int) or tick < 0:
            raise ValueError(f"tick must be a non-negative int, got {tick!r}")
        spec = self._by_name.get(layer_name)
        if spec is None:
            raise KeyError(f"Layer {layer_name!r} is not registered")
        offset = tick - spec.phase_ticks
        return offset >= 0 and (offset % spec.period_ticks) == 0

    def events_at(self, tick: int) -> List[str]:
        """Return the list of layer names due at `tick`, in registration order."""
        if not isinstance(tick, int) or tick < 0:
            raise ValueError(f"tick must be a non-negative int, got {tick!r}")
        out: List[str] = []
        for spec in self._layers:
            offset = tick - spec.phase_ticks
            if offset >= 0 and (offset % spec.period_ticks) == 0:
                out.append(spec.name)
        return out

    def sim_time(self, tick: int) -> float:
        """Convert a tick to simulated wall time (seconds).

        Pure function: ``tick * base_dt_s``. No randomness, no wall-clock.
        """
        if not isinstance(tick, int) or tick < 0:
            raise ValueError(f"tick must be a non-negative int, got {tick!r}")
        return tick * self.base_dt_s

    # ----- Introspection -----

    def layers(self) -> List[LayerSpec]:
        """Return registered layers, in registration order. Defensive copy."""
        return list(self._layers)

    def layer_specs(self) -> Mapping[str, LayerSpec]:
        """Return registered layers as {name: spec}. Defensive copy."""
        return dict(self._by_name)

    def __repr__(self) -> str:
        names = ",".join(s.name for s in self._layers) or "<none>"
        return f"Clock(base_dt_s={self.base_dt_s}, layers=[{names}])"


# ---------------------------------------------------------------------------
# Default WT-NIDS layer registration (used by tests and runner skeleton)
# ---------------------------------------------------------------------------

def make_default_clock(base_dt_s: float = DEFAULT_BASE_DT_S) -> Clock:
    """Build a Clock with the standard WT-NIDS layer set.

    Physics runs every tick (50 ms). PLCs and OPS HMI scan every 20 ticks
    (1 s). ENG HMI polls every 40 ticks (2 s), staggered one tick after the
    OPS HMI to mirror the original plant timing. Setpoint writes happen
    every 1200 ticks (1 minute).
    """
    c = Clock(base_dt_s=base_dt_s)
    c.register_layer("physics",        period_ticks=1)
    c.register_layer("plc1_scan",      period_ticks=20)
    c.register_layer("plc2_scan",      period_ticks=20)
    c.register_layer("plc3_scan",      period_ticks=20)
    c.register_layer("hmi_ops",        period_ticks=20)
    c.register_layer("hmi_eng",        period_ticks=40, phase_ticks=1)
    c.register_layer("setpoint_write", period_ticks=1200)
    return c
