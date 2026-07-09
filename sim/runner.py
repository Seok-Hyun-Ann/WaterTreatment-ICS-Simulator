"""Minimal tick-driven dispatcher.

The Runner ties a Clock to a set of layer-named callables and drives them
forward one tick at a time. The handlers are real PhysicsLayer / PLCLayer /
HMILayer step functions in production; tests use nop stubs.

Determinism: Runner introduces no time, no randomness. Given the same Clock
and the same handler set, ``run(N)`` returns identical statistics.
"""
from __future__ import annotations

from typing import Callable, Dict, List, Optional

from .clock import Clock


# A handler is invoked as ``handler(tick: int, sim_time_s: float)``.
LayerHandler = Callable[[int, float], None]


class Runner:
    """Drive a Clock and dispatch layer events per tick.

    Layers may be attached via :meth:`attach`. Layers without an attached
    handler are still iterated by the clock — Runner just doesn't invoke
    anything for them. This is intentional: `events_at(tick)` is the source
    of truth, even if no listener is wired up yet.
    """

    def __init__(self, clock: Clock):
        self.clock = clock
        self._handlers: Dict[str, LayerHandler] = {}
        self._invocations: Dict[str, int] = {}

    def attach(self, layer_name: str, handler: LayerHandler) -> None:
        """Bind a handler to a layer name. Replaces any previous handler.

        It is *not* an error to attach a handler for a layer that has not
        been registered with the clock — but the handler will simply never
        fire. This permits decoupled wiring and matches typical observer
        patterns. Strict checks can be added by the caller if desired.
        """
        if not isinstance(layer_name, str) or not layer_name:
            raise ValueError(
                f"layer_name must be a non-empty string, got {layer_name!r}"
            )
        if not callable(handler):
            raise TypeError(f"handler must be callable, got {type(handler).__name__}")
        self._handlers[layer_name] = handler

    def detach(self, layer_name: str) -> None:
        """Remove a previously-attached handler. Silent no-op if absent."""
        self._handlers.pop(layer_name, None)

    def step(self, tick: int) -> List[str]:
        """Advance one tick. Returns the layer names that fired this tick.

        For each name returned by ``clock.events_at(tick)``, the matching
        handler (if any) is invoked with ``(tick, sim_time_s)``.
        """
        sim_t = self.clock.sim_time(tick)
        fired = self.clock.events_at(tick)
        for name in fired:
            handler = self._handlers.get(name)
            if handler is not None:
                handler(tick, sim_t)
            self._invocations[name] = self._invocations.get(name, 0) + 1
        return fired

    def run(self, n_ticks: int, start_tick: int = 0) -> Dict[str, int]:
        """Run for ``n_ticks`` consecutive ticks, returning invocation counts.

        Counts include layers that fired but had no handler attached, so the
        result reflects the clock event sequence exactly.
        """
        if not isinstance(n_ticks, int) or n_ticks < 0:
            raise ValueError(f"n_ticks must be a non-negative int, got {n_ticks!r}")
        if not isinstance(start_tick, int) or start_tick < 0:
            raise ValueError(f"start_tick must be a non-negative int, got {start_tick!r}")
        for tick in range(start_tick, start_tick + n_ticks):
            self.step(tick)
        return self.invocations()

    def invocations(self) -> Dict[str, int]:
        """Return a defensive copy of the per-layer invocation counter."""
        return dict(self._invocations)

    def reset_counters(self) -> None:
        """Reset invocation counters without removing handler bindings."""
        self._invocations.clear()

    def __repr__(self) -> str:
        bound = ",".join(self._handlers.keys()) or "<none>"
        return f"Runner(clock={self.clock!r}, handlers=[{bound}])"
