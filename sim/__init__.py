"""Simulator core for the WT-NIDS rebuild.

Public API, grouped by concern:

Architecture (clock, runner, layer ABCs, state, schema):
    Clock, LayerSpec, make_default_clock, DEFAULT_BASE_DT_S
    Runner
    PhysicsLayer, SensorLayer, ActuatorLayer, PLCLayer, HMILayer
    TrueState, SensorInternalState, MeasuredState,
    ActuatorCmd, ActuatorActual, HMIVisible, LabelRow
    StateBuffer, PLCScanContext

Physics (tank mass balance, pipe transport, chemistry):
    Tank, TankStep
    PureDelayPipe, NSegmentPipe, PipeStep
    HplusCSTR, HplusStep
    FreeChlorineCSTR, ChlorineStep

Dynamics and control (actuator ramps, sensor dynamics, PLC logic):
    ActuatorRamp, RampSpec, DEFAULT_RAMP_SPECS, ACTUATOR_NAMES
    SensorBank, SensorSpec, DEFAULT_SENSOR_SPECS, SENSOR_NAMES
    Stage1PLC, Stage2PLC, Stage3PLC

End-to-end runtime and logging:
    WTNIDSRuntime
    CSVWriter

Buffered chemistry and declarative attack scripting:
    BufferedHplusCSTR, BufferedHplusStep, solve_pH_from_alkalinity
    FreeChlorineDemandCSTR, ChlorineDemandStep
    AttackEvent, AttackTimeline
"""
from .actuator import (
    ACTUATOR_NAMES,
    DEFAULT_RAMP_SPECS,
    ActuatorRamp,
    RampSpec,
)
from .clock import Clock, LayerSpec, make_default_clock, DEFAULT_BASE_DT_S
from .interfaces import (
    ActuatorLayer,
    HMILayer,
    PhysicsLayer,
    PLCLayer,
    SensorLayer,
)
from .attacks import AttackEvent, AttackTimeline
from .physics.chemistry import (
    BufferedHplusCSTR,
    BufferedHplusStep,
    ChlorineDemandStep,
    ChlorineStep,
    FreeChlorineCSTR,
    FreeChlorineDemandCSTR,
    HplusCSTR,
    HplusStep,
    solve_pH_from_alkalinity,
)
from .physics.pipe import NSegmentPipe, PipeStep, PureDelayPipe
from .physics.sensor import (
    DEFAULT_SENSOR_SPECS,
    SENSOR_NAMES,
    SensorBank,
    SensorSpec,
)
from .physics.tank import Tank, TankStep
from .logging import CSVWriter
from .plc import Stage1PLC, Stage2PLC, Stage3PLC
from .runner import Runner
from .runtime import WTNIDSRuntime
from .schema import (
    ActuatorActual,
    ActuatorCmd,
    HMIVisible,
    LabelRow,
    MeasuredState,
    SensorInternalState,
    TrueState,
)
from .state import PLCScanContext, StateBuffer

__all__ = [
    # clock
    "Clock", "LayerSpec", "make_default_clock", "DEFAULT_BASE_DT_S",
    # runner
    "Runner",
    # interfaces
    "PhysicsLayer", "SensorLayer", "ActuatorLayer", "PLCLayer", "HMILayer",
    # schema
    "TrueState", "SensorInternalState", "MeasuredState",
    "ActuatorCmd", "ActuatorActual", "HMIVisible", "LabelRow",
    # state
    "StateBuffer", "PLCScanContext",
    # physics
    "Tank", "TankStep",
    "PureDelayPipe", "NSegmentPipe", "PipeStep",
    "HplusCSTR", "HplusStep",
    "FreeChlorineCSTR", "ChlorineStep",
    # sensor
    "SensorBank", "SensorSpec", "DEFAULT_SENSOR_SPECS", "SENSOR_NAMES",
    # actuator
    "ActuatorRamp", "RampSpec", "DEFAULT_RAMP_SPECS", "ACTUATOR_NAMES",
    # plc
    "Stage1PLC", "Stage2PLC", "Stage3PLC",
    # runtime + logging
    "WTNIDSRuntime", "CSVWriter",
    # buffered chemistry + attack scripting
    "BufferedHplusCSTR", "BufferedHplusStep", "solve_pH_from_alkalinity",
    "FreeChlorineDemandCSTR", "ChlorineDemandStep",
    "AttackEvent", "AttackTimeline",
]
