"""Physics layer: tanks, pipes, chemistry.

Each module here is a pure stateful integrator:
  - construct with physical parameters
  - call ``step(dt_s, ...)`` to advance one timestep
  - read state from public attributes (or via the returned dataclass)

All time arguments are seconds (`dt_s`). All state arguments and returns
are in SI internal units (``m``, ``m³``, ``m³/s``, ``mol/L``, ``mg/L``).
See ``sim/units.py`` for conversions to/from display units.
"""
from .tank import Tank, TankStep
from .pipe import (
    MultiTracerPipe, MultiTracerPipeStep,
    NSegmentPipe, PipeStep, PureDelayPipe,
)
from .chemistry import (
    HplusCSTR, HplusStep,
    FreeChlorineCSTR, ChlorineStep,
)
from .sensor import (
    DEFAULT_SENSOR_SPECS, SENSOR_NAMES, SensorBank, SensorSpec,
)

__all__ = [
    "Tank", "TankStep",
    "PureDelayPipe", "NSegmentPipe", "PipeStep",
    "MultiTracerPipe", "MultiTracerPipeStep",
    "HplusCSTR", "HplusStep",
    "FreeChlorineCSTR", "ChlorineStep",
    "SensorBank", "SensorSpec", "DEFAULT_SENSOR_SPECS", "SENSOR_NAMES",
]
