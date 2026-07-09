#!/usr/bin/env bash
# ═══════════════════════════════════════════════════════════════════
# run_all_attacks.sh
# MITRE ATT&CK for ICS 기법별 다양한 서브 공격을 포함한 PCAP 생성
# 캡처 위치: OT 네트워크 브리지 (가상 스위치)
#
# 사용법: bash run_all_attacks.sh
# ═══════════════════════════════════════════════════════════════════
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$PROJECT_DIR"

OUTPUT_DIR="$PROJECT_DIR/output"
PCAP_DIR="$OUTPUT_DIR/pcap_by_attack"
mkdir -p "$PCAP_DIR"

ATTACKER_IMAGE="wt-nids-simulator-attacker"
ATTACKER_IP="172.20.0.200"
CAPTURE_IMAGE="wt-nids-simulator-hmi1"
OT_NET="wt-nids-simulator_ot_network"
INT_NET="wt-nids-simulator_internal"

ATK_SEQ=0  # 서브 공격 시퀀스 번호

get_tick() {
  docker exec shared-state redis-cli GET sim:tick 2>/dev/null || echo 0
}

# ── 브리지 감지 ──
BRIDGE_IF=""
detect_bridge() {
  local net_id
  net_id=$(docker network inspect "$OT_NET" --format '{{.Id}}' | cut -c1-12)
  BRIDGE_IF="br-${net_id}"
  echo "[*] OT network bridge: $BRIDGE_IF"
}

# ── 캡처 (브리지 = 가상 스위치) ──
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
  echo "  [capture] started: $label on bridge $BRIDGE_IF (filter: $filter)"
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

# ── 단일 Modbus 공격 (캡처 관리 없이) ──
fire_modbus() {
  # $1=type $2=host $3=port $4=addr $5=value $6=duration_ticks $7=interval $8=restore
  local atype="$1" host="$2" port="$3" addr="$4" value="$5"
  local duration="$6" interval="$7" restore="${8:-}"

  ATK_SEQ=$((ATK_SEQ + 1))
  local cname="atk_${ATK_SEQ}"

  local tick start_tick
  tick=$(get_tick)
  start_tick=$((tick + 100))

  echo "    [sub-$ATK_SEQ] $atype → $host:$port reg=$addr val=$value dur=${duration}t int=${interval}s"

  docker rm -f "$cname" 2>/dev/null || true
  docker create --name "$cname" \
    --network "$OT_NET" --ip "$ATTACKER_IP" \
    -e "REDIS_HOST=shared-state" \
    -e "REDIS_PORT=6379" \
    -e "SERVICE_NAME=attacker" \
    -e "ATTACK_TYPE=$atype" \
    -e "TARGET_HOST=$host" \
    -e "TARGET_PORT=$port" \
    -e "REGISTER_ADDR=$addr" \
    -e "ATTACK_VALUE=$value" \
    -e "ATTACK_START_TICK=$start_tick" \
    -e "ATTACK_DURATION_TICKS=$duration" \
    -e "ATTACK_INTERVAL_SEC=$interval" \
    -e "RESTORE_VALUE=$restore" \
    "$ATTACKER_IMAGE" > /dev/null 2>&1
  docker network connect "$INT_NET" "$cname"
  docker start "$cname" > /dev/null 2>&1

  docker wait "$cname" > /dev/null 2>&1 || true
  docker logs "$cname" 2>&1 | grep -E "started|finished|sent|Scan|flood" || true
  docker rm "$cname" > /dev/null 2>&1 || true
}

# ── 단일 Spoof 공격 (캡처 관리 없이) ──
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

  local wait_sec=$(( duration / 20 + 10 ))
  sleep "$wait_sec"

  cmd_id="stp$(date +%s%N | cut -c1-12)"
  docker exec shared-state redis-cli HSET attack:control \
    cmd_id "$cmd_id" action stop > /dev/null
}

