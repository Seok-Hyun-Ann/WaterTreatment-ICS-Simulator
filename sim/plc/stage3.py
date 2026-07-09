"""Stage 3 PLC — P301 (outlet pump), MV301 (outlet valve), MV302 (Cl₂ dose).

Inputs (from MeasuredState):
  - LIT301 (T3 level, mm)        — outlet gating
  - AIT301 (T3 chlorine, mg/L)   — Cl₂ dose controller input

Setpoint:
  - SP_CL301 — passed via ``setpoint_Cl_mgL``. In the Docker integration
    layer this comes from HR210, written by the ENG HMI via Modbus FC06.

Outputs (ActuatorCmd, via PLCScanContext):
  - P301, MV301 — pair-locked outlet hysteresis (T3 high → both open;
                 T3 low → both close; otherwise hold).
  - MV302       — Cl₂ dose with deadband around the chlorine setpoint.

The reference simulator already had prior-state hysteresis on PLC3 —
this implementation preserves that and adds explicit consistency between
the two outlet actuators.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..config import DEADBANDS, SP_CL301, STAGE3_THRESHOLDS, Stage3Thresholds
from ..interfaces import PLCLayer
from ..schema import ActuatorCmd, MeasuredState
from ..state import PLCScanContext


@dataclass
class Stage3PLC(PLCLayer):
    """PLC3 control logic. Mirrors the original behaviour with explicit
    prior-state hysteresis everywhere."""

    thresholds: Stage3Thresholds = STAGE3_THRESHOLDS
    deadband_Cl_mgL: float = DEADBANDS.Cl_mgL
    plc_id: str = "plc3"

    def scan(
        self,
        scan_idx: int,
        sim_time_s: float,
        measured: MeasuredState,
        *,
        prior_cmd: ActuatorCmd | None = None,
        setpoint_Cl_mgL: float = SP_CL301.default,
    ) -> ActuatorCmd:
        ctx = PLCScanContext.begin(
            scan_idx=scan_idx,
            sim_time_s=sim_time_s,
            plc_id=self.plc_id,
            measured=measured,
        )

        t = self.thresholds
        lit301 = ctx.input_image.LIT301_meas
        ait301 = ctx.input_image.AIT301_meas

        # ----- Outlet pair: P301 + MV301 (paired hysteresis) -----
        prior_p301 = bool(getattr(prior_cmd, "P301")) if prior_cmd is not None else False
        prior_mv301 = bool(getattr(prior_cmd, "MV301")) if prior_cmd is not None else False
        p301_new, mv301_new = prior_p301, prior_mv301
        if lit301 <= t.low_mm:
            p301_new = False
            mv301_new = False
        elif lit301 >= t.high_mm:
            p301_new = True
            mv301_new = True
        # else: both retain prior values
        ctx.write("P301", p301_new)
        ctx.write("MV301", mv301_new)

        # ----- MV302 (Cl₂ dose) — deadband -----
        prior_mv302 = bool(getattr(prior_cmd, "MV302")) if prior_cmd is not None else False
        if ait301 < (setpoint_Cl_mgL - self.deadband_Cl_mgL):
            ctx.write("MV302", True)
        elif ait301 > (setpoint_Cl_mgL + self.deadband_Cl_mgL):
            ctx.write("MV302", False)
        else:
            ctx.write("MV302", prior_mv302)

        return ctx.commit(prior=prior_cmd)
