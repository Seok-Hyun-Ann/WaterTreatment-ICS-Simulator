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

The repository contains the full dataset-generation pipeline:

1. **Simulator core** (`sim/`) — a pure-Python, deterministic model of the
   plant physics and control that runs standalone for fast research iteration.
2. **Container stack** (`wt-nids-simulator/`) — a Docker Compose network of
   Redis, physics, three Modbus-TCP PLCs, two HMIs, a live dashboard and an
   attacker node on an isolated OT network, which produces real Modbus/TCP
   traffic and captures it as PCAP.
3. **Physics upgrade** (`integration/`) — a drop-in `physics_v2` container that
   swaps the stack's built-in physics for the high-fidelity core above.
4. **Dataset converter** (`tools/`) — turns captured PCAP into labelled
   intrusion-detection samples.

Attack scenarios follow **MITRE ATT&CK for ICS** techniques.

## Architecture — how the pieces fit together

The repository holds **two simulators at different layers**, plus an adapter
that links them and a converter that consumes their output:

```mermaid
flowchart TD
    SIM["<b>sim/</b> — physics engine<br/>pure Python · NumPy only · no network<br/>deterministic · 384 tests"]
    ADAPT["<b>integration/physics_v2</b><br/>adapter: runs sim/ in place of<br/>the stack's baseline physics"]

    subgraph STACK["wt-nids-simulator/ — Docker container stack"]
        direction LR
        PHY["physics<br/>(baseline or v2)"]
        RED[("Redis<br/>shared state")]
        PLC["plc1 / plc2 / plc3<br/>Modbus TCP :502"]
        HMI["hmi1 / hmi2<br/>Modbus clients"]
        ATK["attacker<br/>MITRE ATT&CK for ICS"]
        PHY --> RED --> PLC
        PLC <--> HMI
        ATK -->|injects attacks| PLC
    end

    PCAP["*.pcap<br/>tcpdump on the OT-network bridge"]
    CONV["<b>tools/pcap_to_dataset.py</b>"]
    DS["labelled intrusion-detection<br/>dataset (JSON)"]

    SIM -. "optional upgrade" .-> ADAPT
    ADAPT -.-> PHY
    PLC --> PCAP
    HMI --> PCAP
    PCAP --> CONV --> DS

    classDef engine fill:#e3f2fd,stroke:#1565c0,color:#0d47a1;
    classDef out fill:#fff3e0,stroke:#ef6c00,color:#e65100;
    class SIM,ADAPT engine;
    class PCAP,CONV,DS out;
```

**Why are there two physics implementations?**

- `wt-nids-simulator/src/physics/` is the **baseline** physics **built into the
  container stack**. It exists so the stack is self-contained: `docker compose
  up` in `wt-nids-simulator/` produces network traffic and PCAP with no
  dependency on anything else in the repo.