# ── ARP MitM 공격 (캡처 관리 없이) ──
fire_arp_mitm() {
  # $1=target_a(PLC) $2=target_b(HMI) $3=duration_ticks $4=interval
  local target_a="$1" target_b="$2" duration="$3" interval="$4"

  ATK_SEQ=$((ATK_SEQ + 1))
  local cname="atk_${ATK_SEQ}"

  local tick start_tick
  tick=$(get_tick)
  start_tick=$((tick + 100))

  echo "    [sub-$ATK_SEQ] arp_mitm → $target_a <-> $target_b dur=${duration}t int=${interval}s"

  docker rm -f "$cname" 2>/dev/null || true
  docker create --name "$cname" \
    --network "$OT_NET" --ip "$ATTACKER_IP" \
    --cap-add NET_ADMIN --cap-add NET_RAW \
    -e "REDIS_HOST=shared-state" \
    -e "REDIS_PORT=6379" \
    -e "SERVICE_NAME=attacker" \
    -e "ATTACK_TYPE=arp_mitm" \
    -e "TARGET_HOST=$target_a" \
    -e "TARGET_B=$target_b" \
    -e "TARGET_PORT=502" \
    -e "REGISTER_ADDR=0" \
    -e "ATTACK_VALUE=0" \
    -e "ATTACK_START_TICK=$start_tick" \
    -e "ATTACK_DURATION_TICKS=$duration" \
    -e "ATTACK_INTERVAL_SEC=$interval" \
    "$ATTACKER_IMAGE" > /dev/null 2>&1
  docker network connect "$INT_NET" "$cname"
  docker start "$cname" > /dev/null 2>&1

  docker wait "$cname" > /dev/null 2>&1 || true
  docker logs "$cname" 2>&1 | grep -E "started|finished|MitM|poison|resolved|iface" || true
  docker rm "$cname" > /dev/null 2>&1 || true
}

# ── 서브 공격 사이 정상 트래픽 갭 ──
gap() {
  local sec="${1:-30}"
  echo "    [gap] normal traffic ${sec}s"
  sleep "$sec"
}

# ═══════════════════════════════════════════════════════════════════
# MAIN
# ═══════════════════════════════════════════════════════════════════

echo "[*] Cleaning previous attack PCAPs …"
rm -f "$OUTPUT_DIR/process_data.csv" "$OUTPUT_DIR/labels_timeline.csv"
# 정상 baseline 30h PCAP은 보존
find "$PCAP_DIR" -name "*.pcap" ! -name "00_normal_baseline_30h.pcap" -delete 2>/dev/null || true

echo "[*] Building attacker image …"
docker compose --profile attack build attacker 2>&1 | tail -1

echo "[*] Starting simulator …"
docker compose down 2>/dev/null || true
docker compose up -d 2>&1 | tail -1
echo "[*] Waiting 40s for startup …"
sleep 40
detect_bridge
echo "[*] Tick: $(get_tick)"

# ═══════════════════════════════════════════════════════════════════
# T0836 Modify Parameter (~20분)
# FC06 Write Register로 Setpoint를 다양한 값/대상/간격으로 변경
# ═══════════════════════════════════════════════════════════════════
echo -e "\n══════════════════════════════════════════"
echo "══ T0836 Modify Parameter (~20min) ══"
echo "══════════════════════════════════════════"
start_capture "01_T0836_Modify_Parameter"

# PLC2 SP_PH201(HR110): 다양한 값, 다양한 간격
fire_modbus modify_parameter 172.20.0.20 502 110 1400 2400 1.0 700    # pH=14.0 max, 2min, 1초 간격
gap 30
fire_modbus modify_parameter 172.20.0.20 502 110 0 2400 2.0 700       # pH=0.0 min, 2min, 2초 간격
gap 45
fire_modbus modify_parameter 172.20.0.20 502 110 1000 1800 0.5 700    # pH=10.0 mid-high, 1.5min, 0.5초
gap 30
fire_modbus modify_parameter 172.20.0.20 502 110 300 1200 3.0 700     # pH=3.0 low, 1min, 3초 간격

gap 45

