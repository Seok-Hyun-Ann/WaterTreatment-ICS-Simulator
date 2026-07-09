import math
import random


class Tank:
    def __init__(self, area_m2: float, height_max_m: float, height_init_m: float):
        self.area_m2 = area_m2
        self.height_max_m = height_max_m
        self.height_m = height_init_m

    def step(self, q_in_m3s: float, q_out_m3s: float, dt_sec: float) -> float:
        dh = (q_in_m3s - q_out_m3s) / self.area_m2 * dt_sec
        self.height_m = min(max(self.height_m + dh, 0.0), self.height_max_m)
        return self.height_m


class PHModel:
    def __init__(
        self,
        ph_init: float = 6.8,
        tau_sec: float = 12.0,
        dose_target: float = 8.2,
        ph_min: float = 0.0,
        ph_max: float = 14.0,
    ):
        self.ph = ph_init
        self.tau_sec = tau_sec
        self.dose_target = dose_target
        self.ph_min = ph_min
        self.ph_max = ph_max

    def step(self, base_dose_on: bool, inflow_ph: float, dt_sec: float) -> float:
        # 1차 응답 모델: pH → dose_target with time constant tau_sec
        # Note: This is a simplified approximation. pH is logarithmic scale,
        # so linear interpolation is not chemically accurate for large deviations.
        dose_target = self.dose_target if base_dose_on else inflow_ph
        target = dose_target
        alpha = min(max(dt_sec / self.tau_sec, 0.0), 1.0)
        self.ph += (target - self.ph) * alpha
        self.ph = min(max(self.ph, self.ph_min), self.ph_max)
        return self.ph


class ChlorineModel:
    def __init__(
        self,
        cl_init_mg_l: float = 0.4,
        decay_per_sec: float = 9.0e-4,
        dose_rate_on: float = 0.003,
        cl_min: float = 0.0,
        cl_max: float = 5.0,
    ):
        self.cl = cl_init_mg_l
        self.decay_per_sec = decay_per_sec
        self.dose_rate_on = dose_rate_on
        self.cl_min = cl_min
        self.cl_max = cl_max

    def step(self, dosing_on: bool, dt_sec: float) -> float:
        dose_rate = self.dose_rate_on if dosing_on else 0.0
        self.cl += (dose_rate - self.decay_per_sec * self.cl) * dt_sec
        self.cl = min(max(self.cl, self.cl_min), self.cl_max)
        return self.cl


class SensorNoise:
    def __init__(self, std: float, drift_std: float, spike_prob: float = 0.0, spike_mag: float = 0.0, seed: int = 42):
        self.std = std
        self.drift_std = drift_std
        self.spike_prob = spike_prob
        self.spike_mag = spike_mag
        self.rng = random.Random(seed)
        self.drift = 0.0

    def apply(self, value: float, dt_sec: float = 1.0) -> float:
        self.drift += self.rng.gauss(0.0, self.drift_std * math.sqrt(max(dt_sec, 1.0e-9)))
        noisy = value + self.rng.gauss(0.0, self.std) + self.drift
        if self.spike_prob > 0 and self.rng.random() < self.spike_prob:
            noisy += self.spike_mag if self.rng.random() > 0.5 else -self.spike_mag
        return noisy


class FirstOrderSensor:
    def __init__(self, tau_sec: float, init_value: float):
        self.tau_sec = tau_sec
        self.value = init_value

    def step(self, true_value: float, dt_sec: float) -> float:
        alpha = min(max(dt_sec / self.tau_sec, 0.0), 1.0)
        self.value += (true_value - self.value) * alpha
        if math.isnan(self.value) or math.isinf(self.value):
            self.value = true_value
        return self.value
