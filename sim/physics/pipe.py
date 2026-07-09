"""Inter-stage transport pipes.

Two implementations are provided:

* :class:`PureDelayPipe` — FIFO delay line with residence time
  ``θ = V_pipe / Q``. Suitable for the minimum-tier model described in
  ``docs/pipe_delay.md``. Cheap, exactly preserves shape, and applies the
  right transport lag.

* :class:`NSegmentPipe` — N-segment advection (a chain of small CSTRs).
  As ``N → ∞`` this approaches plug flow; as ``N → 1`` it degenerates to
  a single CSTR with full mixing. Used for the *intermediate tier* where a
  pipe should also exhibit a small amount of dispersion.

Both pipes carry **two scalar tracers** along with the flow:

* ``c1`` — typically a chemistry concentration (e.g., [H⁺] in mol/L)
* ``c2`` — a second tracer (e.g., free chlorine in mg/L)

Carrying two channels in one pipe object avoids the trap of needing two
parallel pipes for the same physical line. If you need only one tracer,
ignore the second channel.

Determinism: no randomness, no wall-clock. Same inputs → same outputs.
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from typing import Deque, List, Tuple


@dataclass(frozen=True)
class PipeStep:
    """Result of one pipe step."""
    q_out_m3s: float        # outgoing volumetric flow at the downstream end
    c1_out: float           # tracer 1 leaving the pipe (e.g., [H⁺])
    c2_out: float           # tracer 2 leaving the pipe (e.g., free Cl)


def _finite(x: float) -> bool:
    try:
        return math.isfinite(float(x))
    except (TypeError, ValueError):
        return False


# ---------------------------------------------------------------------------
# Pure delay pipe
# ---------------------------------------------------------------------------

class PureDelayPipe:
    """FIFO delay line with residence time θ = V_pipe / Q.

    Implementation: a deque of ``(volume_packet, c1, c2)`` triples. On each
    step we push ``q_in * dt`` of volume tagged with the upstream tracer
    values onto the head, then pop ``q_out * dt`` from the tail. The tail's
    average concentration becomes ``c1_out`` / ``c2_out``.

    The "volume" of the pipe is implicit: the deque content sums to the
    pipe volume in steady state. The constructor pre-fills the pipe with
    its initial-condition tracer so that step zero already represents a
    pipe full of "nominal" water.
    """

    __slots__ = ("V_pipe_m3", "_packets", "_eps")

    def __init__(self, *, V_pipe_m3: float, c1_init: float = 0.0, c2_init: float = 0.0):
        if not _finite(V_pipe_m3) or V_pipe_m3 <= 0:
            raise ValueError(f"V_pipe_m3 must be > 0, got {V_pipe_m3!r}")
        if not _finite(c1_init) or not _finite(c2_init):
            raise ValueError("c1_init / c2_init must be finite")
        self.V_pipe_m3: float = V_pipe_m3
        # One initial packet representing the entire pipe volume.
        self._packets: Deque[Tuple[float, float, float]] = deque(
            [(V_pipe_m3, c1_init, c2_init)]
        )
        self._eps: float = 1e-15

    # ------------------------------------------------------------------

    def total_queued_volume_m3(self) -> float:
        return sum(p[0] for p in self._packets)

    def __len__(self) -> int:
        return len(self._packets)

    # ------------------------------------------------------------------

    def step(
        self,
        *,
        dt_s: float,
        q_in_m3s: float,
        c1_in: float,
        c2_in: float,
    ) -> PipeStep:
        """Advance pipe state by ``dt_s`` seconds.

        Push ``q_in * dt`` upstream-tagged packet onto the head; pop the
        same volume from the tail (mass-balanced — pipe runs full). Returns
        the volume-weighted average tracer of what was popped, which is the
        downstream concentration leaving the pipe over the timestep.

        ``q_out_m3s`` matches the requested ``q_in_m3s`` because the pipe is
        treated as incompressible and full. (For compressible / partial-fill
        pipes use a different model.)
        """
        if not _finite(dt_s) or dt_s <= 0:
            raise ValueError(f"dt_s must be > 0, got {dt_s!r}")
        if not _finite(q_in_m3s) or q_in_m3s < 0:
            raise ValueError(f"q_in_m3s must be ≥ 0, got {q_in_m3s!r}")
        if not _finite(c1_in) or not _finite(c2_in):
            raise ValueError("c1_in / c2_in must be finite")

        # Push the incoming packet (skip if zero-volume to keep the deque tight).
        Vpkt = q_in_m3s * dt_s
        if Vpkt > 0:
            self._packets.appendleft((Vpkt, c1_in, c2_in))

        # Pop the same volume from the tail.
        to_remove = Vpkt
        c1_acc = 0.0
        c2_acc = 0.0
        V_acc = 0.0
        while to_remove > self._eps and self._packets:
            Vp, c1p, c2p = self._packets[-1]
            take = min(to_remove, Vp)
            c1_acc += c1p * take
            c2_acc += c2p * take
            V_acc += take
            if take >= Vp - self._eps:
                self._packets.pop()
            else:
                self._packets[-1] = (Vp - take, c1p, c2p)
            to_remove -= take

        if V_acc > 0:
            c1_out = c1_acc / V_acc
            c2_out = c2_acc / V_acc
        else:
            # No flow at all this step → outflow concentration is the most
            # downstream packet's value (or zero if pipe is empty).
            if self._packets:
                _, c1p, c2p = self._packets[-1]
                c1_out, c2_out = c1p, c2p
            else:
                c1_out, c2_out = 0.0, 0.0

        return PipeStep(q_out_m3s=q_in_m3s, c1_out=c1_out, c2_out=c2_out)

    def __repr__(self) -> str:
        return (
            f"PureDelayPipe(V={self.V_pipe_m3} m³, "
            f"queued={self.total_queued_volume_m3():.4f} m³, "
            f"packets={len(self._packets)})"
        )


# ---------------------------------------------------------------------------
# N-segment advection pipe
# ---------------------------------------------------------------------------

class NSegmentPipe:
    """Chain of N small CSTRs in series.

    Each segment has volume ``V_seg = V_pipe / N``. The forward update is::

        c_j(k+1) = c_j(k) + dt/V_seg · (Q · (c_{j-1}(k) - c_j(k)))

    For Courant number ``Cr = Q·dt/V_seg ≤ 1`` the explicit scheme is
    stable. The constructor checks this and raises if a caller asks for a
    timestep that violates the bound.

    As ``N → ∞`` this approaches plug flow with the right residence time
    ``θ = V_pipe / Q``. Small ``N`` (3–5) gives a useful pipe model with
    mild numerical dispersion — appropriate for reactors / contact tanks.
    """

    __slots__ = ("V_pipe_m3", "n_segments", "V_seg_m3", "_c1", "_c2")

    def __init__(
        self,
        *,
        V_pipe_m3: float,
        n_segments: int,
        c1_init: float = 0.0,
        c2_init: float = 0.0,
    ):
        if not _finite(V_pipe_m3) or V_pipe_m3 <= 0:
            raise ValueError(f"V_pipe_m3 must be > 0, got {V_pipe_m3!r}")
        if not isinstance(n_segments, int) or n_segments < 1:
            raise ValueError(f"n_segments must be an int ≥ 1, got {n_segments!r}")
        if not _finite(c1_init) or not _finite(c2_init):
            raise ValueError("c1_init / c2_init must be finite")
        self.V_pipe_m3: float = V_pipe_m3
        self.n_segments: int = n_segments
        self.V_seg_m3: float = V_pipe_m3 / n_segments
        self._c1: List[float] = [c1_init] * n_segments
        self._c2: List[float] = [c2_init] * n_segments

    def step(
        self,
        *,
        dt_s: float,
        q_in_m3s: float,
        c1_in: float,
        c2_in: float,
    ) -> PipeStep:
        if not _finite(dt_s) or dt_s <= 0:
            raise ValueError(f"dt_s must be > 0, got {dt_s!r}")
        if not _finite(q_in_m3s) or q_in_m3s < 0:
            raise ValueError(f"q_in_m3s must be ≥ 0, got {q_in_m3s!r}")
        if not _finite(c1_in) or not _finite(c2_in):
            raise ValueError("c1_in / c2_in must be finite")

        Cr = q_in_m3s * dt_s / self.V_seg_m3
        if Cr > 1.0 + 1e-12:
            raise ValueError(
                f"Courant number {Cr:.4f} > 1 (q={q_in_m3s} m³/s, "
                f"dt={dt_s} s, V_seg={self.V_seg_m3} m³). "
                "Reduce dt or increase n_segments to satisfy CFL."
            )

        c1 = list(self._c1)
        c2 = list(self._c2)

        prev1 = c1_in
        prev2 = c2_in
        for j in range(self.n_segments):
            # advection from upstream segment / inlet
            c1[j] = c1[j] + Cr * (prev1 - c1[j])
            c2[j] = c2[j] + Cr * (prev2 - c2[j])
            prev1 = self._c1[j]
            prev2 = self._c2[j]

        c1_out = c1[-1]
        c2_out = c2[-1]

        self._c1 = c1
        self._c2 = c2

        return PipeStep(q_out_m3s=q_in_m3s, c1_out=c1_out, c2_out=c2_out)

    @property
    def c1_segments(self) -> List[float]:
        return list(self._c1)

    @property
    def c2_segments(self) -> List[float]:
        return list(self._c2)

    def __repr__(self) -> str:
        return (
            f"NSegmentPipe(V={self.V_pipe_m3} m³, n={self.n_segments}, "
            f"V_seg={self.V_seg_m3:.4f} m³)"
        )


# ---------------------------------------------------------------------------
# Multi-tracer pure-delay pipe (used by the buffered chemistry tier).
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class MultiTracerPipeStep:
    """Result of a multi-tracer pipe step. ``tracers`` is a list of outlet
    concentrations in the same order they were supplied to ``step``."""
    q_out_m3s: float
    tracers: Tuple[float, ...]


class MultiTracerPipe:
    """Pure-delay pipe carrying an arbitrary number of scalar tracers.

    Used by the buffered chemistry tier where each pipe must transport
    [H⁺], free Cl, alkalinity, total carbonate, and chlorine demand
    (5 tracers). Behaviour is identical to :class:`PureDelayPipe` for each
    tracer independently, but uses one shared FIFO ring so volumes and
    timing match exactly.

    The number of tracers is fixed at construction time; mismatched call
    arguments raise ``ValueError``.
    """

    __slots__ = ("V_pipe_m3", "n_tracers", "_packets", "_eps")

    def __init__(
        self,
        *,
        V_pipe_m3: float,
        tracer_inits: Tuple[float, ...],
    ):
        if not _finite(V_pipe_m3) or V_pipe_m3 <= 0:
            raise ValueError(f"V_pipe_m3 must be > 0, got {V_pipe_m3!r}")
        if not tracer_inits:
            raise ValueError("tracer_inits must be a non-empty tuple")
        for v in tracer_inits:
            if not _finite(v):
                raise ValueError(f"tracer init must be finite, got {v!r}")
        self.V_pipe_m3: float = V_pipe_m3
        self.n_tracers: int = len(tracer_inits)
        # Each packet: (volume, tracer_tuple)
        self._packets: Deque[Tuple[float, Tuple[float, ...]]] = deque(
            [(V_pipe_m3, tuple(tracer_inits))]
        )
        self._eps: float = 1e-15

    def total_queued_volume_m3(self) -> float:
        return sum(p[0] for p in self._packets)

    def __len__(self) -> int:
        return len(self._packets)

    def step(
        self,
        *,
        dt_s: float,
        q_in_m3s: float,
        tracers_in: Tuple[float, ...],
    ) -> MultiTracerPipeStep:
        if not _finite(dt_s) or dt_s <= 0:
            raise ValueError(f"dt_s must be > 0, got {dt_s!r}")
        if not _finite(q_in_m3s) or q_in_m3s < 0:
            raise ValueError(f"q_in_m3s must be ≥ 0, got {q_in_m3s!r}")
        if len(tracers_in) != self.n_tracers:
            raise ValueError(
                f"tracers_in must have {self.n_tracers} values, "
                f"got {len(tracers_in)}"
            )
        for v in tracers_in:
            if not _finite(v):
                raise ValueError("tracers_in must all be finite")

        Vpkt = q_in_m3s * dt_s
        if Vpkt > 0:
            self._packets.appendleft((Vpkt, tuple(tracers_in)))

        to_remove = Vpkt
        accum = [0.0] * self.n_tracers
        V_acc = 0.0
        while to_remove > self._eps and self._packets:
            Vp, cs = self._packets[-1]
            take = min(to_remove, Vp)
            for i in range(self.n_tracers):
                accum[i] += cs[i] * take
            V_acc += take
            if take >= Vp - self._eps:
                self._packets.pop()
            else:
                self._packets[-1] = (Vp - take, cs)
            to_remove -= take

        if V_acc > 0:
            outs = tuple(accum[i] / V_acc for i in range(self.n_tracers))
        else:
            if self._packets:
                outs = self._packets[-1][1]
            else:
                outs = tuple([0.0] * self.n_tracers)

        return MultiTracerPipeStep(q_out_m3s=q_in_m3s, tracers=outs)

    def __repr__(self) -> str:
        return (
            f"MultiTracerPipe(V={self.V_pipe_m3} m³, n_tracers={self.n_tracers}, "
            f"packets={len(self._packets)})"
        )
