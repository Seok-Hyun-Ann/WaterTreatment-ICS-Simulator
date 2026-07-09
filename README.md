# Water-Treatment OT/ICS Intrusion-Detection Dataset Simulator

A single-process, deterministic Python simulator of a three-stage
water-treatment plant's physics and control, built to generate labelled
intrusion-detection datasets (network PCAP + process traces + attack labels)
for industrial control system (ICS) security research.

This is the reference implementation for the paper:

> 안석현, 조성제. **"수처리 플랜트 OT/ICS에서 침입탐지 데이터셋 생성을 위한
> 시뮬레이터 설계 및 구현"** (Design and Implementation of a Simulator for
> Intrusion Detection Dataset Generation in Water Treatment OT/ICS).
> *사이버안보 (Cyber Security)*, Vol. 3, No. 1 (2026), pp. 221–260.
> Korean Cybersecurity Research Society.

The core runs standalone as a pure Python process for fast, reproducible
research iteration, and can optionally be plugged into a companion Docker /
Modbus / Redis stack as a drop-in `physics` container so that PLC, HMI and
attacker containers regenerate PCAP datasets against the upgraded physics.
Attack scenarios follow **MITRE ATT&CK for ICS** techniques.

## Features

- Tick-based deterministic time: every run with the same seed produces
  byte-identical output.
- Clean state lifecycle: separated `TrueState`, `MeasuredState`,
  `ActuatorCmd`, `ActuatorActual`, `HMIVisible`.
- Volume-state tank mass balance with explicit overflow / underflow flags.
- Inter-stage pipe transport with either pure delay or N-segment CSTR models.
- Chemistry: [H⁺] state, free chlorine mass balance, HOCl/OCl⁻ partition.
  Optional buffered tier with alkalinity and chlorine demand state.
- Sensor dynamics: 1st-order delay, drift, Gaussian noise, spike events,
  scan-aligned sample-and-hold.
- Per-actuator open/close ramp time constants.
- Three-stage PLC control with prior-state hysteresis.
- Wide-form CSV trace output (52 columns).
- Declarative attack scenario timeline (`sim/attacks.py`).
- Drop-in container (`integration/physics_v2/`) that mirrors state to the
  companion Redis schema for PCAP regeneration with the PLC/HMI/attacker
  containers.

## Requirements

The simulator core is pure Python and depends only on **NumPy**. Everything
else is needed only for the tests or the optional Docker integration layer.

| Component | Environment |
|---|---|
| Simulator core (`sim/`) | Python ≥ 3.11, `numpy` ≥ 1.26 |
| Test suite (`tests/`) | the above + `pytest` ≥ 7.0 |
| Docker integration (`integration/`) | Docker Engine ≥ 24 with Compose v2, a Redis instance and the companion `wt-nids-simulator` stack (PLC / HMI / attacker / capture containers); the `physics_v2` container image bundles `numpy` + `redis==5.2.1` on a `python:3.11-slim` base |

- **OS**: cross-platform. Developed and tested on Windows 11; Linux and macOS
  behave identically — the core uses no OS-specific APIs and no wall-clock time.
- **Reference environment**: Python 3.11.9 with NumPy 2.4.6. The full suite of
  384 tests passes and takes roughly 2–3 minutes.
- No compiler, GPU, database or network access is required to run the core or
  the tests.

## Installation

```bash
git clone <repo-url>
cd <repo>
python -m pip install -r requirements.txt
```

Using an isolated virtual environment is recommended:

```bash
python -m venv .venv
# Windows (PowerShell):
.venv\Scripts\Activate.ps1
# Linux / macOS:
source .venv/bin/activate

python -m pip install -r requirements.txt
```

## Running the tests

```bash
python -m pytest tests/ -v
```

The full suite covers unit tests for each module plus end-to-end integration
tests.

## Running the simulator (single-process)

```python
from sim import WTNIDSRuntime, CSVWriter

rt = WTNIDSRuntime(seed=42)
with CSVWriter("output/run.csv") as w:
    for k in range(72000):              # 1 hour at 50 ms ticks
        rt.step(k)
        if k % 20 == 0:                 # snapshot every 1 s
            w.write_snapshot(
                tick=k,
                sim_time_s=k * 0.05,
                buffer=rt.buffer,
                scan_idx=k // 20,
            )
```

A 1-hour simulation completes in roughly 2 seconds on a single core.

To use the buffered chemistry tier (alkalinity + Cl demand state):

```python
rt = WTNIDSRuntime(seed=42, chemistry_tier="buffered")
```

## Scripting an attack scenario

```python
from sim.attacks import AttackTimeline

timeline = AttackTimeline.from_json("scenarios/lit301_bias.json")
for k in range(72000):
    timeline.apply(rt, tick=k)
    rt.step(k)
```

See `sim/attacks.py` for the JSON schema.

## Docker / Modbus / Redis integration (optional)

