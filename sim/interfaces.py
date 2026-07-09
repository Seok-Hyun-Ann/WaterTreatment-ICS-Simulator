"""Layer abstract base classes.

Every physics, sensor, actuator, PLC, and HMI implementation must subclass
the appropriate ABC here. This guarantees the contract between layers and
makes substitution (e.g., minimum-tier vs intermediate-tier physics) trivial.

The contracts here are intentionally minimal — only the per-tick step
signature each layer category must support.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Mapping

from .schema import (
    ActuatorActual,
    ActuatorCmd,
    HMIVisible,
    MeasuredState,
    SensorInternalState,
    TrueState,
)


class PhysicsLayer(ABC):
    """Continuous-time physics integration.

    Called every physics tick. Reads the current actuator actual position
    (post-ramp) and integrates one timestep forward, returning a new TrueState.
    """

    @abstractmethod
    def step(
        self,
        tick: int,
        dt_s: float,
        actuator_actual: ActuatorActual,
    ) -> TrueState:
        """Advance the physical state by `dt_s` seconds."""


class SensorLayer(ABC):
    """1st-order sensor dynamics + noise + sample-and-hold.

    Two-phase contract:
      - `step` runs every physics tick to advance internal sensor state
        (1st-order delay toward the true value plus drift/noise/spikes).
      - `sample` runs only at PLC scan tick; it produces the
        sample-and-held MeasuredState the PLC sees.
    """

    @abstractmethod
    def step(
        self,
        tick: int,
        dt_s: float,
        true_state: TrueState,
    ) -> SensorInternalState:
        """Update internal continuous-time sensor responses."""

    @abstractmethod
    def sample(
        self,
        tick: int,
        scan_idx: int,
        internal: SensorInternalState,
    ) -> MeasuredState:
        """Snapshot the internal state into a scan-aligned MeasuredState."""


class ActuatorLayer(ABC):
    """1st-order actuator ramp.

    Tracks the latest commanded value and integrates the actual fraction
    toward it every physics tick.
    """

    @abstractmethod
    def step(
        self,
        tick: int,
        dt_s: float,
        cmd: ActuatorCmd,
    ) -> ActuatorActual:
        """Advance ramp dynamics by one physics tick."""


class PLCLayer(ABC):
    """Discrete-time PLC scan.

    Single call per scan tick: reads the input image (MeasuredState), runs
    control logic, returns the output image (ActuatorCmd).
    """

    @abstractmethod
    def scan(
        self,
        scan_idx: int,
        sim_time_s: float,
        measured: MeasuredState,
    ) -> ActuatorCmd:
        """Run one PLC scan: input image → program → output image."""


class HMILayer(ABC):
    """HMI poll. Captures what's visible on the network at this tick."""

    @abstractmethod
    def poll(
        self,
        poll_idx: int,
        sim_time_s: float,
        plc_images: Mapping[str, Mapping[str, float]],
    ) -> HMIVisible:
        """Capture a snapshot of all PLC tag images visible at poll time."""
