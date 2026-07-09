"""CSV writer for runtime traces.

Writes a flat wide-form CSV using the column ordering from
:mod:`sim.schema` (time keys → true state → measured → cmd/actual → label).
Each row is one snapshot taken at a chosen tick interval.

Design rules:
  * **No external dependencies** beyond stdlib `csv`. Pandas is fine for
    consumers but should not be required to *write* the trace.
  * **Append-only**: the writer opens once with mode="w", writes a header,
    and then appends rows. No random access.
  * **Defensive flush**: every N rows the file is flushed so long runs
    don't lose data on a crash.
  * **Schema-driven**: column names come from ``schema.CSV_COLUMNS_*``;
    adding a new sensor in schema.py is enough to extend the trace.
"""
from __future__ import annotations

import csv
from pathlib import Path
from typing import IO, Iterable, Optional

from ..schema import (
    CSV_COLUMNS_ACTUATOR,
    CSV_COLUMNS_LABEL,
    CSV_COLUMNS_MEASURED,
    CSV_COLUMNS_TIME_KEYS,
    CSV_COLUMNS_TRUE_STATE,
)
from ..state import StateBuffer


CSV_FULL_HEADER = (
    CSV_COLUMNS_TIME_KEYS
    + CSV_COLUMNS_TRUE_STATE
    + CSV_COLUMNS_MEASURED
    + CSV_COLUMNS_ACTUATOR
    + CSV_COLUMNS_LABEL
)


class CSVWriter:
    """Append rows to a CSV file in the standard column order.

    Construct with a path; rows are flushed every ``flush_every`` writes.
    Call :meth:`close` (or use as a context manager) to ensure the
    underlying file is finalised.
    """

    def __init__(
        self,
        path: str | Path,
        *,
        flush_every: int = 100,
        columns: Optional[Iterable[str]] = None,
    ):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._columns = list(columns) if columns is not None else list(CSV_FULL_HEADER)
        self._fh: IO[str] = self.path.open("w", newline="", encoding="utf-8")
        self._writer = csv.DictWriter(self._fh, fieldnames=self._columns, extrasaction="ignore")
        self._writer.writeheader()
        self._row_count = 0
        self._flush_every = max(1, int(flush_every))

    # ------------------------------------------------------------------
    # Context manager
    # ------------------------------------------------------------------

    def __enter__(self) -> "CSVWriter":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        if not self._fh.closed:
            self._fh.flush()
            self._fh.close()

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------

    def write_snapshot(
        self,
        *,
        tick: int,
        sim_time_s: float,
        buffer: StateBuffer,
        scan_idx: Optional[int] = None,
        hmi_poll_idx: Optional[int] = None,
        label: Optional[dict] = None,
    ) -> None:
        """Append one row built from ``buffer``'s current contents.

        Slots that have never been set are left blank in the CSV (rather
        than ``None``) so downstream tools see an empty cell, not an
        error string.
        """
        if self._fh.closed:
            raise RuntimeError("CSVWriter is closed; cannot write")

        row: dict = {
            "t_sim_s": f"{sim_time_s:.6f}",
            "tick": tick,
            "scan_idx": "" if scan_idx is None else scan_idx,
            "hmi_poll_idx": "" if hmi_poll_idx is None else hmi_poll_idx,
        }

        ts = buffer.true_state_or_none()
        if ts is not None:
            row.update({
                "V1_m3": f"{ts.V1_m3:.6f}",
                "V2_m3": f"{ts.V2_m3:.6f}",
                "V3_m3": f"{ts.V3_m3:.6f}",
                "h1_m":  f"{ts.h1_m:.6f}",
                "h2_m":  f"{ts.h2_m:.6f}",
                "h3_m":  f"{ts.h3_m:.6f}",
                "q_in_m3s":  f"{ts.q_in_m3s:.6e}",
                "q12_m3s":   f"{ts.q12_m3s:.6e}",
                "q23_m3s":   f"{ts.q23_m3s:.6e}",
                "qout_m3s":  f"{ts.qout_m3s:.6e}",
                "H_T2_molL": f"{ts.H_T2_molL:.6e}",
                "pH_T2":     f"{ts.pH_T2:.4f}",
                "Cf_T3_mgL": f"{ts.Cf_T3_mgL:.6f}",
                "HOCl_T3_mgL": f"{ts.HOCl_T3_mgL:.6f}",
                "OCl_T3_mgL":  f"{ts.OCl_T3_mgL:.6f}",
            })

        # Use plc1's MeasuredState as the canonical sensor snapshot — all
        # three PLCs receive the same MeasuredState in the runtime.
        try:
            m = buffer.get_measured("plc1")
            row.update({
                "LIT101_meas": f"{m.LIT101_meas:.4f}",
                "FIT101_meas": f"{m.FIT101_meas:.4f}",
                "LIT201_meas": f"{m.LIT201_meas:.4f}",
                "AIT201_meas": f"{m.AIT201_meas:.4f}",
                "FIT201_meas": f"{m.FIT201_meas:.4f}",
                "LIT301_meas": f"{m.LIT301_meas:.4f}",
                "AIT301_meas": f"{m.AIT301_meas:.4f}",
                "FIT301_meas": f"{m.FIT301_meas:.4f}",
            })
        except RuntimeError:
            pass  # measured slot not yet populated

        cmd = buffer.actuator_cmd_or_none()
        actual = buffer.actuator_actual_or_none()
        if cmd is not None and actual is not None:
            row.update({
                "MV101_cmd": int(cmd.MV101), "MV101_act": f"{actual.MV101:.4f}",
                "P101_cmd":  int(cmd.P101),  "P101_act":  f"{actual.P101:.4f}",
                "P201_cmd":  int(cmd.P201),  "P201_act":  f"{actual.P201:.4f}",
                "MV201_cmd": int(cmd.MV201), "MV201_act": f"{actual.MV201:.4f}",
                "P301_cmd":  int(cmd.P301),  "P301_act":  f"{actual.P301:.4f}",
                "MV301_cmd": int(cmd.MV301), "MV301_act": f"{actual.MV301:.4f}",
                "MV302_cmd": int(cmd.MV302), "MV302_act": f"{actual.MV302:.4f}",
            })

        if label is not None:
            for k in CSV_COLUMNS_LABEL:
                if k in label:
                    row[k] = label[k]

        self._writer.writerow(row)
        self._row_count += 1
        if self._row_count % self._flush_every == 0:
            self._fh.flush()
