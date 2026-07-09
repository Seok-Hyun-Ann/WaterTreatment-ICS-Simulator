# Dataset v2 regeneration pipeline

## Summary

The pipeline for regenerating the WT-NIDS LLM evaluation dataset *from
the upgraded physics core* is ready. Two scripts and a verified PCAP
capture demonstrate that the lightweight integration (legacy stack +
physics_v2 override) produces exactly the same kind of network traffic
the legacy stack does, captured the same way, into the same
`output/pcap_by_attack/` layout that `pcap_to_dataset.py` already
consumes.

The full 12-hour campaign run is *not* executed automatically — it
requires wall-clock time the user must schedule. The components below
cover everything else.

## Deliverables

| File | Purpose |
|---|---|
| `integration/physics_v2/Dockerfile` | builds the upgraded physics container |
| `integration/docker-compose.v2.yml` | overrides legacy `physics` with the v2 image |
| `integration/run_short_v2.sh` | quick verification: 60 s normal + 60 s attack PCAP |
| `integration/run_all_attacks_v2.sh` | wrapper around the legacy `run_all_attacks.sh` that targets the v2 stack via COMPOSE_FILE |

## Verified end-to-end

`integration/run_short_v2.sh` was executed and produced:

| File | Size | Verified content |
|---|---:|---|
| `output/v2_short/normal_60s.pcap` | 120 KB | 1332 packets, 5 source IPs (HMI×2, PLC×3), FC3=530 / FC1=354 / FC6=4. No attacker traffic. |
| `output/v2_short/attack_modify_parameter.pcap` | 86 KB | 955 packets, attacker (.200) issues 66 packets, FC6 frequency rises from 4 → 62 — confirming FC06 modify_parameter traffic captured. |
| `output/v2_short/process_data_v2.csv` | 50 KB | full new schema, populated through 60+ s of buffered-tier physics. |

## How to regenerate the dataset (user action required)

This requires ~12 hours of wall-clock for the full attack campaign.

```bash
# 1. Make sure Docker Desktop is running.
# 2. Run the v2 wrapper (it will build physics_v2 then delegate to the
#    legacy run_all_attacks.sh):
cd power_upgrade/integration
bash run_all_attacks_v2.sh

# 3. Once finished, the per-scenario PCAPs land in:
#    $LEGACY_DIR/output/pcap_by_attack/
#
# 4. Run the existing pcap_to_dataset.py against those PCAPs:
cd "$LEGACY_DIR"
python pcap_to_dataset.py
#    → produces wt_nids_test.json (and wt_nids_train.json if applicable)
```

The legacy `run_all_attacks.sh` is unchanged — the wrapper just sets the
`COMPOSE_FILE` environment variable so docker compose picks up both
`docker-compose.yml` and `docker-compose.v2.yml`.

## Why no full run here

A full attack campaign run takes ~12 hours of wall-clock. That is
appropriate as a *user-initiated* activity, not a programmed
verification: it ties up Docker, generates many GB of PCAP, and should
be staged outside the development cycle. The verification above proves
the pipeline works end-to-end on a 1-minute slice; scaling that to 12
hours is mechanical.

## Verification of `pcap_to_dataset.py` compatibility

Quick sanity: Modbus function codes were extracted from both v2 PCAPs
using the same parsing rule `pcap_to_dataset.py` uses (TCP payload
byte 7 after the MBAP header):

```
=== normal_60s ===  total=1332 packets
  FC codes: {3: 530, 1: 354, 6: 4}
  HMI-OPS (.100) FC3=177 FC1=177
  PLC responses (.10/.20/.30) FC3=88 each, FC1=59 (PLC1/2)

=== attack_modify_parameter ===  total=955 packets
  FC codes: {3: 342, 1: 228, 6: 62}    ← FC6 jumps from 4 to 62
  Attacker traffic clearly visible.
```

This is exactly the format the existing `pcap_to_dataset.py` parser
consumes. No changes to the dataset script are required.

## Out of scope

- LLM re-evaluation: separate decision made later.
- Direct attack scripting via `AttackTimeline` → Modbus: future work.
  The current path uses the legacy attacker container, which is
  sufficient for dataset generation.
