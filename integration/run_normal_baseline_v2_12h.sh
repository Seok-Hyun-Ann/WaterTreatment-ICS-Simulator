#!/usr/bin/env bash
# ═══════════════════════════════════════════════════════════════════
# run_normal_baseline_v2_12h.sh
#
# Capture 12 hours of normal operating traffic from the v2 stack with
# no attack injection. Produces a robust normal-baseline PCAP for both
# absolute-value and ratio-based analysis.
#
# Output (under $LEGACY_DIR/output/):
#   pcap_by_attack/v2_baseline/00_normal_baseline_v2_12h.pcap
#   process_data_v2.csv              (12 h cumulative trace)
#
# Run:
#   bash run_normal_baseline_v2_12h.sh
#
# Containers must stay up for 12 h wall-clock — keep the machine awake.
# ═══════════════════════════════════════════════════════════════════
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
UPGRADE_DIR="$(cd "$HERE/.." && pwd)"

# Locate the legacy wt-nids-simulator repository.
# Override:  export LEGACY_DIR=/absolute/path/to/wt-nids-simulator
LEGACY_DIR_DEFAULT="$UPGRADE_DIR/../wt-nids-simulator"
LEGACY_DIR="${LEGACY_DIR:-$LEGACY_DIR_DEFAULT}"
if [[ ! -d "$LEGACY_DIR" ]]; then
    echo "ERROR: legacy wt-nids-simulator repo not found at $LEGACY_DIR" >&2
    echo "  Set LEGACY_DIR=/path/to/wt-nids-simulator" >&2
    exit 1
fi
LEGACY_DIR="$(cd "$LEGACY_DIR" && pwd)"

OUTPUT_DIR="$LEGACY_DIR/output"
PCAP_DIR="$OUTPUT_DIR/pcap_by_attack/v2_baseline"
mkdir -p "$PCAP_DIR"

CAPTURE_IMAGE="wt-nids-simulator-hmi1"
OT_NET="wt-nids-simulator_ot_network"

# 12 hours = 43200 seconds
CAPTURE_SECONDS=${CAPTURE_SECONDS:-43200}
LABEL="00_normal_baseline_v2_12h"

export COMPOSE_FILE="$LEGACY_DIR/docker-compose.yml:$HERE/docker-compose.v2.yml"
echo "[*] COMPOSE_FILE=$COMPOSE_FILE"
echo "[*] Capture duration: ${CAPTURE_SECONDS}s ($(echo "scale=2; $CAPTURE_SECONDS/3600" | bc) h)"

BRIDGE_IF=""
detect_bridge() {
  local net_id
  net_id=$(docker network inspect "$OT_NET" --format '{{.Id}}' | cut -c1-12)
  BRIDGE_IF="br-${net_id}"
  echo "[*] OT bridge: $BRIDGE_IF"
}

start_capture() {
  local label="$1"
  local filter="${2:-tcp port 502 or arp}"
  local cname="cap_${label}"
  docker rm -f "$cname" 2>/dev/null || true
  docker run -d --name "$cname" \
    --privileged --pid=host --network=host \
    "$CAPTURE_IMAGE" \
    sh -c "nsenter -t 1 -n tcpdump -i $BRIDGE_IF -U -n -w /tmp/capture.pcap '$filter'" > /dev/null 2>&1
  sleep 2
  echo "  [capture] $label start (filter: $filter)"
}

stop_capture() {
  local label="$1"
  local cname="cap_${label}"
  docker kill "$cname" 2>/dev/null || true
  sleep 5
  local pcap_file="$PCAP_DIR/${label}.pcap"
  docker cp "${cname}:/tmp/capture.pcap" "$pcap_file" 2>/dev/null || true
  docker rm "$cname" 2>/dev/null || true
  if [ -f "$pcap_file" ]; then
    local sz
    sz=$(wc -c < "$pcap_file")
    echo "  [capture] saved: $pcap_file ($sz bytes)"
  fi
}

# ═══════════════════════════════════════════════════════════════════
# MAIN
# ═══════════════════════════════════════════════════════════════════

echo "[*] Building physics_v2 image (cached) …"
docker build -f "$UPGRADE_DIR/integration/physics_v2/Dockerfile" \
             -t power-upgrade-physics-v2:latest "$UPGRADE_DIR" \
  2>&1 | tail -2

echo "[*] Cleaning previous CSVs …"
rm -f "$OUTPUT_DIR/process_data.csv" "$OUTPUT_DIR/process_data_v2.csv" "$OUTPUT_DIR/labels_timeline.csv"
rm -f "$PCAP_DIR/${LABEL}.pcap" 2>/dev/null || true

echo "[*] Starting v2 stack …"
cd "$LEGACY_DIR"
docker compose down 2>/dev/null || true
docker compose up -d 2>&1 | tail -1
echo "[*] 30s startup wait …"
sleep 30
detect_bridge

echo -e "\n══ Normal baseline capture starting ══"
start_capture "$LABEL" "tcp port 502 or arp"

START_EPOCH=$(date +%s)
echo "[*] Capture start epoch: $START_EPOCH"
echo "[*] Capturing for ${CAPTURE_SECONDS}s …"

# Log progress every 30 minutes
INTERVAL=1800
ELAPSED=0
while [ "$ELAPSED" -lt "$CAPTURE_SECONDS" ]; do
  remaining=$((CAPTURE_SECONDS - ELAPSED))
  if [ "$remaining" -lt "$INTERVAL" ]; then
    sleep_for=$remaining
  else
    sleep_for=$INTERVAL
  fi
  sleep "$sleep_for"
  ELAPSED=$((ELAPSED + sleep_for))
  echo "  [progress] $(date '+%Y-%m-%d %H:%M:%S')  elapsed=${ELAPSED}s / ${CAPTURE_SECONDS}s"
done

echo -e "\n══ Stopping capture ══"
stop_capture "$LABEL"

echo -e "\n══ Stopping v2 stack ══"
docker compose down 2>/dev/null || true

echo -e "\n[*] ===== RESULTS ====="
echo "[*] CSVs:"
ls -lh "$OUTPUT_DIR"/*.csv 2>/dev/null || echo "  (none)"
echo "[*] PCAP:"
ls -lh "$PCAP_DIR/${LABEL}.pcap" 2>/dev/null || echo "  (none)"
echo "[*] Done."
