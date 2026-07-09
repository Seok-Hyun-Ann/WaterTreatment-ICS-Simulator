"""PLC control logic package.

Three subclasses of :class:`~sim.interfaces.PLCLayer`, one per plant stage:

  * :class:`Stage1PLC` — controls MV101 (inlet) and P101 (T1→T2 pump)
  * :class:`Stage2PLC` — controls P201 (T2→T3 pump) and MV201 (pH dose)
  * :class:`Stage3PLC` — controls P301, MV301 (outlet), MV302 (Cl dose)

All three use **prior-state hysteresis** — i.e., pump on/off transitions
require crossing distinct upper/lower thresholds, and unwritten coils
retain their previous state. This corrects an asymmetry in the reference
simulator where PLC1 / PLC2 lacked hysteresis memory while PLC3 had it.
"""
from .stage1 import Stage1PLC
from .stage2 import Stage2PLC
from .stage3 import Stage3PLC

__all__ = ["Stage1PLC", "Stage2PLC", "Stage3PLC"]