# PLC3 SP_CL301(HR210): 다양한 값, 다양한 간격
fire_modbus modify_parameter 172.20.0.30 502 210 0 2400 1.0 50        # Cl=0.0 off, 2min
gap 30
fire_modbus modify_parameter 172.20.0.30 502 210 500 2400 1.5 50      # Cl=5.0 max, 2min
gap 45
fire_modbus modify_parameter 172.20.0.30 502 210 250 1800 0.3 50      # Cl=2.5 mid, 1.5min, 빠름
gap 30
fire_modbus modify_parameter 172.20.0.30 502 210 100 1200 5.0 50      # Cl=1.0 low, 1min, 느림

stop_capture "01_T0836_Modify_Parameter"
echo "  [recovery] 60s …"; sleep 60


# ═══════════════════════════════════════════════════════════════════
# T0855 Unauthorized Command Message (~20분)
# FC05 Write Coil로 다양한 액추에이터를 무단 제어
# ═══════════════════════════════════════════════════════════════════
echo -e "\n══════════════════════════════════════════"
echo "══ T0855 Unauthorized Command Message (~20min) ══"
echo "══════════════════════════════════════════"
start_capture "02_T0855_Unauthorized_Command_Message"

# PLC1: MV101, P101
fire_modbus unauthorized_cmd 172.20.0.10 502 0 0 2400 1.0             # MV101=OFF, 2min, 1초
gap 30
fire_modbus unauthorized_cmd 172.20.0.10 502 1 0 2400 2.0             # P101=OFF, 2min, 2초
gap 45

# PLC2: P201, MV201
fire_modbus unauthorized_cmd 172.20.0.20 502 100 0 2400 1.0           # P201=OFF, 2min
gap 30
fire_modbus unauthorized_cmd 172.20.0.20 502 101 1 1800 1.5           # MV201=ON (강제), 1.5min
gap 45

# PLC3: P301, MV301, MV302
fire_modbus unauthorized_cmd 172.20.0.30 502 200 0 2400 1.0           # P301=OFF, 2min
gap 30
fire_modbus unauthorized_cmd 172.20.0.30 502 201 1 1800 2.0           # MV301=ON, 1.5min
gap 30
fire_modbus unauthorized_cmd 172.20.0.30 502 202 1 2400 0.5           # MV302=ON (빠름), 2min

gap 45

# 복합: 여러 PLC 연속 공격 (간격 변화)
fire_modbus unauthorized_cmd 172.20.0.10 502 0 0 1200 0.5             # MV101=OFF 빠름, 1min
gap 20
fire_modbus unauthorized_cmd 172.20.0.20 502 100 0 1200 3.0           # P201=OFF 느림, 1min

stop_capture "02_T0855_Unauthorized_Command_Message"
echo "  [recovery] 60s …"; sleep 60


# ═══════════════════════════════════════════════════════════════════
# T0806 Brute Force I/O (~20분)
# FC05 Write Coil로 고속 ON/OFF 토글, 속도와 대상 변화
# ═══════════════════════════════════════════════════════════════════
echo -e "\n══════════════════════════════════════════"
echo "══ T0806 Brute Force IO (~20min) ══"
echo "══════════════════════════════════════════"
start_capture "03_T0806_Brute_Force_IO"

# PLC1: MV101, P101 — 다양한 속도
fire_modbus brute_force_io 172.20.0.10 502 0 0 2400 0.05              # MV101 초고속, 2min
gap 30
fire_modbus brute_force_io 172.20.0.10 502 1 0 2400 0.1               # P101 고속, 2min
gap 30
fire_modbus brute_force_io 172.20.0.10 502 0 0 1200 0.5               # MV101 중속, 1min
gap 45

# PLC2: P201, MV201
fire_modbus brute_force_io 172.20.0.20 502 100 0 2400 0.05            # P201 초고속, 2min
gap 30
fire_modbus brute_force_io 172.20.0.20 502 101 0 1800 0.2             # MV201 중고속, 1.5min
gap 45

# PLC3: P301, MV302
fire_modbus brute_force_io 172.20.0.30 502 200 0 2400 0.05            # P301 초고속, 2min
gap 30
fire_modbus brute_force_io 172.20.0.30 502 202 0 1800 0.1             # MV302 고속, 1.5min
gap 30

