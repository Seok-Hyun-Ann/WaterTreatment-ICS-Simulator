# WT NIDS Simulator (Phase 1-5)

This repository starts Phase 1 and 2 of the simulator plan for WSL + Docker Desktop.

Implemented now:
- Phase 1: core architecture and synchronization
  - Redis shared state (`shared-state`)
  - ready barrier (`sim:ready`) and simulation state (`sim:state`)
  - logical tick (`sim:tick`) managed by physics clock master
- Phase 2: physical process and I/O model
  - 3-stage process (neutralization/chlorination/storage)
  - tank level dynamics, simplified pH/chlorine models
  - sensor noise + response lag
  - sensor/actuator exchange via Redis hashes
- Phase 3: Modbus TCP PLC/HMI communication
  - PLCs expose Modbus TCP servers on port 502
  - HMI-OPS polls every 1s (HR + Coils), HMI-ENG polls every 2s (HR)
  - HMI-ENG sends low-frequency setpoint writes to HR10 on PLC-2/3
- Phase 4: PCAP capture (HMI<->PLC vantage)
  - per-HMI capture services using tcpdump
  - output files: `output/pcap/hmi1_plc.pcap`, `output/pcap/hmi2_plc.pcap`
- Phase 5: attack scenarios and labels
  - attack plan via env vars (`ATTACK_*`)
  - label timeline output (`output/labels_timeline.csv`)
  - runtime label mirror in Redis (`sim:label`)

Attack scenarios implemented:
- `mv201_stuck_on`
- `mv302_stuck_on`
- `p201_stuck_off`
- `mv101_stuck_off`
- `p301_stuck_off`
- `lit201_bias_high`
- `ait301_bias_low`
- `fit201_bias_low`
- `lit301_bias_high`

Runtime trigger without restart:

```bash
docker compose exec -T shared-state redis-cli HSET attack:control \
  cmd_id "cmd-001" action trigger scenario mv201_stuck_on start_tick now duration_ticks 1200
```

Stop active attack:

```bash
docker compose exec -T shared-state redis-cli HSET attack:control \
  cmd_id "cmd-002" action stop
```

Runtime status:

```bash
docker compose exec -T shared-state redis-cli HGETALL sim:attack_state
docker compose exec -T shared-state redis-cli HGETALL sim:label
```

## WSL execution

Run from WSL terminal in this project folder.

```bash
docker compose up --build
```

Stop:

```bash
docker compose down
```

Output:
- `output/process_data.csv`
- `output/labels_timeline.csv`
- `output/pcap/hmi1_plc.pcap`
- `output/pcap/hmi2_plc.pcap`

## Redis key layout

- `sim:ready` (set): ready services
- `sim:state` (string): `running`
- `sim:tick` (string int): logical simulation tick
- `sensor:plc1|plc2|plc3` (hash): sensor values
- `act:plc1|plc2|plc3` (hash): actuator states
- `heartbeat` (hash): service liveness

## Service summary

- `physics`: clock master + physical models
- `plc1/plc2/plc3`: control logic writing actuator commands
- `hmi1/hmi2`: read-only polling snapshots
- `dashboard`: live web UI on port 8080 (see below)

## Live dashboard (browser UI)

A Flask + SVG dashboard runs as a sidecar service that reads runtime state from
Redis and pushes it to the browser via Server-Sent Events. It shows the **network
topology** (left) and the **3-stage P&ID** (right) side-by-side, with live tank
levels, pump/valve states, label timeline, and an attack control panel.

### Run

The `dashboard` service is started by default with `docker compose up`:

```bash
docker compose up --build
```

Then open the URL from the **Windows host browser**:

```
http://localhost:8080
```

WSL2 forwards `localhost:8080` to the dashboard container automatically; no
additional configuration is needed.

### Features

- Top bar: simulation tick, state, current label, active scenario
- Left panel — Network topology
  - PLCs (172.20.0.10–30), HMIs (.100/.101), Attacker (.200), Redis, physics
  - Animated Modbus packets along HMI ↔ PLC paths
  - PCAP capture vantage points (tcpdump on HMI side)
  - Attacker node and packets light up red while an attack is active
- Right panel — 3-stage P&ID
  - Stage 1: Source → MV101 → T-101 → P101
  - Stage 2: T-201 with MV201 (pH dose) and AIT201/LIT201/FIT201
  - Stage 3: T-301 with MV302 (Cl₂ dose), P301, MV301 → Outlet
  - Tank levels animate from `LIT101/LIT201/LIT301` (mm)
  - Pumps/valves go green when ON, red and pulse when under attack
  - Pipe segments animate (dashed flow) when their source actuator is ON
- Bottom bar
  - Attack scenario picker, duration input, **Trigger** / **Stop** buttons
  - Label timeline (last 120 frames; red bars mark malicious windows)

### Triggering attacks from the UI

The Trigger button writes to Redis hash `attack:control` (the same key the
existing CLI examples target). The physics service applies the change at the
next tick.

```text
POST /api/attack {"action":"trigger","scenario":"mv201_stuck_on","duration_ticks":600}
POST /api/attack {"action":"stop"}
```

### Static architecture diagrams (for slides / paper)

Generate clean PNG diagrams (no live data) for inclusion in PPT or the thesis:

```bash
python -m src.dashboard.render_static_diagram --out output/diagrams
```

Outputs:
- `output/diagrams/dashboard_network.png`  — network topology only
- `output/diagrams/dashboard_pid.png`      — 3-stage P&ID only
- `output/diagrams/dashboard_overview.png` — both panels in one figure

Requires `matplotlib` on the host Python (no Redis needed).
