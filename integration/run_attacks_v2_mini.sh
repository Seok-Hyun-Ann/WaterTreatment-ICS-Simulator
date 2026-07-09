#!/usr/bin/env bash
# ═══════════════════════════════════════════════════════════════════
# run_attacks_v2_mini.sh
#
# Short (~15-20 min) mini attack campaign. 7 MITRE categories × one
# representative sub-attack × 60 s each. Uses the v2 docker compose
# override so only the physics container is replaced by physics_v2;
# attacker / PLC / HMI / Redis / network containers stay legacy.
#
# Output (under $LEGACY_DIR/output/):
#   pcap_by_attack/v2_mini/00_normal_baseline_60s.pcap
#   pcap_by_attack/v2_mini/0[1-7]_T0xxx_*.pcap
#   process_data_v2.csv                 (physics_v2 cumulative trace)
#   labels_timeline.csv                 (attack labels recorded by PLC)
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
PCAP_DIR="$OUTPUT_DIR/pcap_by_attack/v2_mini"
mkdir -p "$PCAP_DIR"

ATTACKER_IMAGE="wt-nids-simulator-attacker"
ATTACKER_IP="172.20.0.200"
CAPTURE_IMAGE="wt-nids-simulator-hmi1"
OT_NET="wt-nids-simulator_ot_network"
INT_NET="wt-nids-simulator_internal"

ATK_SEQ=0

get_tick() {
  docker exec shared-state redis-cli GET sim:tick 2>/dev/null || echo 0
}

# ── Docker compose with v2 override ──
export COMPOSE_FILE="$LEGACY_DIR/docker-compose.yml:$HERE/docker-compose.v2.yml"
echo "[*] COMPOSE_FILE=$COMPOSE_FILE"

# ── Detect the OT bridge interface ──
BRIDGE_IF=""
detect_bridge() {
  local net_id
  net_id=$(docker network inspect "$OT_NET" --format '{{.Id}}' | cut -c1-12)
  BRIDGE_IF="br-${net_id}"
  echo "[*] OT bridge: $BRIDGE_IF"
}

# ── Capture start/stop (same logic as the legacy script) ──
start_capture() {
  local label="$1"
  local filter="${2:-tcp port 502}"
  local cname="cap_${label}"
  docker rm -f "$cname" 2>/dev/null || true
  docker run -d --name "$cname" \
    --privileged --pid=host --network=host \
    "$CAPTURE_IMAGE" \
    sh -c "nsenter -t 1 -n tcpdump -i $BRIDGE_IF -U -n -w /tmp/capture.pcap '$filter'" > /dev/null 2>&1
  sleep 1
  echo "  [capture] $label start (filter: $filter)"
}

stop_capture() {
  local label="$1"
  local cname="cap_${label}"
  docker kill "$cname" 2>/dev/null || true
  sleep 2
  local pcap_file="$PCAP_DIR/${label}.pcap"
  docker cp "${cname}:/tmp/capture.pcap" "$pcap_file" 2>/dev/null || true
  docker rm "$cname" 2>/dev/null || true
  if [ -f "$pcap_file" ]; then
    echo "  [capture] saved: $pcap_file ($(wc -c < "$pcap_file") bytes)"
  fi
}