The `integration/` directory ships a drop-in `physics_v2` container that
mirrors the new core's `StateBuffer` to the legacy Redis schema. It plugs
into the existing `wt-nids-simulator` Docker stack (PLC / HMI / attacker /
capture containers stay unchanged), enabling PCAP dataset regeneration with
the upgraded physics.

### Requirements for the Docker workflow

- The legacy `wt-nids-simulator` repository must be available locally.
- Docker Desktop running.
- Set the `LEGACY_DIR` environment variable to point at that repo:

  ```bash
  export LEGACY_DIR=/path/to/wt-nids-simulator
  ```

  If unset, the scripts default to `../wt-nids-simulator` (a sibling
  directory of this repo).

### Build and run

```bash
# Build the v2 physics image
docker build -f integration/physics_v2/Dockerfile \
             -t power-upgrade-physics-v2:latest .

# Bring up the merged stack
docker compose \
  -f integration/docker-compose.v2.yml \
  -f "$LEGACY_DIR/docker-compose.yml" \
  up --build
```

### Capture scripts

| Script | Purpose |
|---|---|
| `integration/run_short_v2.sh` | 60 s normal + 60 s attack PCAP, quick verification |
| `integration/run_all_attacks_v2.sh` | Full 18-scenario attack campaign |
| `integration/run_attacks_v2_mini.sh` | Shortened attack campaign |
| `integration/run_normal_baseline_v2_12h.sh` | 12-hour normal baseline |

All scripts honour `LEGACY_DIR`. PCAPs and CSV traces land in
`$LEGACY_DIR/output/` as before.

## Project layout

```
power_upgrade/
├── README.md
├── requirements.txt
├── sim/                          ← Simulator core (single-process Python)
│   ├── clock.py                  ← central tick scheduler
│   ├── schema.py                 ← state dataclasses + CSV column lists
│   ├── interfaces.py             ← layer ABCs
│   ├── state.py                  ← StateBuffer + PLCScanContext
│   ├── units.py                  ← SI standardization + IO conversion
│   ├── config.py                 ← plant constants (thresholds, setpoints)
│   ├── actuator.py               ← per-actuator open/close ramp
│   ├── attacks.py                ← attack timeline driver
│   ├── runner.py                 ← tick → layer dispatcher
│   ├── runtime.py                ← end-to-end orchestrator
│   ├── physics/
│   │   ├── tank.py               ← volume-state CSTR
│   │   ├── pipe.py               ← inter-stage transport
│   │   ├── chemistry.py          ← pH + chlorine models
│   │   └── sensor.py             ← sensor dynamics + sample-and-hold
│   ├── plc/
│   │   ├── stage1.py             ← inlet / Stage 1 control
│   │   ├── stage2.py             ← pH / Stage 2 control
│   │   └── stage3.py             ← Cl / Stage 3 control
│   └── logging/
│       └── csv_writer.py         ← wide-form CSV trace
├── tests/                        ← unit + integration tests
├── integration/                  ← optional Docker / Modbus / Redis layer
│   ├── redis_adapter.py
│   ├── physics_v2/               ← drop-in container
│   ├── docker-compose.v2.yml
│   └── run_*.sh
└── docs/                         ← per-module design memos
```

## Documentation

The `docs/` directory contains per-module design memos covering the
motivation, the equations, and the design choices for each component:

- `time_layers.md`, `state_lifecycle.md`, `units.md`
- `tank_cstr.md`, `pipe_delay.md`, `chemistry.md`
- `actuator_ramp.md`, `sensor_dynamics.md`, `plc_hysteresis.md`
- `numerical_guards.md`, `runtime_integration.md`,
  `chemistry_attacks.md`
- `legacy_integration.md`, `docker_e2e.md`,
  `dataset_v2.md`, `validation_slice.md`

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for the engineering conventions
(tick-based time, SI units, determinism, schema-driven state).

## Citation

If you use this simulator or datasets generated with it, please cite:

> 안석현, 조성제. "수처리 플랜트 OT/ICS에서 침입탐지 데이터셋 생성을 위한
> 시뮬레이터 설계 및 구현." 사이버안보, Vol. 3, No. 1 (2026), pp. 221–260.

English:

> Ann Seok Hyun and Cho Sung-je. "Design and Implementation of a Simulator for
> Intrusion Detection Dataset Generation in Water Treatment OT/ICS."
> *Cyber Security*, Vol. 3, No. 1 (2026), pp. 221–260. Korean Cybersecurity
> Research Society.

BibTeX:

```bibtex
@article{ann2026wtotics,
  title   = {Design and Implementation of a Simulator for Intrusion Detection
             Dataset Generation in Water Treatment OT/ICS},
  author  = {Ann, Seok Hyun and Cho, Sung-je},
  journal = {Cyber Security},
  volume  = {3},
  number  = {1},
  pages   = {221--260},
  year    = {2026},
  publisher = {Korean Cybersecurity Research Society},
}
```

## License

Released under the MIT License. See [LICENSE](LICENSE).

Copyright (c) 2026 Ann Seok Hyun (안석현).
