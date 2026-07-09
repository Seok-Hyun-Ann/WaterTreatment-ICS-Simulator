# Docker end-to-end verification

## What was verified

1. `physics_v2` image builds from `integration/physics_v2/Dockerfile`.
2. The merged compose (legacy `docker-compose.yml` +
   `integration/docker-compose.v2.yml`) produces a clean config: 8
   services, physics uses the new image, all other services unchanged.
3. The full 8-container stack boots cleanly:
   `shared-state, physics, plc1, plc2, plc3, hmi1, hmi2, dashboard`.
4. `physics_v2` mirrors the new core's StateBuffer to the legacy Redis
   schema correctly:
   - `sim:tick` advances tick-by-tick.
   - `sim:state` = `running`.
   - `sensor:plc{1,2,3}`, `act:plc{1,2,3}`, `sp:plc{2,3}` populated with
     the right tag names.
5. Legacy `plc1/2/3` Modbus servers respond to `hmi1`/`hmi2` polls. HMI
   snapshot in Redis includes `[HR_register_values]` and `[coil_values]`
   in the legacy format.
6. Legacy `attacker` container runs unmodified — Modbus FC06
   (`modify_parameter`) writes to PLC2's HR110 and the new core picks
   the change up at the next PLC scan.
7. CSV trace `output/process_data_v2.csv` is written with the new
   schema (52 columns including buffered chemistry alkalinity / CT /
   demand fields).

## How to reproduce

The legacy `wt-nids-simulator/` repository must be available. Set
`LEGACY_DIR` if it lives elsewhere than the default sibling directory.

```bash
# 1. Build the physics_v2 image (from the repo root, NOT integration/)
docker build -f integration/physics_v2/Dockerfile \
             -t power-upgrade-physics-v2:latest .

# 2. Bring up the merged stack (run from the legacy repo)
cd "$LEGACY_DIR"
docker compose \
  -f docker-compose.yml \
  -f /path/to/this-repo/integration/docker-compose.v2.yml \
  up -d

# 3. Verify
docker exec shared-state redis-cli GET sim:tick    # should advance
docker exec shared-state redis-cli HGETALL sensor:plc2

# 4. Run an attack
docker compose --profile attack run --rm \
  -e ATTACK_TYPE=modify_parameter \
  -e TARGET_HOST=172.20.0.20 -e TARGET_PORT=502 \
  -e REGISTER_ADDR=110 -e ATTACK_VALUE=1400 \
  -e ATTACK_START_TICK=10 -e ATTACK_DURATION_TICKS=200 \
  -e ATTACK_INTERVAL_SEC=1.0 -e RESTORE_VALUE=700 \
  attacker

# 5. Tear down
docker compose -f docker-compose.yml \
               -f /path/to/this-repo/integration/docker-compose.v2.yml \
               down
```

## Key design points proven

| Concern | Result |
|---|---|
| Compose file merge | clean — `build: !reset null` removes the legacy build block, image-only override applied |
| State publishing | all expected hashes present (sensor, act, sp, sim:tick, sim:state, sim:start_ts, sim:ready) |
| Modbus interoperability | legacy plc1/2/3 (pymodbus servers) work unchanged with the new core's data |
| HMI polling | legacy hmi1/hmi2 receive HR/coil reads from the new core's Modbus tag images |
| Attacker compatibility | legacy attacker container (FC06 modify_parameter) operates unchanged |
| Trace output | `process_data_v2.csv` written with full new schema |

## Known limitations (intentional)

- **`attack:control` Redis key** (legacy physics-level scenarios) is NOT
  honoured by `physics_v2`. Use the runtime API
  (`AttackTimeline.apply()` / `set_sensor_bias()`) for sim-side scenarios,
  or run the legacy attacker container for network-level scenarios.
- **PLC control logic** is still the legacy plc1/2/3. The new core's
  `Stage{1,2,3}PLC` classes run inside `physics_v2` for *consistency
  checking* but the network-visible PLC behaviour is the legacy one.
  Full PLC reimplementation is future work.
- **HMI containers** (hmi1/hmi2) still poll Modbus from the legacy plc
  containers; their behaviour and traffic is unchanged.