# ── Fire a Modbus attack container (FC05/FC06/FC03) ──
# Dual injection: (1) the attacker container sends real Modbus packets
# onto the OT network so the PCAP carries the network signature; (2) at
# the same time, the attack:actuator_force / attack:setpoint_override
# Redis keys are set so physics_v2 applies the equivalent effect on the
# process side. Both paths must run together for the PCAP signature and
# the process_data effect to coexist.
fire_modbus() {
  # $1=type $2=host $3=port $4=addr $5=value $6=duration_ticks $7=interval $8=restore
  local atype="$1" host="$2" port="$3" addr="$4" value="$5"
  local duration="$6" interval="$7" restore="${8:-}"

  ATK_SEQ=$((ATK_SEQ + 1))
  local cname="atk_${ATK_SEQ}"
  local tick start_tick
  tick=$(get_tick)
  start_tick=$((tick + 100))

  echo "    [sub-$ATK_SEQ] $atype → $host reg=$addr val=$value dur=${duration}t int=${interval}s"

  # ── (a) Resolve which actuator coil / setpoint corresponds to (host, addr) ──
  local sp_name="" sp_val="" coil_name="" coil_val=""
  case "$atype" in
    modify_parameter)
      case "$host:$addr" in
        172.20.0.20:110) sp_name="SP_PH201"
                         sp_val=$(awk -v v="$value" 'BEGIN{printf "%.4f", v/100}') ;;
        172.20.0.30:210) sp_name="SP_CL301"
                         sp_val=$(awk -v v="$value" 'BEGIN{printf "%.4f", v/100}') ;;
      esac
      ;;
    unauthorized_cmd|brute_force_io)
      case "$host:$addr" in
        172.20.0.10:0)   coil_name="MV101" ;;
        172.20.0.10:1)   coil_name="P101"  ;;
        172.20.0.20:100) coil_name="P201"  ;;
        172.20.0.20:101) coil_name="MV201" ;;
        172.20.0.30:200) coil_name="P301"  ;;
        172.20.0.30:201) coil_name="MV301" ;;
        172.20.0.30:202) coil_name="MV302" ;;
      esac
      coil_val="$value"
      ;;
    # register_scan / dos_flood — read-only, no process effect
  esac

  # ── (b) Set redis signal BEFORE attack starts ──
  if [ -n "$sp_name" ]; then
    docker exec shared-state redis-cli HSET attack:setpoint_override \
      "$sp_name" "$sp_val" > /dev/null
    echo "      redis: HSET attack:setpoint_override $sp_name $sp_val"
  elif [ -n "$coil_name" ]; then
    docker exec shared-state redis-cli HSET attack:actuator_force \
      "$coil_name" "$coil_val" > /dev/null
    echo "      redis: HSET attack:actuator_force $coil_name $coil_val"
  fi

  # ── (c) Send Modbus packets via attacker container (network signature) ──
  docker rm -f "$cname" 2>/dev/null || true
  docker create --name "$cname" \
    --network "$OT_NET" --ip "$ATTACKER_IP" \
    -e "REDIS_HOST=shared-state" -e "REDIS_PORT=6379" \
    -e "SERVICE_NAME=attacker" \
    -e "ATTACK_TYPE=$atype" -e "TARGET_HOST=$host" -e "TARGET_PORT=$port" \
    -e "REGISTER_ADDR=$addr" -e "ATTACK_VALUE=$value" \
    -e "ATTACK_START_TICK=$start_tick" -e "ATTACK_DURATION_TICKS=$duration" \
    -e "ATTACK_INTERVAL_SEC=$interval" -e "RESTORE_VALUE=$restore" \
    "$ATTACKER_IMAGE" > /dev/null 2>&1
  docker network connect "$INT_NET" "$cname"
  docker start "$cname" > /dev/null 2>&1
  docker wait "$cname" > /dev/null 2>&1 || true
  docker rm "$cname" > /dev/null 2>&1 || true

  # ── (d) Clear redis signal AFTER attack completes ──
  if [ -n "$sp_name" ]; then
    docker exec shared-state redis-cli HDEL attack:setpoint_override "$sp_name" > /dev/null
    echo "      redis: HDEL attack:setpoint_override $sp_name (restore default)"
  elif [ -n "$coil_name" ]; then
    docker exec shared-state redis-cli HDEL attack:actuator_force "$coil_name" > /dev/null
    echo "      redis: HDEL attack:actuator_force $coil_name (release)"
  fi
}

# ── Spoof (sensor bias via Redis) ──
fire_spoof() {
  local scenario="$1" duration="$2"
  ATK_SEQ=$((ATK_SEQ + 1))
  local tick start_tick
  tick=$(get_tick)
  start_tick=$((tick + 100))
  echo "    [sub-$ATK_SEQ] spoof: $scenario dur=${duration}t"
  local cmd_id="atk$(date +%s%N | cut -c1-12)"
  docker exec shared-state redis-cli HSET attack:control \
    cmd_id "$cmd_id" action trigger scenario "$scenario" \
    start_tick "$start_tick" duration_ticks "$duration" > /dev/null
  local wait_sec=$(( duration / 20 + 5 ))
  sleep "$wait_sec"
  cmd_id="stp$(date +%s%N | cut -c1-12)"
  docker exec shared-state redis-cli HSET attack:control \
    cmd_id "$cmd_id" action stop > /dev/null
}

# ── ARP MitM ──
fire_arp_mitm() {
  local target_a="$1" target_b="$2" duration="$3" interval="$4"
  ATK_SEQ=$((ATK_SEQ + 1))
  local cname="atk_${ATK_SEQ}"
  local tick start_tick
  tick=$(get_tick)
  start_tick=$((tick + 100))
  echo "    [sub-$ATK_SEQ] arp_mitm $target_a <-> $target_b dur=${duration}t int=${interval}s"
  docker rm -f "$cname" 2>/dev/null || true
  docker create --name "$cname" \
    --network "$OT_NET" --ip "$ATTACKER_IP" \
    --cap-add NET_ADMIN --cap-add NET_RAW \
    -e "REDIS_HOST=shared-state" -e "REDIS_PORT=6379" \
    -e "SERVICE_NAME=attacker" \
    -e "ATTACK_TYPE=arp_mitm" \
    -e "TARGET_HOST=$target_a" -e "TARGET_B=$target_b" \
    -e "TARGET_PORT=502" -e "REGISTER_ADDR=0" -e "ATTACK_VALUE=0" \
    -e "ATTACK_START_TICK=$start_tick" -e "ATTACK_DURATION_TICKS=$duration" \
    -e "ATTACK_INTERVAL_SEC=$interval" \
    "$ATTACKER_IMAGE" > /dev/null 2>&1
  docker network connect "$INT_NET" "$cname"
  docker start "$cname" > /dev/null 2>&1
  docker wait "$cname" > /dev/null 2>&1 || true
  docker rm "$cname" > /dev/null 2>&1 || true
}