- `sim/` is a **standalone, high-fidelity physics engine** (the "물리 모델
  고도화" of the paper). It is pure Python (NumPy only), deterministic, and
  covered by 384 tests. It has **no networking** — it computes the plant state
  and writes CSV traces, and is meant for fast research iteration and for
  validating the physics in isolation.
- `integration/physics_v2/` is the **adapter** that lets `sim/` stand in for the
  stack's baseline physics: it runs `sim/` and mirrors every tick into the same
  Redis schema the PLC/HMI containers read, so you get the **network traffic and
  PCAP of the stack** driven by the **upgraded physics of `sim/`**.

In short: `wt-nids-simulator/` answers *"what does the network traffic look
like?"*, `sim/` answers *"what does the plant physically do?"*, and
`integration/` is what you use when you want both at once.

### Which do I run?

| Goal | Use |
|---|---|
| Study / extend the physics, run tests, generate CSV process traces | `sim/` (pure Python) |
| Generate the network / Modbus / PCAP dataset (baseline physics) | `wt-nids-simulator/` (Docker) |
| Generate the PCAP dataset with the upgraded physics | `wt-nids-simulator/` + `integration/` override |
| Turn captured PCAP into a labelled IDS dataset | `tools/pcap_to_dataset.py` |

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
| Container stack (`wt-nids-simulator/`) | Docker Engine ≥ 24 with Compose v2; all service images build from `python:3.11-slim`. Runs on Linux / WSL2 (the PCAP capture uses host-network `tcpdump`) |
| Physics upgrade (`integration/`) | the above; the `physics_v2` image bundles `numpy` + `redis==5.2.1` |
| Dataset converter (`tools/`) | Python ≥ 3.11 + `scapy` ≥ 2.5 (`pip install -r tools/requirements.txt`) |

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

## Generating a network dataset (Docker)

The `wt-nids-simulator/` stack produces the actual Modbus/TCP traffic and
PCAP captures. It runs on **Linux or WSL2** (the capture path uses host-network
`tcpdump`) with Docker Engine ≥ 24 and Compose v2.

### Baseline stack (built-in physics)

```bash
cd wt-nids-simulator
docker compose up --build          # redis, physics, plc1/2/3, hmi1/2, dashboard
```

Open the live dashboard at <http://localhost:8080>. Enable the attacker node
with the `attack` profile:

```bash
docker compose --profile attack up --build
```

### End-to-end attack campaign + PCAP

```bash
cd wt-nids-simulator
bash run_all_attacks.sh            # runs each scenario, captures per-attack PCAP
```

PCAPs land in `wt-nids-simulator/output/pcap_by_attack/`.

### PCAP → labelled dataset

```bash
pip install -r tools/requirements.txt
python tools/pcap_to_dataset.py    # reads the PCAPs, writes output/wt_nids_test.json
```

Input/output paths default to the in-repo locations and can be overridden with
the `WT_PCAP_DIR` / `WT_OUTPUT_DIR` environment variables.

## High-fidelity physics upgrade (optional)

The `integration/` directory ships a drop-in `physics_v2` container that swaps
the stack's built-in physics for the high-fidelity core in `sim/`, mirroring
its `StateBuffer` to the Redis schema the PLC/HMI containers expect. Every
other service is reused unchanged.

```bash
# Build the v2 physics image from the repository root
docker build -f integration/physics_v2/Dockerfile \
             -t power-upgrade-physics-v2:latest .

# Layer the override on the base stack
docker compose \
  -f wt-nids-simulator/docker-compose.yml \
  -f integration/docker-compose.v2.yml \
  up --build
```

Helper scripts wrap this workflow (they default to the in-repo stack and honour
`LEGACY_DIR` if you keep the stack elsewhere):

| Script | Purpose |
|---|---|
| `integration/run_short_v2.sh` | 60 s normal + 60 s attack PCAP, quick verification |
| `integration/run_all_attacks_v2.sh` | Full attack campaign |
| `integration/run_attacks_v2_mini.sh` | Shortened attack campaign |
| `integration/run_normal_baseline_v2_12h.sh` | 12-hour normal baseline |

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
├── wt-nids-simulator/            ← Docker container stack (network + PCAP)
│   ├── docker-compose.yml        ← redis, physics, plc1/2/3, hmi1/2, dashboard, attacker
│   ├── containers/               ← per-service Dockerfiles
│   ├── src/                      ← physics / plc / hmi / attacker / dashboard
│   ├── schedules/                ← attack campaign schedule
│   └── run_all_attacks.sh        ← PCAP capture driver (tcpdump on OT bridge)
├── integration/                  ← optional physics_v2 upgrade for the stack
│   ├── redis_adapter.py
│   ├── physics_v2/               ← drop-in container
│   ├── docker-compose.v2.yml
│   └── run_*.sh
├── tools/                        ← PCAP → labelled dataset converter
│   ├── pcap_to_dataset.py
│   └── labels.py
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

If you use this simulator or datasets produced with it, please cite:

> 안석현, 조성제. "수처리 플랜트 OT/ICS에서 침입탐지 데이터셋 생성을 위한
> 시뮬레이터 설계 및 구현." 사이버안보, Vol. 3, No. 1 (2026), pp. 221–260.

English:

> Ann Seok Hyun and Cho Sung-je. "Design and Implementation of a Simulator for
> Intrusion Detection Dataset Generation in Water Treatment OT/ICS."
> *Cyber Security*, Vol. 3, No. 1 (2026), pp. 221–260. Korean Cybersecurity
> Research Society.

## License

Released under the MIT License. See [LICENSE](LICENSE).

Copyright (c) 2026 Ann Seok Hyun (안석현).
