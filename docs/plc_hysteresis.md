# PLC hysteresis

**Modules**: `sim/plc/stage{1,2,3}.py`, `sim/config.py`

## Background

The reference PLC control logic was inconsistent:

- **PLC1 / PLC2** reset their pump command to `1` at the top of every
  scan, then conditionally set it to `0`. The hysteresis branch
  (`elif lit > low+hyst and peer < resume: p = 1`) was therefore **dead
  code** — the variable was already `1`. This means: if the level dropped
  into the dead zone (between LL and low+hyst), the pump stayed on
  forever, and a single dip below LL would force it off.

- **PLC3** correctly reads its previous coil values from Redis at the top
  of each scan and only flips them when the high/low thresholds are
  crossed. This is the correct pattern.

The asymmetry made PLC1 / PLC2 vulnerable to chatter at threshold and
inverted the safety semantics: `hysteresis_mm` and `peer_resume_mm` had
no observable effect.

## Goal

Apply PLC3's prior-memory pattern uniformly to all three PLCs. The
"hold prior" branch must produce the actually-prior-commanded value,
not a hardcoded reset.

## Design

Each PLC subclass takes ``prior_cmd: ActuatorCmd | None = None`` as a
keyword-only parameter on `scan()`. Inside the scan:

```python
prior_p101 = bool(prior_cmd.P101) if prior_cmd is not None else False
p101_new = prior_p101                              # default = hold
if low_safety_violated:
    p101_new = False
elif fully_clear_to_resume:
    p101_new = True
ctx.write("P101", p101_new)
```

The runner is responsible for threading the prior `ActuatorCmd` from one
scan to the next; the PLC layer itself is stateless.

The same pattern applies to:

| PLC | Coils with prior memory | Notes |
|---|---|---|
| Stage1 | MV101, P101 | MV101 also gets prior memory in the in-band region |
| Stage2 | P201, MV201 | MV201 deadband control with hold-on-deadband |
| Stage3 | P301 + MV301 (paired), MV302 | P301 and MV301 always move together |

## Threshold configuration

Centralised in `sim/config.py`:

| Stage | high_mm | low_mm | ll_mm | peer_high_mm | peer_resume_mm | hysteresis_mm |
|---|---:|---:|---:|---:|---:|---:|
| 1, 2 | 800 | 250 | 220 | 760 | 700 | 10 |
| 3 (no peer) | 750 | 260 | — | — | — | 10 |

Stage 3 is simpler because there is no downstream tank to gate on.

## API

```python
class Stage1PLC(PLCLayer):
    def scan(self, scan_idx, sim_time_s, measured, *,
             prior_cmd: ActuatorCmd | None = None) -> ActuatorCmd: ...

class Stage2PLC(PLCLayer):
    def scan(self, scan_idx, sim_time_s, measured, *,
             prior_cmd: ActuatorCmd | None = None,
             setpoint_pH: float = SP_PH201.default) -> ActuatorCmd: ...

class Stage3PLC(PLCLayer):
    def scan(self, scan_idx, sim_time_s, measured, *,
             prior_cmd: ActuatorCmd | None = None,
             setpoint_Cl_mgL: float = SP_CL301.default) -> ActuatorCmd: ...
```

The keyword-only `prior_cmd` and `setpoint_*` extend the abstract
:class:`PLCLayer.scan` signature without breaking it (defaults are
provided so a generic caller can omit them).

## Tests

See `tests/test_plc.py`. Coverage includes:

- Stage 1 MV101: opens at low, closes at high, holds in band.
- Stage 1 P101 hysteresis:
  - Off at LL.
  - Off when peer (T2) is full.
  - On when clear above low+hysteresis and peer below resume.
  - **`test_holds_in_dead_zone`**: in the reference simulator this would
    flip P101 to True. With the corrected logic, prior is preserved.
- Stage 1 chatter test: oscillating LIT101 around `low_mm` produces zero
  flips when prior is False (the dead zone holds correctly).
- Stage 2 P201: same dead-zone behaviour.
- Stage 2 MV201 deadband: opens below SP-db, closes above SP+db, holds
  inside deadband, supports custom setpoint.
- Stage 3 outlet pair: P301 and MV301 move together, hold in band.
- Stage 3 MV302 deadband: opens below SP_Cl-db, closes above SP_Cl+db.
- Cross-PLC integration: each PLC commits all 7 coils via
  `PLCScanContext`, with non-owned coils equalling their prior value.

## Out of scope

- **Real Modbus coil writes** to `set_actuator_cmd`. The runner already
  handles tick → layer dispatch.
- **Setpoint write from HMI**: handled in the Modbus integration layer.
  Until then, setpoints come from `sim/config.py` defaults.
- **Watchdog / scan-overrun handling**: not relevant to a single-process
  simulator.
