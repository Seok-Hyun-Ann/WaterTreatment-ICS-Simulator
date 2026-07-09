# Lightweight Docker / Modbus / Redis integration

**Module**: `integration/`

## Objective

Make the new sim core usable inside the existing reference stack at
`wt-nids-simulator/` so that PCAP datasets can be regenerated from the
upgraded physics without rewriting the network containers.

## Two integration options considered

| Option | What it touches | Effort | Verdict |
|---|---|---|---|
| **Lightweight (chosen)** | Replace only the legacy `physics` container with `physics_v2`; reuse legacy plc/hmi/attacker/capture/dashboard unchanged. | 1–2 days | implemented |
| Full reimplementation | New PLC containers using sim/plc, new dashboard, new Modbus server bindings. | ~1 week | future work |

The lightweight path regenerates the dataset *now* with the upgraded
physics + correct hysteresis, without inheriting any new bugs in the
network plumbing. The full path is a clean refactor that can be done
once the dataset is regenerated and validated.

## Architecture

```
┌────────────────────────────────────────────────────────────────┐
│  Legacy docker-compose stack (unchanged)                       │
│  ─────────────────────────────────────                         │
│   shared-state (Redis)                                         │
│   plc1, plc2, plc3                ┐                            │
│   hmi1, hmi2                      │  read sensor:plc{1..3},    │
│   attacker, capture, dashboard    │  write act:plc{1..3} via   │
│                                   │  Modbus FC03/05/06 — same  │
│                                   ┘  as before                 │
│                                                                │
│  Replaced by override file:                                    │
│   ┌────────────────────────────────────┐                       │
│   │  physics_v2 container              │                       │
│   │  ───────────────────────           │                       │
│   │  WTNIDSRuntime (core)              │                       │
│   │  LegacyRedisAdapter writes:        │                       │
│   │    sim:tick, sim:state             │                       │
│   │    sensor:plc{1..3}                │                       │
│   │    act:plc{1..3}                   │                       │
│   │    sp:plc{2,3}                     │                       │
│   │    sim:label, sim:attack_state     │                       │
│   └────────────────────────────────────┘                       │
└────────────────────────────────────────────────────────────────┘
```

## Components

```
integration/
├── __init__.py
├── redis_adapter.py            ← LegacyRedisAdapter
├── physics_v2/
│   ├── main.py                 ← container entrypoint
│   ├── Dockerfile
│   └── requirements.txt
└── docker-compose.v2.yml       ← override that swaps physics → physics_v2
```

## How to run

The legacy `wt-nids-simulator/` repository must be available locally
(default: alongside this repo). Set `LEGACY_DIR` if it lives elsewhere.

```bash
# Start the upgraded stack (run from the parent directory of both repos)
docker compose \
  -f power_upgrade/integration/docker-compose.v2.yml \
  -f wt-nids-simulator/docker-compose.yml \
  up --build
```

The legacy `physics` service is overridden by `physics_v2`. Everything
else is unchanged. PCAPs and CSVs land in `wt-nids-simulator/output/` as
before.

## What works

- Tick-by-tick mirroring of the StateBuffer to Redis.
- Setpoints (`sp:plc2`, `sp:plc3`) updated each tick from the runtime's
  current setpoint values.
- `mark_ready` / `start_simulation` barrier semantics matching legacy
  `sim_sync.SimSync`.
- Label generation: `publish_label` writes the `sim:label` hash that the
  legacy capture / dashboard tools already consume.

## What is intentionally not done

- The new core's *control logic* (sim/plc) is bypassed at the network
  layer — the legacy plc1/2/3 containers run their own control logic and
  read the hashes physics_v2 publishes. This means the **network-visible
  control behaviour stays exactly as before** and existing PCAP labels
  remain valid against this stack.
- HMI containers continue to poll Modbus from the legacy plc1/2/3
  containers; their behaviour is unchanged.
- Attacker container is unchanged — it speaks Modbus FC03/05/06 to the
  same Modbus servers as before.

## Tests

See `tests/test_redis_adapter.py`. Coverage includes:

- mark_ready / start_simulation set the right keys.
- publish() mirrors per-PLC sensor + actuator + setpoint hashes.
- publish_label() emits the `sim:label` hash with the right fields.

End-to-end Docker integration tests are out of scope here — they
require the legacy stack to be running. The adapter unit tests verify
the contract; the runtime tests verify the source data; together they
bound what can break in production.
