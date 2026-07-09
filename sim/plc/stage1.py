"""Stage 1 PLC — MV101 (inlet) and P101 (T1→T2 pump).

Inputs (from MeasuredState):
  - LIT101 (T1 level, mm) — primary
  - LIT201 (T2 level, mm) — peer-tank gating

Outputs (ActuatorCmd, via PLCScanContext):
  - MV101 — open when T1 below high, close when T1 above high.
  - P101  — symmetric hysteresis around `low_mm`. Forced off when T1 is at
            LL (safety) or T2 is full enough to refuse intake.

Unlike the reference simulator, the pump's previous commanded state is
preserved when neither low/high threshold is crossed. This eliminates the
"P101 = 1 by default" reset every scan that caused chatter at boundaries.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..config import STAGE1_THRESHOLDS, LevelThresholds
from ..interfaces import PLCLayer
from ..schema import ActuatorCmd, MeasuredState
from ..state import PLCScanContext


@dataclass
class Stage1PLC(PLCLayer):
    """PLC1 control logic with prior-state hysteresis."""

    thresholds: LevelThresholds = STAGE1_THRESHOLDS
    plc_id: str = "plc1"

    def scan(
        self,
        scan_idx: int,
        sim_time_s: float,
        measured: MeasuredState,
        *,
        prior_cmd: ActuatorCmd | None = None,
    ) -> ActuatorCmd:
        """Run one PLC scan.

        ``prior_cmd`` carries the actuator coil state from the previous scan;
        unwritten coils on this scan retain that value (input-image →
        program → output-image semantics, see PLCScanContext).
        """
        ctx = PLCScanContext.begin(
            scan_idx=scan_idx,
            sim_time_s=sim_time_s,
            plc_id=self.plc_id,
            measured=measured,
        )

        t = self.thresholds
        lit101 = ctx.input_image.LIT101_meas
        lit201 = ctx.input_image.LIT201_meas

        # ----- MV101 (inlet valve) -----
        # Open at low threshold; close at high threshold; otherwise hold.
        prior_mv101 = bool(getattr(prior_cmd, "MV101")) if prior_cmd is not None else True
        if lit101 >= t.high_mm:
            ctx.write("MV101", False)
        elif lit101 <= t.low_mm:
            ctx.write("MV101", True)
        else:
            ctx.write("MV101", prior_mv101)

        # ----- P101 (T1 → T2 pump) — hysteresis with prior memory -----
        # Stop conditions: T1 at LL (no source), T2 too full (peer block).
        # Resume conditions: T1 above (low + hysteresis) AND T2 below resume.
        prior_p101 = bool(getattr(prior_cmd, "P101")) if prior_cmd is not None else False
        p101_new = prior_p101
        if lit101 <= t.ll_mm or lit201 >= t.peer_high_mm:
            p101_new = False
        elif (lit101 > (t.low_mm + t.hysteresis_mm) and
              lit201 < t.peer_resume_mm):
            p101_new = True
        ctx.write("P101", p101_new)

        return ctx.commit(prior=prior_cmd)
