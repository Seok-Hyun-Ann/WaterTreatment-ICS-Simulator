#!/usr/bin/env bash
# ═══════════════════════════════════════════════════════════════════
# run_all_attacks_v2.sh
#
# Wrapper around the legacy run_all_attacks.sh that targets the
# upgraded physics_v2 stack instead of the legacy physics container.
#
# Strategy: we pre-build the physics_v2 image and define COMPOSE_FILE
# environment variable so docker compose merges the v2 override on
# top of the legacy compose file. The legacy script's `docker compose`
# calls then automatically pick up both files.
#
# The full attack timeline runs ≈ 12 hours of wall-clock at default
# scenario timings (the script itself has many `sleep` calls between
# scenarios and during attacks). Plan accordingly.
#
# Usage:
#   bash run_all_attacks_v2.sh
#
# Output:
#   $LEGACY_DIR/output/pcap_by_attack/*.pcap   (per-scenario)
#   $LEGACY_DIR/output/process_data_v2.csv     (physics trace)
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

# Build the v2 image first (the legacy script doesn't know about it)
echo "[*] Building physics_v2 image …"
docker build -f "$UPGRADE_DIR/integration/physics_v2/Dockerfile" \
             -t power-upgrade-physics-v2:latest "$UPGRADE_DIR" \
  2>&1 | tail -3

# COMPOSE_FILE merging: docker compose reads both files automatically.
# Use ":" as the separator on Linux/macOS/WSL. On native Windows shells
# this would need ";", but we run via bash (WSL/git-bash) so ":" is fine.
export COMPOSE_FILE="$LEGACY_DIR/docker-compose.yml:$HERE/docker-compose.v2.yml"

echo "[*] COMPOSE_FILE=$COMPOSE_FILE"
echo "[*] Delegating to legacy run_all_attacks.sh under v2 override …"
echo

cd "$LEGACY_DIR"
bash ./run_all_attacks.sh
