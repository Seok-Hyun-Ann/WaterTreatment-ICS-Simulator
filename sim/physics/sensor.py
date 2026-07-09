"""Sensor dynamics.

Three concerns are separated explicitly here, mirroring the engineering memo:

1. **1st-order sensor delay** (continuous, advances every physics tick)::

       z_{k+1} = z_k + (1 − exp(−dt/τ_s)) · (x_true − z_k)

   where ``x_true`` is the ground-truth physical value and ``z`` is the
   sensor's internal response. This captures finite electrode response
   time / sample line transport.

2. **Noise** (continuous):

   * additive Gaussian (std σ),
   * random-walk drift (drift_std), and
   * occasional spikes (Bernoulli(spike_prob) × ±spike_mag).

   All randomness comes from a single :class:`numpy.random.Generator`
   passed in at construction. **No module-level RNG** — determinism is
   enforced by injection.

3. **Sample-and-hold** (scan-aligned): every PLC scan tick the runner
   calls :meth:`SensorBank.sample` to snapshot the internal sensor states
   into a :class:`~sim.schema.MeasuredState`. Between scans the PLC sees
   the held value, exactly like a real Modbus input image.

Bias attacks (e.g., ``lit201_bias_high``) plug in by adding a per-sensor
offset to either the internal state (operator+PLC both fooled) or only the
sample (operator fooled, PLC sees real value). The choice is the
attacker's; this module exposes both seams via :meth:`set_bias`.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, Optional

import numpy as np

from ..interfaces import SensorLayer
from ..schema import MeasuredState, SensorInternalState, TrueState


def _finite(x: float) -> bool:
    try:
        return math.isfinite(float(x))
    except (TypeError, ValueError):
        return False


# ---------------------------------------------------------------------------
# Per-sensor parameter spec
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SensorSpec:
    """Time constant and noise parameters for one sensor.

    All units match the corresponding state field unit (mm for LIT, m³/h for
    FIT, pH for AIT201, mg/L for AIT301).
    """
    tau_s: float
    noise_std: float = 0.0
    drift_std: float = 0.0
    spike_prob: float = 0.0
    spike_mag: float = 0.0

    def __post_init__(self) -> None:
        if not _finite(self.tau_s) or self.tau_s <= 0:
            raise ValueError(f"tau_s must be > 0, got {self.tau_s!r}")
        for name in ("noise_std", "drift_std", "spike_prob", "spike_mag"):
            v = getattr(self, name)
            if not _finite(v) or v < 0:
                raise ValueError(f"{name} must be ≥ 0, got {v!r}")
        if self.spike_prob > 1.0:
            raise ValueError(f"spike_prob must be ≤ 1.0, got {self.spike_prob}")


# Default sensor specs (mirrors original simulator's SENSOR_NOISE_PROFILES
# but with explicit τ values from the engineering memo).
DEFAULT_SENSOR_SPECS: Dict[str, SensorSpec] = {
    # Levels — fast electrodes
    "LIT101": SensorSpec(tau_s=2.0,  noise_std=0.4,   drift_std=0.001),
    "LIT201": SensorSpec(tau_s=2.0,  noise_std=0.4,   drift_std=0.001),
    "LIT301": SensorSpec(tau_s=2.0,  noise_std=0.4,   drift_std=0.001),
    # Flow meters — fast magflow
    "FIT101": SensorSpec(tau_s=1.0,  noise_std=0.01,  drift_std=0.0002),
    "FIT201": SensorSpec(tau_s=1.0,  noise_std=0.01,  drift_std=0.0002),
    "FIT301": SensorSpec(tau_s=1.0,  noise_std=0.01,  drift_std=0.0002),
    # Analyser — slow (industrial pH electrode 95 % response ≈ 30 s)
    "AIT201": SensorSpec(tau_s=15.0, noise_std=0.02,  drift_std=0.0001,
                          spike_prob=0.001, spike_mag=0.15),
    # Free chlorine analyser — slow (t90 ≈ 30 s)
    "AIT301": SensorSpec(tau_s=15.0, noise_std=0.005, drift_std=0.0002,
                          spike_prob=0.001, spike_mag=0.05),
}


SENSOR_NAMES = ("LIT101", "FIT101", "LIT201", "AIT201", "FIT201",
                "LIT301", "AIT301", "FIT301")


# ---------------------------------------------------------------------------
# SensorBank
# ---------------------------------------------------------------------------

@dataclass
class SensorBank(SensorLayer):
    """Bank of 8 plant sensors with independent 1st-order + noise dynamics.

    Construction
    ------------
    rng:
        ``numpy.random.Generator`` providing all randomness (Gaussian noise,
        drift random walk, spike Bernoulli). Pass ``np.random.default_rng(seed)``
        for reproducible runs.
    specs:
        Per-sensor parameters. Defaults to ``DEFAULT_SENSOR_SPECS``.
    init_values:
        Optional initial sensor internal value per sensor name. Defaults to 0.0.
    """

    rng: np.random.Generator
    specs: Dict[str, SensorSpec] = field(default_factory=lambda: dict(DEFAULT_SENSOR_SPECS))
    init_values: Dict[str, float] = field(default_factory=dict)
    _z: Dict[str, float] = field(default_factory=dict)
    _drift: Dict[str, float] = field(default_factory=dict)
    _bias: Dict[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.rng, np.random.Generator):
            raise TypeError(
                f"rng must be numpy.random.Generator, got {type(self.rng).__name__}"
            )
        missing = [n for n in SENSOR_NAMES if n not in self.specs]
        if missing:
            raise ValueError(f"specs missing entries for sensors: {missing}")
        for name in SENSOR_NAMES:
            self._z.setdefault(name, self.init_values.get(name, 0.0))
            self._drift.setdefault(name, 0.0)
            self._bias.setdefault(name, 0.0)

    # ------------------------------------------------------------------
    # Bias control (used by attack scenarios)
    # ------------------------------------------------------------------

    def set_bias(self, name: str, bias: float) -> None:
        """Add an offset that applies at sample time.

        Bias is applied during :meth:`sample` only; it does not perturb the
        internal physics-tracking state. Use this for "operator-only"
        deception attacks (PLC still sees the true value).
        """
        if name not in self._bias:
            raise KeyError(f"unknown sensor {name!r}")
        if not _finite(bias):
            raise ValueError(f"bias must be finite, got {bias!r}")
        self._bias[name] = bias

    def clear_bias(self) -> None:
        for k in self._bias:
            self._bias[k] = 0.0

    def get_bias(self, name: str) -> float:
        if name not in self._bias:
            raise KeyError(f"unknown sensor {name!r}")
        return self._bias[name]

    # ------------------------------------------------------------------
    # Continuous-time advance (every physics tick)
    # ------------------------------------------------------------------

    def step(
        self,
        tick: int,
        dt_s: float,
        true_state: TrueState,
    ) -> SensorInternalState:
        """Advance every sensor's internal state by one physics tick.

        Reads the relevant fields off ``true_state`` and applies the
        1st-order delay + noise + drift + spike model.
        """
        if not isinstance(tick, int) or tick < 0:
            raise ValueError(f"tick must be a non-negative int, got {tick!r}")
        if not _finite(dt_s) or dt_s <= 0:
            raise ValueError(f"dt_s must be > 0, got {dt_s!r}")
        if not isinstance(true_state, TrueState):
            raise TypeError(
                f"true_state must be TrueState, got {type(true_state).__name__}"
            )

        # Map TrueState fields → sensor true values in display units.
        truths = self._extract_true_values(true_state)

        for name in SENSOR_NAMES:
            spec = self.specs[name]
            x_true = truths[name]
            # 1st-order tracking
            alpha = 1.0 - math.exp(-dt_s / spec.tau_s)
            z = self._z[name] + alpha * (x_true - self._z[name])
            # Drift random walk (per-step variance = drift_std² · dt)
            self._drift[name] += float(self.rng.normal(
                0.0, spec.drift_std * math.sqrt(dt_s)
            ))
            # Final continuous-time value (noise applied at sample time, not here)
            self._z[name] = z

        return SensorInternalState(
            tick=tick,
            LIT101_internal_mm=self._z["LIT101"],
            LIT201_internal_mm=self._z["LIT201"],
            LIT301_internal_mm=self._z["LIT301"],
            AIT201_internal_pH=self._z["AIT201"],
            AIT301_internal_mgL=self._z["AIT301"],
            FIT101_internal_m3h=self._z["FIT101"],
            FIT201_internal_m3h=self._z["FIT201"],
            FIT301_internal_m3h=self._z["FIT301"],
            bias=dict(self._bias),
        )

    # ------------------------------------------------------------------
    # Scan-aligned sample (PLC scan tick only)
    # ------------------------------------------------------------------

    def sample(
        self,
        tick: int,
        scan_idx: int,
        internal: SensorInternalState,
    ) -> MeasuredState:
        """Snapshot the internal state into a scan-aligned measurement.

        Adds Gaussian noise + drift + (rarely) a spike to each value.
        Bias offsets configured via :meth:`set_bias` are added here too.
        """
        if not isinstance(tick, int) or tick < 0:
            raise ValueError(f"tick must be a non-negative int, got {tick!r}")
        if not isinstance(scan_idx, int) or scan_idx < 0:
            raise ValueError(
                f"scan_idx must be a non-negative int, got {scan_idx!r}"
            )
        if not isinstance(internal, SensorInternalState):
            raise TypeError(
                f"internal must be SensorInternalState, got {type(internal).__name__}"
            )

        # Use the *internal* state from `internal` (not self._z) so callers
        # can audit the snapshot they passed in. The two are equal in normal
        # operation but the explicit arg is the contract.
        z_map = {
            "LIT101": internal.LIT101_internal_mm,
            "LIT201": internal.LIT201_internal_mm,
            "LIT301": internal.LIT301_internal_mm,
            "AIT201": internal.AIT201_internal_pH,
            "AIT301": internal.AIT301_internal_mgL,
            "FIT101": internal.FIT101_internal_m3h,
            "FIT201": internal.FIT201_internal_m3h,
            "FIT301": internal.FIT301_internal_m3h,
        }

        sampled: Dict[str, float] = {}
        for name in SENSOR_NAMES:
            spec = self.specs[name]
            v = z_map[name]
            v += self._drift[name]
            if spec.noise_std > 0:
                v += float(self.rng.normal(0.0, spec.noise_std))
            if spec.spike_prob > 0 and self.rng.random() < spec.spike_prob:
                sign = 1.0 if self.rng.random() > 0.5 else -1.0
                v += sign * spec.spike_mag
            v += self._bias[name]
            sampled[name] = v

        return MeasuredState(
            scan_idx=scan_idx,
            sim_time_s=tick * 0.05,  # caller is responsible for matching base_dt
            LIT101_meas=sampled["LIT101"],
            FIT101_meas=sampled["FIT101"],
            LIT201_meas=sampled["LIT201"],
            AIT201_meas=sampled["AIT201"],
            FIT201_meas=sampled["FIT201"],
            LIT301_meas=sampled["LIT301"],
            AIT301_meas=sampled["AIT301"],
            FIT301_meas=sampled["FIT301"],
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _extract_true_values(self, ts: TrueState) -> Dict[str, float]:
        """Project a TrueState into per-sensor true-value units.

        Levels: m → mm.  Flows: m³/s → m³/h.  AIT201 → pH.  AIT301 → mg/L.
        """
        return {
            "LIT101": ts.h1_m * 1000.0,
            "LIT201": ts.h2_m * 1000.0,
            "LIT301": ts.h3_m * 1000.0,
            "FIT101": ts.q_in_m3s * 3600.0,
            "FIT201": ts.q12_m3s * 3600.0,
            "FIT301": ts.qout_m3s * 3600.0,
            "AIT201": ts.pH_T2,
            "AIT301": ts.Cf_T3_mgL,
        }

    def __repr__(self) -> str:
        line = ", ".join(f"{n}={self._z[n]:.3f}" for n in SENSOR_NAMES)
        return f"SensorBank({line})"
