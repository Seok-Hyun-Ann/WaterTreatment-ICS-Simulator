"""State lifecycle management.

`schema.py` defines *what* the state objects look like (immutable dataclasses).
This module defines *how* they flow:

  - :class:`StateBuffer` is the simulator's central registry. Every layer
    reads its inputs and writes its outputs through this buffer. The buffer
    enforces type discipline (you cannot accidentally read MeasuredState as
    TrueState) and gives each kind of state exactly one "latest committed"
    slot.
  - :class:`PLCScanContext` is the scoped object for one PLC scan cycle.
    It captures the input image at construction (so the scan sees a frozen
    snapshot regardless of what physics does mid-scan) and provides a mutable
    output staging area. Calling :meth:`PLCScanContext.commit` produces an
    immutable :class:`ActuatorCmd` and writes it to the buffer atomically.

This is the single-process equivalent of the input-image / program /
output-image cycle that a real PLC runs. See ``docs/state_lifecycle.md``
for the rationale.

Invariants enforced by this module:
  - No wall-clock anywhere.
  - StateBuffer holds *immutable* state objects (the dataclasses are frozen);
    "updating" replaces the slot with a new object.
  - HMI poll reads only what has been committed, never the live mid-scan state.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Dict, List, Mapping, Optional

from .schema import (
    ActuatorActual,
    ActuatorCmd,
    HMIVisible,
    LabelRow,
    MeasuredState,
    SensorInternalState,
    TrueState,
)


# ---------------------------------------------------------------------------
# StateBuffer — the simulator's central registry
# ---------------------------------------------------------------------------

class _NotSet:
    """Sentinel meaning "this slot has never been written"."""
    _instance = None
    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance
    def __repr__(self) -> str:
        return "<NOT_SET>"

NOT_SET = _NotSet()


class StateBuffer:
    """Single-process state registry.

    Holds the latest-committed instance of each state type and exposes
    typed get/set methods. Reading a slot that has never been written
    raises :class:`RuntimeError` — silent zeros would mask bugs.

    Per-PLC and per-HMI variants are keyed by a string id (``"plc1"``,
    ``"plc2"``, ``"plc3"``, ``"ops"``, ``"eng"``).
    """

    PLC_IDS = ("plc1", "plc2", "plc3")
    HMI_ROLES = ("ops", "eng")

    def __init__(self) -> None:
        self._true_state: Optional[TrueState] = None
        self._sensor_internal: Optional[SensorInternalState] = None
        self._measured: Dict[str, Optional[MeasuredState]] = {p: None for p in self.PLC_IDS}
        self._actuator_cmd: Optional[ActuatorCmd] = None
        self._actuator_actual: Optional[ActuatorActual] = None
        self._plc_tag_image: Dict[str, Optional[Mapping[str, float]]] = {p: None for p in self.PLC_IDS}
        self._hmi_visible: Dict[str, Optional[HMIVisible]] = {r: None for r in self.HMI_ROLES}
        self._labels: List[LabelRow] = []

    # ----- TrueState -----

    def set_true_state(self, state: TrueState) -> None:
        if not isinstance(state, TrueState):
            raise TypeError(f"expected TrueState, got {type(state).__name__}")
        self._true_state = state

    def get_true_state(self) -> TrueState:
        if self._true_state is None:
            raise RuntimeError("TrueState has not been set yet")
        return self._true_state

    def true_state_or_none(self) -> Optional[TrueState]:
        return self._true_state

    # ----- SensorInternalState -----

    def set_sensor_internal(self, state: SensorInternalState) -> None:
        if not isinstance(state, SensorInternalState):
            raise TypeError(f"expected SensorInternalState, got {type(state).__name__}")
        self._sensor_internal = state

    def get_sensor_internal(self) -> SensorInternalState:
        if self._sensor_internal is None:
            raise RuntimeError("SensorInternalState has not been set yet")
        return self._sensor_internal

    # ----- MeasuredState (per PLC) -----

    def set_measured(self, plc_id: str, state: MeasuredState) -> None:
        self._check_plc(plc_id)
        if not isinstance(state, MeasuredState):
            raise TypeError(f"expected MeasuredState, got {type(state).__name__}")
        self._measured[plc_id] = state

    def get_measured(self, plc_id: str) -> MeasuredState:
        self._check_plc(plc_id)
        v = self._measured[plc_id]
        if v is None:
            raise RuntimeError(f"MeasuredState for {plc_id} has not been set yet")
        return v

    # ----- ActuatorCmd / Actual -----

    def set_actuator_cmd(self, cmd: ActuatorCmd) -> None:
        if not isinstance(cmd, ActuatorCmd):
            raise TypeError(f"expected ActuatorCmd, got {type(cmd).__name__}")
        self._actuator_cmd = cmd

    def get_actuator_cmd(self) -> ActuatorCmd:
        if self._actuator_cmd is None:
            raise RuntimeError("ActuatorCmd has not been set yet")
        return self._actuator_cmd

    def actuator_cmd_or_none(self) -> Optional[ActuatorCmd]:
        return self._actuator_cmd

    def set_actuator_actual(self, actual: ActuatorActual) -> None:
        if not isinstance(actual, ActuatorActual):
            raise TypeError(f"expected ActuatorActual, got {type(actual).__name__}")
        self._actuator_actual = actual

    def get_actuator_actual(self) -> ActuatorActual:
        if self._actuator_actual is None:
            raise RuntimeError("ActuatorActual has not been set yet")
        return self._actuator_actual

    def actuator_actual_or_none(self) -> Optional[ActuatorActual]:
        return self._actuator_actual

    # ----- PLC tag image (network-visible PLC view) -----

    def set_plc_tag_image(self, plc_id: str, image: Mapping[str, float]) -> None:
        self._check_plc(plc_id)
        # Defensive copy: the image is what HMI polls; don't let writers
        # mutate it later.
        self._plc_tag_image[plc_id] = dict(image)

    def get_plc_tag_image(self, plc_id: str) -> Mapping[str, float]:
        self._check_plc(plc_id)
        v = self._plc_tag_image[plc_id]
        if v is None:
            raise RuntimeError(f"PLC tag image for {plc_id} has not been set yet")
        return dict(v)  # defensive copy

    def plc_tag_images(self) -> Dict[str, Mapping[str, float]]:
        """Return a defensive copy of all PLC tag images keyed by id.

        Slots that have never been set are simply absent from the result.
        """
        out: Dict[str, Mapping[str, float]] = {}
        for plc_id, img in self._plc_tag_image.items():
            if img is not None:
                out[plc_id] = dict(img)
        return out

    # ----- HMIVisible (per role) -----

    def set_hmi_visible(self, role: str, view: HMIVisible) -> None:
        self._check_hmi(role)
        if not isinstance(view, HMIVisible):
            raise TypeError(f"expected HMIVisible, got {type(view).__name__}")
        self._hmi_visible[role] = view

    def get_hmi_visible(self, role: str) -> HMIVisible:
        self._check_hmi(role)
        v = self._hmi_visible[role]
        if v is None:
            raise RuntimeError(f"HMIVisible for {role} has not been set yet")
        return v

    # ----- Labels (append-only log) -----

    def append_label(self, label: LabelRow) -> None:
        if not isinstance(label, LabelRow):
            raise TypeError(f"expected LabelRow, got {type(label).__name__}")
        self._labels.append(label)

    def labels(self) -> List[LabelRow]:
        return list(self._labels)

    def label_count(self) -> int:
        return len(self._labels)

    # ----- helpers -----

    def _check_plc(self, plc_id: str) -> None:
        if plc_id not in self._measured:
            raise KeyError(
                f"unknown PLC id {plc_id!r}; expected one of {self.PLC_IDS}"
            )

    def _check_hmi(self, role: str) -> None:
        if role not in self._hmi_visible:
            raise KeyError(
                f"unknown HMI role {role!r}; expected one of {self.HMI_ROLES}"
            )

    def __repr__(self) -> str:
        slots = []
        slots.append(f"true={'set' if self._true_state else 'unset'}")
        slots.append(f"sensors={'set' if self._sensor_internal else 'unset'}")
        m = sum(v is not None for v in self._measured.values())
        slots.append(f"measured={m}/{len(self._measured)}")
        slots.append(f"cmd={'set' if self._actuator_cmd else 'unset'}")
        slots.append(f"actual={'set' if self._actuator_actual else 'unset'}")
        slots.append(f"labels={len(self._labels)}")
        return f"StateBuffer({', '.join(slots)})"


# ---------------------------------------------------------------------------
# PLCScanContext — input image / output staging / commit
# ---------------------------------------------------------------------------

@dataclass
class PLCScanContext:
    """Scoped one-scan context for a PLC.

    The PLC layer constructs one of these at the start of each scan:

        ctx = PLCScanContext.begin(scan_idx=42, sim_time_s=2.1, measured=meas)

    Inside the scan it reads ``ctx.input_image`` (frozen) and records its
    decisions via :meth:`write` calls. At end-of-scan, :meth:`commit` produces
    an immutable :class:`ActuatorCmd`, which the caller writes back to the
    StateBuffer.

    The split between read and write is enforced: the input image is never
    mutated, and the output staging is never read mid-scan (callers should
    use the input image as the source of truth during the program phase).
    """

    scan_idx: int
    sim_time_s: float
    plc_id: str                      # "plc1" / "plc2" / "plc3"
    input_image: MeasuredState       # frozen snapshot
    _output: Dict[str, bool] = field(default_factory=dict)
    _committed: bool = False

    # Construction helpers --------------------------------------------------

    @classmethod
    def begin(
        cls,
        *,
        scan_idx: int,
        sim_time_s: float,
        plc_id: str,
        measured: MeasuredState,
    ) -> "PLCScanContext":
        """Open a new scan context. ``measured`` becomes the frozen input image."""
        if scan_idx < 0:
            raise ValueError(f"scan_idx must be >= 0, got {scan_idx}")
        if sim_time_s < 0:
            raise ValueError(f"sim_time_s must be >= 0, got {sim_time_s}")
        if plc_id not in StateBuffer.PLC_IDS:
            raise KeyError(f"unknown plc_id {plc_id!r}")
        if not isinstance(measured, MeasuredState):
            raise TypeError(
                f"measured must be MeasuredState, got {type(measured).__name__}"
            )
        return cls(
            scan_idx=scan_idx,
            sim_time_s=sim_time_s,
            plc_id=plc_id,
            input_image=measured,
        )

    # Mutation --------------------------------------------------------------

    def write(self, actuator_name: str, value: bool) -> None:
        """Stage one actuator coil decision. Cannot be called after commit."""
        if self._committed:
            raise RuntimeError(
                f"PLCScanContext for {self.plc_id} scan {self.scan_idx} "
                "is already committed; further writes are not allowed"
            )
        if not isinstance(actuator_name, str) or not actuator_name:
            raise ValueError(
                f"actuator_name must be a non-empty string, got {actuator_name!r}"
            )
        if not isinstance(value, bool):
            raise TypeError(
                f"value must be bool, got {type(value).__name__} (= {value!r})"
            )
        self._output[actuator_name] = value

    def staged(self) -> Mapping[str, bool]:
        """Read-only view of the current output staging area."""
        return dict(self._output)

    # Commit ----------------------------------------------------------------

    def commit(self, *, prior: Optional[ActuatorCmd] = None) -> ActuatorCmd:
        """Produce an immutable :class:`ActuatorCmd` from the staging area.

        Any actuator field not written during this scan retains its prior
        value (passed via ``prior``). If no prior is given and a field is
        missing, default False is used. This mirrors how a real PLC's
        output image evolves: unwritten coils retain their previous state.
        """
        if self._committed:
            raise RuntimeError(
                f"PLCScanContext for {self.plc_id} scan {self.scan_idx} is "
                "already committed"
            )

        coil_names = ("MV101", "P101", "P201", "MV201", "P301", "MV301", "MV302")

        def pick(name: str) -> bool:
            if name in self._output:
                return self._output[name]
            if prior is not None:
                return bool(getattr(prior, name))
            return False

        cmd = ActuatorCmd(
            scan_idx=self.scan_idx,
            sim_time_s=self.sim_time_s,
            **{name: pick(name) for name in coil_names},
        )
        self._committed = True
        return cmd

    @property
    def committed(self) -> bool:
        return self._committed