# 극초고속 burst
fire_modbus brute_force_io 172.20.0.10 502 0 0 1200 0.02              # MV101 극초고속, 1min

stop_capture "03_T0806_Brute_Force_IO"
echo "  [recovery] 60s …"; sleep 60


# ═══════════════════════════════════════════════════════════════════
# T0861 Point & Tag Identification (~15분)
# FC03/FC01로 레지스터/코일 순차 스캔, 대상 PLC 변화
# ═══════════════════════════════════════════════════════════════════
echo -e "\n══════════════════════════════════════════"
echo "══ T0861 Point and Tag Identification (~15min) ══"
echo "══════════════════════════════════════════"
start_capture "04_T0861_Point_and_Tag_Identification"

# 각 PLC 전수 스캔 (HR 0-511, Coil 0-511)
fire_modbus register_scan 172.20.0.10 502 0 0 30000 0.05              # PLC1 풀스캔
gap 30
fire_modbus register_scan 172.20.0.20 502 0 0 30000 0.05              # PLC2 풀스캔
gap 30
fire_modbus register_scan 172.20.0.30 502 0 0 30000 0.05              # PLC3 풀스캔
gap 45

# 반복 스캔 (공격자가 변화 감지용으로 재스캔)
fire_modbus register_scan 172.20.0.10 502 0 0 30000 0.03              # PLC1 빠른 재스캔
gap 30
fire_modbus register_scan 172.20.0.20 502 0 0 30000 0.03              # PLC2 빠른 재스캔

stop_capture "04_T0861_Point_and_Tag_Identification"
echo "  [recovery] 60s …"; sleep 60


# ═══════════════════════════════════════════════════════════════════
# T0814 Denial of Service (~15분)
# FC03 대량 요청으로 PLC 과부하, 대상/강도/패턴 변화
# ═══════════════════════════════════════════════════════════════════
echo -e "\n══════════════════════════════════════════"
echo "══ T0814 Denial of Service (~15min) ══"
echo "══════════════════════════════════════════"
start_capture "05_T0814_Denial_of_Service"

# 각 PLC 순차 flood (서로 다른 레지스터)
fire_modbus dos_flood 172.20.0.10 502 0 0 2400 0.0                    # PLC1 HR0 flood, 2min
gap 30
fire_modbus dos_flood 172.20.0.20 502 100 0 2400 0.0                  # PLC2 HR100 flood, 2min
gap 30
fire_modbus dos_flood 172.20.0.30 502 200 0 2400 0.0                  # PLC3 HR200 flood, 2min
gap 45

# 다른 레지스터 대상 flood (공격 대상 변화)
fire_modbus dos_flood 172.20.0.10 502 1 0 1800 0.0                    # PLC1 HR1 flood, 1.5min
gap 30
fire_modbus dos_flood 172.20.0.20 502 101 0 1800 0.0                  # PLC2 HR101 flood, 1.5min
gap 30
fire_modbus dos_flood 172.20.0.30 502 201 0 1800 0.0                  # PLC3 HR201 flood, 1.5min

stop_capture "05_T0814_Denial_of_Service"
echo "  [recovery] 60s …"; sleep 60


# ═══════════════════════════════════════════════════════════════════
# T0856 Spoof Reporting Message (~25분)
# Redis 경유 센서값 바이어스, 다양한 센서/크기/방향
# ═══════════════════════════════════════════════════════════════════
echo -e "\n══════════════════════════════════════════"
echo "══ T0856 Spoof Reporting Message (~25min) ══"
echo "══════════════════════════════════════════"
start_capture "06_T0856_Spoof_Reporting_Message"

# LIT201 (Stage2 수위) — 양/음/중간 바이어스
fire_spoof lit201_bias_high 2400                                       # +120mm, 2min
gap 30
fire_spoof lit201_bias_low 2400                                        # -80mm, 2min
gap 30
fire_spoof lit201_bias_mid 1800                                        # +60mm, 1.5min
gap 45

