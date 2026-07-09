"""Stage 2 PLC — P201 (T2→T3 pump) and MV201 (pH dose valve).

Inputs (from MeasuredState):
  - LIT201 (T2 level, mm)         — pump gating
  - LIT301 (T3 level, mm)         — peer-tank gating
  - AIT201 (T2 pH measurement)    — pH controller input

Setpoint:
  - SP_PH201 — currently passed in via ``setpoint`` argument. In the Docker
    integration layer this value comes from the PLC's holding register
    (HR110), where the ENG HMI writes it via Modbus FC06.

Outputs (ActuatorCmd, via PLCScanContext):
  - P201  — symmetric hysteresis around `low_mm`, peer-blocked by T3.
  - MV201 — pH controller with deadband (open when AIT201 < SP - db,
            close when AIT201 > SP + db).

Both P201 and MV201 use prior memory. The reference simulator's MV201 had
a deadband-symmetric formulation but its pump P201 reset to 1 every scan.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..config import DEADBANDS, SP_PH201, STAGE2_THRESHOLDS, LevelThresholds
from ..interfaces import PLCLayer
from ..schema import ActuatorCmd, MeasuredState
from ..state import PLCScanContext


@dataclass
class Stage2PLC(PLCLayer):
    """PLC2 control logic with prior-state hysteresis on both coils."""

    thresholds: LevelThresholds = STAGE2_THRESHOLDS
    deadband_pH: float = DEADBANDS.pH
    plc_id: str = "plc2"

    def scan(
        self,
        scan_idx: int,
        sim_time_s: float,
        measured: MeasuredState,
        *,
        prior_cmd: ActuatorCmd | None = None,
        setpoint_pH: float = SP_PH201.default,
    ) -> ActuatorCmd:
        ctx = PLCScanContext.begin(
            scan_idx=scan_idx,
            sim_time_s=sim_time_s,
            plc_id=self.plc_id,
            measured=measured,
        )

        t = self.thresholds
        lit201 = ctx.input_image.LIT201_meas
        ait201 = ctx.input_image.AIT201_meas
        lit301 = ctx.input_image.LIT301_meas

        # ----- P201 (T2 → T3 pump) — prior-memory hysteresis -----
        prior_p201 = bool(getattr(prior_cmd, "P201")) if prior_cmd is not None else False
        p201_new = prior_p201
        if lit201 <= t.ll_mm or lit301 >= t.peer_high_mm:
            p201_new = False
        elif (lit201 > (t.low_mm + t.hysteresis_mm) and
              lit301 < t.peer_resume_mm):
            p201_new = True
        ctx.write("P201", p201_new)

        # ----- MV201 (pH dose) — deadband around setpoint -----
        # Open below SP - db (need to raise pH); close above SP + db.
        # Hold otherwise (prior memory).
        prior_mv201 = bool(getattr(prior_cmd, "MV201")) if prior_cmd is not None else False
        if ait201 < (setpoint_pH - self.deadband_pH):
            ctx.write("MV201", True)
        elif ait201 > (setpoint_pH + self.deadband_pH):
            ctx.write("MV201", False)
        else:
            ctx.write("MV201", prior_mv201)

        return ctx.commit(prior=prior_cmd)