gap() { local sec="${1:-30}"; echo "    [gap] ${sec}s"; sleep "$sec"; }

# ═══════════════════════════════════════════════════════════════════
# MAIN
# ═══════════════════════════════════════════════════════════════════
echo "[*] Building physics_v2 image …"
docker build -f "$UPGRADE_DIR/integration/physics_v2/Dockerfile" \
             -t power-upgrade-physics-v2:latest "$UPGRADE_DIR" \
  2>&1 | tail -2

echo "[*] Cleaning v2_mini PCAPs and process CSVs …"
rm -f "$OUTPUT_DIR/process_data.csv" "$OUTPUT_DIR/process_data_v2.csv" "$OUTPUT_DIR/labels_timeline.csv"
rm -f "$PCAP_DIR"/*.pcap 2>/dev/null || true

echo "[*] Building attacker image …"
cd "$LEGACY_DIR"
docker compose --profile attack build attacker 2>&1 | tail -1

echo "[*] Starting v2 stack …"
docker compose down 2>/dev/null || true
docker compose up -d 2>&1 | tail -1
echo "[*] 30s startup wait …"
sleep 30
detect_bridge
echo "[*] Tick: $(get_tick)"

# ── Normal baseline 60s ──
echo -e "\n══ 00 Normal baseline 60s ══"
start_capture "00_normal_baseline_60s"
sleep 60
stop_capture "00_normal_baseline_60s"
gap 15

# ── T0836: PLC2 SP_PH201=14.0, 60s ──
echo -e "\n══ 01 T0836 Modify Parameter (60s) ══"
start_capture "01_T0836_Modify_Parameter"
fire_modbus modify_parameter 172.20.0.20 502 110 1400 1200 1.0 700
stop_capture "01_T0836_Modify_Parameter"
gap 30

# ── T0855: PLC1 MV101=OFF, 60s ──
echo -e "\n══ 02 T0855 Unauthorized Command (60s) ══"
start_capture "02_T0855_Unauthorized_Command_Message"
fire_modbus unauthorized_cmd 172.20.0.10 502 0 0 1200 1.0
stop_capture "02_T0855_Unauthorized_Command_Message"
gap 30

# ── T0806: PLC1 MV101 toggle, 60s @ 0.05s interval ──
echo -e "\n══ 03 T0806 Brute Force IO (60s) ══"
start_capture "03_T0806_Brute_Force_IO"
fire_modbus brute_force_io 172.20.0.10 502 0 0 1200 0.05
stop_capture "03_T0806_Brute_Force_IO"
gap 30

# ── T0861: PLC1 full register scan, 60s ──
echo -e "\n══ 04 T0861 Point and Tag ID (60s) ══"
start_capture "04_T0861_Point_and_Tag_Identification"
fire_modbus register_scan 172.20.0.10 502 0 0 1200 0.05
stop_capture "04_T0861_Point_and_Tag_Identification"
gap 30

# ── T0814: PLC1 HR0 flood 60s ──
echo -e "\n══ 05 T0814 Denial of Service (60s) ══"
start_capture "05_T0814_Denial_of_Service"
fire_modbus dos_flood 172.20.0.10 502 0 0 1200 0.0
stop_capture "05_T0814_Denial_of_Service"
gap 30

# ── T0856: lit201_bias_high 60s ──
echo -e "\n══ 06 T0856 Spoof Reporting (60s) ══"
start_capture "06_T0856_Spoof_Reporting_Message"
fire_spoof lit201_bias_high 1200
stop_capture "06_T0856_Spoof_Reporting_Message"
gap 30

# ── T0830: PLC1 ↔ HMI1 ARP 60s ──
echo -e "\n══ 07 T0830 Man in the Middle (60s) ══"
start_capture "07_T0830_Man_in_the_Middle" "tcp port 502 or arp"
fire_arp_mitm 172.20.0.10 172.20.0.100 1200 2.0
stop_capture "07_T0830_Man_in_the_Middle"

echo -e "\n══ Preserving CSVs before stack stop ══"
# Preserve to v2_mini so the next campaign does not overwrite process_data_v2.csv
if [ -f "$OUTPUT_DIR/process_data_v2.csv" ]; then
  cp "$OUTPUT_DIR/process_data_v2.csv" "$PCAP_DIR/process_data_v2_mini.csv"
  echo "  [preserve] $PCAP_DIR/process_data_v2_mini.csv ($(wc -c < "$PCAP_DIR/process_data_v2_mini.csv") bytes)"
fi

echo -e "\n══ Stopping v2 stack ══"
docker compose down 2>/dev/null || true

echo -e "\n[*] ===== RESULTS ====="
echo "[*] CSVs:"
ls -lh "$OUTPUT_DIR"/*.csv 2>/dev/null || echo "  (none)"
echo "[*] PCAPs:"
ls -lhS "$PCAP_DIR"/*.pcap 2>/dev/null || echo "  (none)"
echo -e "\n[*] Done."