# AIT301 (Stage3 염소) — 양/음 바이어스
fire_spoof ait301_bias_low 2400                                        # -0.25, 2min
gap 30
fire_spoof ait301_bias_high 2400                                       # +0.3, 2min
gap 45

# LIT301 (Stage3 수위) — 양/음 바이어스
fire_spoof lit301_bias_high 2400                                       # +120mm, 2min
gap 30
fire_spoof lit301_bias_low 2400                                        # -100mm, 2min
gap 45

# LIT101 (Stage1 수위)
fire_spoof lit101_bias_high 1800                                       # +150mm, 1.5min
gap 30
fire_spoof lit101_bias_low 1800                                        # -100mm, 1.5min
gap 30

# AIT201 (Stage2 pH) — 양/음 바이어스
fire_spoof ait201_bias_high 1800                                       # +2.0, 1.5min
gap 30
fire_spoof ait201_bias_low 1800                                        # -1.5, 1.5min
gap 30

# FIT201 (Stage2 유량)
fire_spoof fit201_bias_low 1800                                        # -0.25, 1.5min
gap 30
fire_spoof fit201_bias_high 1800                                       # +0.3, 1.5min

stop_capture "06_T0856_Spoof_Reporting_Message"
echo "  [recovery] 60s …"; sleep 60


# ═══════════════════════════════════════════════════════════════════
# T0830 Man in the Middle (~20분)
# ARP Spoofing으로 HMI↔PLC 사이 MAC 주소 변조
# 캡처 필터: tcp port 502 + arp (ARP 패킷도 캡처)
# ═══════════════════════════════════════════════════════════════════
echo -e "\n══════════════════════════════════════════"
echo "══ T0830 Man in the Middle (~20min) ══"
echo "══════════════════════════════════════════"
start_capture "07_T0830_Man_in_the_Middle" "tcp port 502 or arp"

# HMI1(172.20.0.100) <-> PLC1(172.20.0.10) 사이 ARP Spoofing — 다양한 간격
fire_arp_mitm 172.20.0.10 172.20.0.100 2400 2.0                       # PLC1↔HMI1, 2min, 2초 간격
gap 30
fire_arp_mitm 172.20.0.10 172.20.0.100 2400 0.5                       # PLC1↔HMI1, 2min, 0.5초 (빠름)
gap 45

# HMI1(172.20.0.100) <-> PLC2(172.20.0.20) 사이
fire_arp_mitm 172.20.0.20 172.20.0.100 2400 1.0                       # PLC2↔HMI1, 2min
gap 30
fire_arp_mitm 172.20.0.20 172.20.0.100 1800 3.0                       # PLC2↔HMI1, 1.5min, 느림
gap 45

# HMI2(172.20.0.101) <-> PLC1(172.20.0.10) 사이
fire_arp_mitm 172.20.0.10 172.20.0.101 2400 1.0                       # PLC1↔HMI2, 2min
gap 30

# HMI1 <-> PLC3(172.20.0.30) 사이
fire_arp_mitm 172.20.0.30 172.20.0.100 2400 0.5                       # PLC3↔HMI1, 2min, 빠름
gap 30

# HMI2 <-> PLC3 사이
fire_arp_mitm 172.20.0.30 172.20.0.101 1800 2.0                       # PLC3↔HMI2, 1.5min
gap 30

# HMI2 <-> PLC2 사이 — 극빠름
fire_arp_mitm 172.20.0.20 172.20.0.101 1200 0.2                       # PLC2↔HMI2, 1min, 극빠름

stop_capture "07_T0830_Man_in_the_Middle"


# ═══════════════════════════════════════════════════════════════════
# 종료
# ═══════════════════════════════════════════════════════════════════
echo -e "\n══ Stopping simulator ══"
docker compose down 2>/dev/null || true

echo -e "\n[*] ===== RESULTS ====="
echo "[*] CSV: $OUTPUT_DIR/process_data.csv"
echo "[*] PCAPs:"
ls -lhS "$PCAP_DIR"/*.pcap 2>/dev/null || echo "  (none)"
echo -e "\n[*] Done. Total pcap files: $(ls "$PCAP_DIR"/*.pcap 2>/dev/null | wc -l)"
