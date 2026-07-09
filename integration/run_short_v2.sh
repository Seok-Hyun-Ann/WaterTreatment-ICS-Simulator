#!/usr/bin/env bash
# ═══════════════════════════════════════════════════════════════════
# run_short_v2.sh
#
# Quick end-to-end verification on the v2 stack:
#   1. boot legacy + v2 override (8 containers)
#   2. let it run 60 s of normal traffic for warm-up
#   3. capture 60 s normal baseline + 1 modify_parameter attack
#   4. tear down
#
# Output: output/v2_short/
#   normal_60s.pcap, attack_modify_parameter.pcap, process_data_v2.csv
#
# Usage: bash run_short_v2.sh
# ═══════════════════════════════════════════════════════════════════
set -euo pipefail

# Resolve directories
HERE="$(cd "$(dirname "$0")" && pwd)"                    # integration/
UPGRADE_DIR="$(cd "$HERE/.." && pwd)"                    # repo root

# Locate the legacy wt-nids-simulator repository.
#
# Order of resolution:
#   1. $LEGACY_DIR (if exported by the caller)
#   2. ../wt-nids-simulator  (default: sibling of this repo)
#
# To override:  export LEGACY_DIR=/absolute/path/to/wt-nids-simulator
LEGACY_DIR_DEFAULT="$UPGRADE_DIR/../wt-nids-simulator"
LEGACY_DIR="${LEGACY_DIR:-$LEGACY_DIR_DEFAULT}"
if [[ ! -d "$LEGACY_DIR" ]]; then
    echo "ERROR: legacy wt-nids-simulator repo not found." >&2
    echo "  Tried: $LEGACY_DIR" >&2
    echo "  Set LEGACY_DIR to the absolute path of the legacy repo:" >&2
    echo "    export LEGACY_DIR=/path/to/wt-nids-simulator" >&2
    exit 1
fi
LEGACY_DIR="$(cd "$LEGACY_DIR" && pwd)"
COMPOSE_LEGACY="$LEGACY_DIR/docker-compose.yml"
COMPOSE_V2="$HERE/docker-compose.v2.yml"
OUTPUT_DIR="$UPGRADE_DIR/output/v2_short"
mkdir -p "$OUTPUT_DIR"

ATTACKER_IMAGE="wt-nids-simulator-attacker"
ATTACKER_IP="172.20.0.200"
CAPTURE_IMAGE="wt-nids-simulator-hmi1"
OT_NET="wt-nids-simulator_ot_network"
INT_NET="wt-nids-simulator_internal"

# Compose command prefix — must run from LEGACY_DIR so project name is
# "wt-nids-simulator" (matching the network names above).
COMPOSE="docker compose -f $COMPOSE_LEGACY -f $COMPOSE_V2"

cd "$LEGACY_DIR"

get_tick() {
  docker exec shared-state redis-cli GET sim:tick 2>/dev/null || echo 0
}

detect_bridge() {
  local net_id
  net_id=$(docker network inspect "$OT_NET" --format '{{.Id}}' | cut -c1-12)
  echo "br-${net_id}"
}

# ── (1) Build & boot ──
echo "[*] Building physics_v2 image …"
docker build -f "$UPGRADE_DIR/integration/physics_v2/Dockerfile" \
             -t power-upgrade-physics-v2:latest "$UPGRADE_DIR" \
  2>&1 | tail -3

echo "[*] Stopping any previous stack …"
$COMPOSE down 2>/dev/null || true

echo "[*] Booting v2 stack …"
$COMPOSE up -d
sleep 5

echo "[*] Container status:"
$COMPOSE ps

BRIDGE_IF=$(detect_bridge)
echo "[*] OT bridge: $BRIDGE_IF"

# ── (2) Warm-up ──
echo "[*] Warming up 60 s …"
sleep 60
echo "[*] Tick after warm-up: $(get_tick)"

# ── (3a) Normal baseline capture (60 s) ──
echo "[*] Starting normal-baseline capture (60 s) …"
docker rm -f cap_v2_normal 2>/dev/null || true
docker run -d --name cap_v2_normal \
  --privileged --pid=host --network=host \
  "$CAPTURE_IMAGE" \
  sh -c "nsenter -t 1 -n tcpdump -i $BRIDGE_IF -U -n -w /tmp/capture.pcap 'tcp port 502'" \
  > /dev/null

sleep 60
docker kill cap_v2_normal > /dev/null
sleep 2
docker cp cap_v2_normal:/tmp/capture.pcap "$OUTPUT_DIR/normal_60s.pcap" 2>/dev/null || true
docker rm cap_v2_normal > /dev/null
echo "[*] saved normal_60s.pcap ($(wc -c < "$OUTPUT_DIR/normal_60s.pcap" 2>/dev/null || echo 0) bytes)"

# ── (3b) Attack: modify_parameter ──
echo "[*] Starting attack capture (modify_parameter, 60 s) …"
docker rm -f cap_v2_attack 2>/dev/null || true
docker run -d --name cap_v2_attack \
  --privileged --pid=host --network=host \
  "$CAPTURE_IMAGE" \
  sh -c "nsenter -t 1 -n tcpdump -i $BRIDGE_IF -U -n -w /tmp/capture.pcap 'tcp port 502'" \
  > /dev/null

sleep 1

ATTACK_DURATION_TICKS=600    # 30 s of attack
TICK0=$(get_tick)
START_TICK=$((TICK0 + 20))

echo "    starting at tick=$START_TICK (now=$TICK0), duration=$ATTACK_DURATION_TICKS"
docker rm -f atk_v2 2>/dev/null || true
docker create --name atk_v2 \
  --network "$OT_NET" --ip "$ATTACKER_IP" \
  -e "REDIS_HOST=shared-state" \
  -e "REDIS_PORT=6379" \
  -e "SERVICE_NAME=attacker" \
  -e "ATTACK_TYPE=modify_parameter" \
  -e "TARGET_HOST=172.20.0.20" \
  -e "TARGET_PORT=502" \
  -e "REGISTER_ADDR=110" \
  -e "ATTACK_VALUE=1400" \
  -e "ATTACK_START_TICK=$START_TICK" \
  -e "ATTACK_DURATION_TICKS=$ATTACK_DURATION_TICKS" \
  -e "ATTACK_INTERVAL_SEC=1.0" \
  -e "RESTORE_VALUE=700" \
  "$ATTACKER_IMAGE" > /dev/null
docker network connect "$INT_NET" atk_v2 2>/dev/null || true
docker start atk_v2 > /dev/null
docker wait atk_v2 > /dev/null
docker logs atk_v2 2>&1 | tail -5
docker rm atk_v2 > /dev/null

# Let a few more polls happen, then stop capture
sleep 5
docker kill cap_v2_attack > /dev/null
sleep 2
docker cp cap_v2_attack:/tmp/capture.pcap "$OUTPUT_DIR/attack_modify_parameter.pcap" \
  2>/dev/null || true
docker rm cap_v2_attack > /dev/null
echo "[*] saved attack_modify_parameter.pcap ($(wc -c < "$OUTPUT_DIR/attack_modify_parameter.pcap" 2>/dev/null || echo 0) bytes)"

# ── (4) Copy CSV trace + tear down ──
echo "[*] Copying process_data_v2.csv …"
cp "$LEGACY_DIR/output/process_data_v2.csv" "$OUTPUT_DIR/" 2>/dev/null || true
echo "[*] Final tick: $(get_tick)"

echo "[*] Tearing down …"
$COMPOSE down

echo ""
echo "=== Done. Output in $OUTPUT_DIR ==="
ls -la "$OUTPUT_DIR"
