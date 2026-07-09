"""
WT-NIDS PCAP → LLM Test Dataset Converter
============================================
Reads PCAP files from the WT-NIDS simulator and converts them into
instruction/output JSON pairs for LLM evaluation (testing).

- Single-packet attacks (Modify Parameter, Unauthorized Command):
    → One instruction per Modbus transaction
- Frequency-based attacks (Brute Force, Register Scan, DoS):
    → Windowed summary describing burst behavior
- Spoof Reporting:
    → PLC response with anomalous values
- ARP MITM:
    → ARP poisoning packets
- Normal traffic:
    → Sampled Modbus transactions labeled "Benign"

Usage:
    python pcap_to_dataset.py
    → Outputs wt_nids_test.json (all samples for testing)
"""

import json
import os
import random
import struct
from collections import Counter, defaultdict
from pathlib import Path

from scapy.all import rdpcap, TCP, IP, ARP, Raw, Ether, PcapReader

from labels import ATTACK_LABELS, LABEL_FORMAT

# ====== Configuration ======
# Paths resolve relative to the repository by default and can be overridden
# with the WT_PCAP_DIR / WT_OUTPUT_DIR environment variables.
_REPO_ROOT = Path(__file__).resolve().parent.parent
PCAP_DIR = Path(os.environ.get(
    "WT_PCAP_DIR", _REPO_ROOT / "wt-nids-simulator" / "output" / "pcap_by_attack"))
OUTPUT_DIR = Path(os.environ.get("WT_OUTPUT_DIR", _REPO_ROOT / "output"))
SEED = 42
random.seed(SEED)

# How many samples to extract per category (all used for testing)
SAMPLES_PER_CATEGORY = {
    "normal":               200,
    "modify_parameter":     100,
    "unauthorized_command":  100,
    "brute_force_io":       100,
    "register_scan":        100,
    "denial_of_service":    100,
    "spoof_reporting":      100,
    "arp_mitm":             100,
}

# Window size for frequency-based attacks (seconds)
WINDOW_SEC = 5.0

# PCAP file mapping
PCAP_FILES = {
    "normal":               "00_normal_baseline_30h.pcap",
    "modify_parameter":     "01_T0836_Modify_Parameter.pcap",
    "unauthorized_command":  "02_T0855_Unauthorized_Command_Message.pcap",
    "brute_force_io":       "03_T0806_Brute_Force_IO.pcap",
    "register_scan":        "04_T0861_Point_and_Tag_Identification.pcap",
    "denial_of_service":    "05_T0814_Denial_of_Service.pcap",
    "spoof_reporting":      "06_T0856_Spoof_Reporting_Message.pcap",
    "arp_mitm":             "07_T0830_Man_in_the_Middle.pcap",
}

# ====== Device name lookups ======
IP_NAMES = {
    "172.20.0.10":  "PLC1",
    "172.20.0.20":  "PLC2",
    "172.20.0.30":  "PLC3",
    "172.20.0.100": "HMI1-OPS",
    "172.20.0.101": "HMI2-ENG",
    "172.20.0.200": "Attacker",
}

PLC_IPS = {"172.20.0.10", "172.20.0.20", "172.20.0.30"}
HMI_IPS = {"172.20.0.100", "172.20.0.101"}
ATTACKER_IP = "172.20.0.200"
SETPOINT_REG_ADDRS = {110, 210}

FC_NAMES = {
    1: "Read Coils",
    3: "Read Holding Registers",
    5: "Write Single Coil",
    6: "Write Single Register",
    16: "Write Multiple Registers",
}

# Register → sensor tag mapping
REG_TAGS = {
    0: "LIT101", 1: "FIT101", 2: "(unused)", 3: "(unused)",
    10: "SP (unused)",
    100: "LIT201", 101: "AIT201 (pH)", 102: "FIT201", 103: "(unused)",
    110: "SP_PH201 (pH setpoint)",
    200: "LIT301", 201: "AIT301 (chlorine)", 202: "FIT301", 203: "(unused)",
    210: "SP_CL301 (Cl setpoint)",
}

COIL_TAGS = {
    0: "MV101 (inlet valve)", 1: "P101 (transfer pump)", 2: "(unused)",
    100: "P201 (transfer pump)", 101: "MV201 (dosing valve)", 102: "(unused)",
    200: "P301 (discharge pump)", 201: "MV301 (outlet valve)", 202: "MV302 (Cl dosing valve)",
}


def _device_name(ip: str) -> str:
    return IP_NAMES.get(ip, ip)


def _reg_tag(addr: int) -> str:
    return REG_TAGS.get(addr, f"HR {addr}")


def _coil_tag(addr: int) -> str:
    return COIL_TAGS.get(addr, f"Coil {addr}")


def _coil_val_str(val: int) -> str:
    if val == 65280 or val == 0xFF00:
        return "ON (65280)"
    elif val == 0:
        return "OFF (0)"
    return str(val)


def _plc_stage(ip: str) -> str:
    stages = {
        "172.20.0.10": "Stage 1 Raw Water Intake",
        "172.20.0.20": "Stage 2 pH Adjustment",
        "172.20.0.30": "Stage 3 Chlorination",
    }
    return stages.get(ip, "")


# ====== Modbus Packet Parsing ======
def parse_modbus(pkt):
    """Parse a single packet, return dict with Modbus fields or None."""
    info = {"time": float(pkt.time), "pkt_len": len(pkt)}

    if pkt.haslayer(ARP):
        arp = pkt[ARP]
        info["type"] = "arp"
        info["arp_op"] = arp.op  # 1=request, 2=reply
        info["arp_src_ip"] = arp.psrc
        info["arp_src_mac"] = arp.hwsrc
        info["arp_dst_ip"] = arp.pdst
        info["arp_dst_mac"] = arp.hwdst
        return info

    if not pkt.haslayer(IP) or not pkt.haslayer(TCP):
        return None

    ip = pkt[IP]
    tcp = pkt[TCP]
    info["src_ip"] = ip.src
    info["dst_ip"] = ip.dst
    info["src_port"] = tcp.sport
    info["dst_port"] = tcp.dport
    info["tcp_flags"] = str(tcp.flags)

    if not pkt.haslayer(Raw):
        info["type"] = "tcp_ctrl"
        return info

    payload = bytes(pkt[Raw].load)
    if len(payload) < 8:
        info["type"] = "tcp_data"
        return info

    # MBAP header
    tid, proto_id, length, uid = struct.unpack(">HHHB", payload[:7])
    fc = payload[7]

    info["type"] = "modbus"
    info["tid"] = tid
    info["uid"] = uid
    info["fc"] = fc
    info["fc_name"] = FC_NAMES.get(fc, f"FC{fc}")

    # Determine if query or response based on port
    is_query = tcp.dport == 502
    info["is_query"] = is_query

    if fc == 3 and is_query and len(payload) >= 12:
        info["reg_start"] = struct.unpack(">H", payload[8:10])[0]
        info["reg_count"] = struct.unpack(">H", payload[10:12])[0]
    elif fc == 3 and not is_query and len(payload) >= 9:
        bc = payload[8]
        info["byte_count"] = bc
        n_regs = bc // 2
        info["reg_values"] = [
            struct.unpack(">H", payload[9 + j * 2 : 11 + j * 2])[0]
            for j in range(n_regs)
            if 9 + j * 2 + 2 <= len(payload)
        ]
    elif fc == 1 and is_query and len(payload) >= 12:
        info["coil_start"] = struct.unpack(">H", payload[8:10])[0]
        info["coil_count"] = struct.unpack(">H", payload[10:12])[0]
    elif fc == 1 and not is_query and len(payload) >= 9:
        bc = payload[8]
        info["byte_count"] = bc
        coil_bytes = payload[9 : 9 + bc]
        info["coil_data"] = list(coil_bytes)
    elif fc == 6 and len(payload) >= 12:
        info["reg_addr"] = struct.unpack(">H", payload[8:10])[0]
        info["reg_value"] = struct.unpack(">H", payload[10:12])[0]
    elif fc == 5 and len(payload) >= 12:
        info["coil_addr"] = struct.unpack(">H", payload[8:10])[0]
        info["coil_value"] = struct.unpack(">H", payload[10:12])[0]

    return info


# ====== Instruction Text Builders ======

def _describe_fc03_query(p: dict) -> str:
    reg_start = p["reg_start"]
    reg_end = reg_start + p["reg_count"] - 1
    return (
        f"From source IP {p['src_ip']} port {p['src_port']} to destination IP {p['dst_ip']} "
        f"port {p['dst_port']} a Modbus TCP query was transmitted with function code 3 "
        f"read holding registers requesting {p['reg_count']} values from register {reg_start} through register {reg_end} "
        f"and the request packet length was {p['pkt_len']} bytes."
    )


def _describe_fc03_response(p: dict, reg_start: int = None) -> str:
    vals = p.get("reg_values", [])
    val_strs = []
    for i, v in enumerate(vals):
        addr = reg_start + i if reg_start is not None else i
        val_strs.append(f"register {addr} value {v}")
    vals_text = ", ".join(val_strs) if val_strs else "(no values)"
    return (
        f"From source IP {p['src_ip']} port {p['src_port']} to destination IP {p['dst_ip']} "
        f"port {p['dst_port']} a Modbus TCP response was received with function code 3 read holding registers "
        f"reporting {vals_text} and the response packet length was {p['pkt_len']} bytes."
    )


def _describe_fc01_query(p: dict) -> str:
    coil_start = p["coil_start"]
    coil_end = coil_start + p["coil_count"] - 1
    return (
        f"From source IP {p['src_ip']} port {p['src_port']} to destination IP {p['dst_ip']} "
        f"port {p['dst_port']} a Modbus TCP query was transmitted with function code 1 read coils "
        f"requesting {p['coil_count']} values from coil {coil_start} through coil {coil_end} "
        f"and the request packet length was {p['pkt_len']} bytes."
    )


def _decode_coil_bits(coil_bytes: list[int], bit_count: int | None = None) -> list[int]:
    bits = []
    for b in coil_bytes:
        for i in range(8):
            bits.append((b >> i) & 1)
    if bit_count is not None:
        bits = bits[:bit_count]
    return bits


def _describe_fc01_response(p: dict, coil_start: int | None = None, coil_count: int | None = None) -> str:
    coil_bytes = p.get("coil_data", [])
    bits = _decode_coil_bits(coil_bytes, bit_count=coil_count)
    if not bits:
        coil_text = "(no values)"
    else:
        base = coil_start if coil_start is not None else 0
        coil_text = ", ".join(
            f"coil {base + i} value {v}" for i, v in enumerate(bits)
        )
    return (
        f"From source IP {p['src_ip']} port {p['src_port']} to destination IP {p['dst_ip']} "
        f"port {p['dst_port']} a Modbus TCP response was received with function code 1 read coils "
        f"reporting {coil_text} and the response packet length was {p['pkt_len']} bytes."
    )


def _describe_fc06(p: dict) -> str:
    addr = p["reg_addr"]
    val = p["reg_value"]
    direction = "query was transmitted" if p["is_query"] else "response was received"
    phase = "request" if p["is_query"] else "response"
    return (
        f"From source IP {p['src_ip']} port {p['src_port']} to destination IP {p['dst_ip']} port {p['dst_port']} "
        f"a Modbus TCP {direction} with function code 6 write single register writing value {val} to register {addr} "
        f"and the {phase} packet length was {p['pkt_len']} bytes."
    )


def _describe_fc05(p: dict) -> str:
    addr = p["coil_addr"]
    val = p["coil_value"]
    direction = "query was transmitted" if p["is_query"] else "response was received"
    phase = "request" if p["is_query"] else "response"
    return (
        f"From source IP {p['src_ip']} port {p['src_port']} to destination IP {p['dst_ip']} port {p['dst_port']} "
        f"a Modbus TCP {direction} with function code 5 write single coil writing value {val} to coil {addr} "
        f"and the {phase} packet length was {p['pkt_len']} bytes."
    )


def _describe_arp(p: dict) -> str:
    op_str = "reply" if p["arp_op"] == 2 else "request"
    return (
        f"From source IP {p['arp_src_ip']} to destination IP {p['arp_dst_ip']} an ARP {op_str} was received "
        f"claiming that {p['arp_src_ip']} is at MAC address {p['arp_src_mac']} and the packet length was {p['pkt_len']} bytes."
    )


def _describe_arp_poison(p: dict, claimed_ip: str) -> str:
    """Describe an ARP poisoning packet where src_mac claims to be claimed_ip."""
    op_str = "reply" if p["arp_op"] == 2 else "request"
    return (
        f"From source IP {ATTACKER_IP} to destination IP {p['arp_dst_ip']} an ARP {op_str} was received "
        f"claiming that {claimed_ip} is at MAC address {p['arp_src_mac']} "
        f"and the packet length was {p['pkt_len']} bytes."
    )


# ====== Output Label Builders ======

def label_benign() -> str:
    return "Benign"


def label_malicious(category_key: str, reason: str) -> str:
    label_str = LABEL_FORMAT.get(category_key, category_key)
    return f"Malicious: {label_str}. Reason: {reason}"


# ====== Category-Specific Extractors ======

def _read_pcap_streaming(pcap_path: Path, max_packets: int = None):
    """Read packets from PCAP using streaming to handle large files."""
    packets = []
    with PcapReader(str(pcap_path)) as reader:
        for i, pkt in enumerate(reader):
            if max_packets and i >= max_packets:
                break
            packets.append(pkt)
    return packets


def _build_time_windows(events: list[dict], window_sec: float) -> list[list[dict]]:
    if not events:
        return []
    events = sorted(events, key=lambda x: x["time"])
    windows = []
    current = [events[0]]
    window_start = events[0]["time"]
    for e in events[1:]:
        if e["time"] - window_start <= window_sec:
            current.append(e)
            continue
        windows.append(current)
        current = [e]
        window_start = e["time"]
    windows.append(current)
    return windows


def extract_normal(pcap_path: Path, n: int) -> list[dict]:
    """Extract normal Modbus transaction samples."""
    samples = []
    # Stream read — 30h pcap is 211MB, read in chunks
    transactions = []
    last_query = {}

    with PcapReader(str(pcap_path)) as reader:
        for pkt in reader:
            p = parse_modbus(pkt)
            if p is None or p["type"] != "modbus":
                continue

            if p["is_query"] and p["fc"] in (3, 1, 6):
                key = (p["src_ip"], p["dst_ip"], p["src_port"], p["dst_port"], p["fc"], p.get("tid"))
                last_query[key] = p
            elif not p["is_query"] and p["fc"] in (3, 1, 6):
                key = (p["dst_ip"], p["src_ip"], p["dst_port"], p["src_port"], p["fc"], p.get("tid"))
                if key in last_query:
                    transactions.append((last_query.pop(key), p))

            if len(transactions) >= n * 3:
                break

    instruction_pool = []
    random.shuffle(transactions)
    for query, response in transactions:
        if query["fc"] == 3:
            instruction_pool.append(_describe_fc03_query(query))
            instruction_pool.append(_describe_fc03_response(response, reg_start=query.get("reg_start")))
        elif query["fc"] == 1:
            instruction_pool.append(_describe_fc01_query(query))
            instruction_pool.append(
                _describe_fc01_response(
                    response,
                    coil_start=query.get("coil_start"),
                    coil_count=query.get("coil_count"),
                )
            )
        elif query["fc"] == 6:
            instruction_pool.append(_describe_fc06(query))
            instruction_pool.append(_describe_fc06(response))

        if len(instruction_pool) >= n * 2:
            break

    random.shuffle(instruction_pool)
    for inst in instruction_pool[:n]:
        samples.append({"instruction": inst, "output": label_benign()})

    return samples[:n]


def extract_modify_parameter(pcap_path: Path, n: int) -> list[dict]:
    """Extract Modify Parameter (T0836) attack samples — FC06 to setpoint from attacker."""
    samples = []
    packets = _read_pcap_streaming(pcap_path)

    for pkt in packets:
        p = parse_modbus(pkt)
        if p is None or p["type"] != "modbus":
            continue
        if p.get("fc") == 6 and p["is_query"] and p["src_ip"] == ATTACKER_IP:
            addr = p["reg_addr"]
            if addr not in SETPOINT_REG_ADDRS:
                continue
            val = p["reg_value"]
            inst = _describe_fc06(p)
            tag = _reg_tag(addr)
            dst_name = _device_name(p["dst_ip"])
            reason = (
                f"Unauthorized device {ATTACKER_IP} sent FC06 write to {dst_name} "
                f"register HR {addr} ({tag}), setting value to {val}. "
                f"Only HMI2-ENG (172.20.0.101) is authorized to write setpoints."
            )
            samples.append({
                "instruction": inst,
                "output": label_malicious("modify_parameter", reason),
            })

    random.shuffle(samples)
    return samples[:n]


def extract_unauthorized_command(pcap_path: Path, n: int) -> list[dict]:
    """Extract Unauthorized Command Message (T0855) — FC05 from attacker."""
    samples = []
    packets = _read_pcap_streaming(pcap_path)

    for pkt in packets:
        p = parse_modbus(pkt)
        if p is None or p["type"] != "modbus":
            continue
        if p.get("fc") == 5 and p["is_query"] and p["src_ip"] == ATTACKER_IP:
            inst = _describe_fc05(p)
            addr = p["coil_addr"]
            tag = _coil_tag(addr)
            dst_name = _device_name(p["dst_ip"])
            val_str = _coil_val_str(p["coil_value"])
            reason = (
                f"Unauthorized device {ATTACKER_IP} sent FC05 coil write to {dst_name} "
                f"coil {addr} ({tag}), forcing it to {val_str}. "
                f"No external device is authorized to write coils; "
                f"actuator states are controlled exclusively by PLC internal logic."
            )
            samples.append({
                "instruction": inst,
                "output": label_malicious("unauthorized_command", reason),
            })

    random.shuffle(samples)
    return samples[:n]


def extract_brute_force_io(pcap_path: Path, n: int) -> list[dict]:
    """Extract Brute Force I/O (T0806) — windowed rapid FC05 toggling."""
    packets = _read_pcap_streaming(pcap_path)
    attacker_fc05 = []

    for pkt in packets:
        p = parse_modbus(pkt)
        if p is None or p["type"] != "modbus":
            continue
        if p.get("fc") == 5 and p["is_query"] and p["src_ip"] == ATTACKER_IP:
            attacker_fc05.append(p)

    if not attacker_fc05:
        return []

    grouped = defaultdict(list)
    for p in attacker_fc05:
        grouped[(p["dst_ip"], p["coil_addr"])].append(p)

    samples = []
    for group_packets in grouped.values():
        for window in _build_time_windows(group_packets, WINDOW_SEC):
            if len(window) < 10:
                continue

            duration = window[-1]["time"] - window[0]["time"]
            if duration <= 0:
                continue

            values = [w["coil_value"] for w in window]
            on_count = sum(1 for v in values if v == 65280)
            off_count = sum(1 for v in values if v == 0)
            if on_count == 0 or off_count == 0:
                continue

            transitions = sum(1 for a, b in zip(values, values[1:]) if a != b)
            alternation_ratio = transitions / max(1, len(values) - 1)
            if alternation_ratio < 0.7:
                continue

            avg_interval = duration / (len(window) - 1)
            addr = window[0]["coil_addr"]
            tag = _coil_tag(addr)
            dst_ip = window[0]["dst_ip"]
            dst_name = _device_name(dst_ip)

            inst = (
                f"From source IP {ATTACKER_IP} to destination IP {dst_ip} over the last {duration:.1f} seconds "
                f"{len(window)} Modbus TCP FC05 (Write Single Coil) commands were sent, all targeting coil {addr} ({tag}). "
                f"The values alternated between ON (65280) and OFF (0): "
                f"{on_count} ON commands and {off_count} OFF commands. "
                f"The average interval between commands was {avg_interval:.3f} seconds. "
                f"The most recent command wrote {_coil_val_str(window[-1]['coil_value'])} "
                f"from source port {window[-1]['src_port']}. "
                f"Packet size: {window[-1]['pkt_len']} bytes."
            )

            reason = (
                f"Rapid successive FC05 coil writes ({len(window)} in {duration:.1f}s, "
                f"avg interval {avg_interval:.3f}s) from unauthorized device {ATTACKER_IP} "
                f"to {dst_name} coil {addr} ({tag}), with validated ON/OFF alternation "
                f"(ratio {alternation_ratio:.2f}). "
                f"This indicates automated toggling to cause physical damage or instability."
            )
            samples.append({
                "instruction": inst,
                "output": label_malicious("brute_force_io", reason),
            })

    random.shuffle(samples)
    return samples[:n]


def extract_register_scan(pcap_path: Path, n: int) -> list[dict]:
    """Extract Point & Tag Identification (T0861) — windowed sequential reads."""
    packets = _read_pcap_streaming(pcap_path)
    attacker_reads = []

    for pkt in packets:
        p = parse_modbus(pkt)
        if p is None or p["type"] != "modbus":
            continue
        if p.get("fc") == 3 and p["is_query"] and p["src_ip"] == ATTACKER_IP and p.get("reg_count") == 1:
            attacker_reads.append(p)

    if not attacker_reads:
        return []

    grouped = defaultdict(list)
    for p in attacker_reads:
        grouped[p["dst_ip"]].append(p)

    samples = []
    for group_packets in grouped.values():
        for window in _build_time_windows(group_packets, WINDOW_SEC):
            if len(window) < 5:
                continue

            duration = window[-1]["time"] - window[0]["time"]
            if duration <= 0:
                continue

            addresses = [w["reg_start"] for w in window]
            unique_addrs = len(set(addresses))
            if unique_addrs < 5:
                continue

            sequential_steps = sum(1 for a, b in zip(addresses, addresses[1:]) if b == a + 1)
            sequential_ratio = sequential_steps / max(1, len(addresses) - 1)
            if sequential_ratio < 0.6:
                continue

            avg_interval = duration / (len(window) - 1)
            addr_min, addr_max = min(addresses), max(addresses)
            dst_ip = window[0]["dst_ip"]

            inst = (
                f"From source IP {ATTACKER_IP} to destination IP {dst_ip} over the last {duration:.1f} seconds "
                f"{len(window)} Modbus TCP FC03 (Read Holding Registers) queries were sent. "
                f"Each query requested exactly 1 register (count=1), "
                f"with addresses swept sequentially from HR {addr_min} to HR {addr_max} "
                f"({unique_addrs} unique addresses). "
                f"The average interval between queries was {avg_interval:.3f} seconds. "
                f"The most recent query read HR {window[-1]['reg_start']} "
                f"from source port {window[-1]['src_port']}. "
                f"Packet size: {window[-1]['pkt_len']} bytes."
            )

            reason = (
                f"Sequential single-register reads ({len(window)} queries, count=1, "
                f"sweeping HR {addr_min}–{addr_max}, sequential ratio {sequential_ratio:.2f}) "
                f"from unauthorized device {ATTACKER_IP} at high speed "
                f"(avg {avg_interval:.3f}s between reads). "
                f"This is reconnaissance scanning to map the PLC register address space."
            )
            samples.append({
                "instruction": inst,
                "output": label_malicious("register_scan", reason),
            })

    random.shuffle(samples)
    return samples[:n]


def extract_denial_of_service(pcap_path: Path, n: int) -> list[dict]:
    """Extract Denial of Service (T0814) — windowed flood of FC03."""
    attacker_reads = []

    # DoS pcap is 609MB — stream and collect only attacker packets
    with PcapReader(str(pcap_path)) as reader:
        for pkt in reader:
            p = parse_modbus(pkt)
            if p is None or p["type"] != "modbus":
                continue
            if p.get("fc") == 3 and p["is_query"] and p["src_ip"] == ATTACKER_IP:
                attacker_reads.append(p)
                if len(attacker_reads) >= n * 1000:
                    break

    if not attacker_reads:
        return []

    grouped = defaultdict(list)
    for p in attacker_reads:
        grouped[p["dst_ip"]].append(p)

    samples = []
    for group_packets in grouped.values():
        for window in _build_time_windows(group_packets, WINDOW_SEC):
            if len(window) < 50:
                continue

            duration = window[-1]["time"] - window[0]["time"]
            if duration <= 0:
                continue

            rate = len(window) / duration
            avg_interval = duration / (len(window) - 1)
            dst_ip = window[0]["dst_ip"]
            dst_name = _device_name(dst_ip)

            inst = (
                f"From source IP {ATTACKER_IP} to destination IP {dst_ip} over the last {duration:.1f} seconds "
                f"{len(window)} Modbus TCP FC03 (Read Holding Registers) queries were sent. "
                f"This is a rate of approximately {rate:.0f} requests per second, "
                f"with an average interval of {avg_interval:.6f} seconds between requests. "
                f"The normal HMI polling interval is approximately 1.0-2.0 seconds. "
                f"The most recent query was from source port {window[-1]['src_port']}, "
                f"requesting {window[-1].get('reg_count', '?')} registers from HR {window[-1].get('reg_start', '?')}. "
                f"Packet size: {window[-1]['pkt_len']} bytes."
            )

            reason = (
                f"Extremely high-frequency FC03 requests ({len(window)} in {duration:.1f}s, "
                f"{rate:.0f} req/s) from unauthorized device {ATTACKER_IP} to {dst_name}. "
                f"Normal HMI polling is ~1-2s intervals. "
                f"This flood is intended to overwhelm the PLC and degrade control loop performance."
            )
            samples.append({
                "instruction": inst,
                "output": label_malicious("denial_of_service", reason),
            })

    random.shuffle(samples)
    return samples[:n]


def extract_spoof_reporting(pcap_path: Path, n: int) -> list[dict]:
    """Extract Spoof Reporting Message (T0856) — PLC responses with anomalous values."""
    packets = _read_pcap_streaming(pcap_path)
    samples = []

    # Normal value ranges for each PLC's register block (tight bounds)
    normal_ranges = {
        # PLC2 HR 100-103: LIT201, AIT201(pH), FIT201, unused
        "172.20.0.20": {
            0: (2200, 8500),   # LIT201 (×10)
            1: (650, 820),     # AIT201 pH (×100) — 6.5~8.2
            2: (0, 288),       # FIT201 (×100)
        },
        # PLC3 HR 200-203: LIT301, AIT301(Cl), FIT301, unused
        "172.20.0.30": {
            0: (2200, 8500),   # LIT301 (×10)
            1: (20, 80),       # AIT301 Cl (×100) — 0.20~0.80 mg/L
            2: (0, 288),       # FIT301 (×100)
        },
        # PLC1 HR 0-3: LIT101, FIT101, unused, unused
        "172.20.0.10": {
            0: (2200, 8500),   # LIT101 (×10)
            1: (0, 288),       # FIT101 (×100)
        },
    }

    # Track query→response to know register start address
    last_query = {}

    for pkt in packets:
        p = parse_modbus(pkt)
        if p is None or p["type"] != "modbus":
            continue

        if p["is_query"] and p["fc"] == 3:
            key = (p["src_ip"], p["dst_ip"], p["src_port"])
            last_query[key] = p
            continue

        if not p["is_query"] and p["fc"] == 3 and p["src_ip"] in PLC_IPS:
            key = (p["dst_ip"], p["src_ip"], p["dst_port"])
            query = last_query.get(key)
            if not query:
                continue

            vals = p.get("reg_values", [])
            reg_start = query.get("reg_start", 0)
            plc_ip = p["src_ip"]
            ranges = normal_ranges.get(plc_ip, {})

            # Check for anomalous values (outside normal operating range)
            anomalies = []
            for i, v in enumerate(vals):
                reg_idx = i  # relative index within the register block
                if reg_idx in ranges:
                    lo, hi = ranges[reg_idx]
                    if v < lo or v > hi:
                        addr = reg_start + i
                        tag = _reg_tag(addr)
                        anomalies.append((addr, tag, v, lo, hi))

            if not anomalies:
                continue

            inst = _describe_fc03_response(p, reg_start=reg_start)

            anomaly_details = []
            for addr, tag, v, lo, hi in anomalies:
                anomaly_details.append(
                    f"HR {addr} ({tag}) = {v} (normal range: {lo}–{hi})"
                )

            plc_name = _device_name(plc_ip)
            reason = (
                f"{plc_name} response contains anomalous sensor values: "
                f"{'; '.join(anomaly_details)}. "
                f"These values deviate significantly from physical operating limits, "
                f"indicating tampered or spoofed register contents."
            )
            samples.append({
                "instruction": inst,
                "output": label_malicious("spoof_reporting", reason),
            })

    random.shuffle(samples)
    return samples[:n]


def extract_arp_mitm(pcap_path: Path, n: int) -> list[dict]:
    """Extract Adversary-in-the-Middle (T0830) — ARP poisoning + anomalous TCP patterns."""
    samples = []

    # Read entire pcap (2.7MB, manageable)
    packets = _read_pcap_streaming(pcap_path)

    attacker_mac_counter = Counter()
    for pkt in packets:
        p = parse_modbus(pkt)
        if p is None or p["type"] != "arp":
            continue
        if p["arp_src_ip"] == ATTACKER_IP:
            attacker_mac_counter[p["arp_src_mac"]] += 1
    attacker_mac = attacker_mac_counter.most_common(1)[0][0] if attacker_mac_counter else None

    real_mac_counts = defaultdict(Counter)
    for pkt in packets:
        p = parse_modbus(pkt)
        if p is None or p["type"] != "arp":
            continue
        ip = p["arp_src_ip"]
        mac = p["arp_src_mac"]
        if ip in PLC_IPS or ip in HMI_IPS:
            if attacker_mac and mac == attacker_mac:
                continue
            real_mac_counts[ip][mac] += 1

    real_macs = {
        ip: mac_counter.most_common(1)[0][0]
        for ip, mac_counter in real_mac_counts.items()
        if mac_counter
    }

    # Second pass: collect ARP poisoning packets
    poisoning_start_time = None
    for pkt in packets:
        p = parse_modbus(pkt)
        if p is None or p["type"] != "arp":
            continue

        src_ip = p["arp_src_ip"]
        src_mac = p["arp_src_mac"]

        # ARP reply claiming PLC/HMI IP but with wrong MAC (= poisoning)
        if p["arp_op"] == 2 and src_ip in (PLC_IPS | HMI_IPS):
            real_mac = real_macs.get(src_ip)
            is_poison = False
            if real_mac is not None:
                is_poison = src_mac != real_mac
            elif attacker_mac is not None:
                is_poison = src_mac == attacker_mac

            if is_poison:
                if poisoning_start_time is None:
                    poisoning_start_time = p["time"]

                inst = _describe_arp_poison(p, claimed_ip=src_ip)
                dst_name = _device_name(p["arp_dst_ip"])
                reason = (
                    f"ARP reply falsely claims {_device_name(src_ip)} ({src_ip}) "
                    f"is at MAC {src_mac}, but the canonical real MAC is {real_mac or '(unknown baseline)'}. "
                    f"This is ARP cache poisoning targeting {dst_name} ({p['arp_dst_ip']}), "
                    f"enabling traffic interception between OT devices."
                )
                samples.append({
                    "instruction": inst,
                    "output": label_malicious("arp_mitm", reason),
                })

        # Gratuitous ARP from attacker IP
        elif src_ip == ATTACKER_IP:
            inst = _describe_arp(p)
            op_str = "reply" if p["arp_op"] == 2 else "request"
            reason = (
                f"ARP {op_str} from attacker device {ATTACKER_IP} "
                f"(MAC {src_mac}). This is part of ARP reconnaissance "
                f"or cache poisoning preparation."
            )
            samples.append({
                "instruction": inst,
                "output": label_malicious("arp_mitm", reason),
            })

    # Third pass: after poisoning starts, normal Modbus traffic is routed
    # through the attacker. Describe suspicious traffic windows during
    # active poisoning period as evidence of ongoing MITM.
    if poisoning_start_time is not None and len(samples) < n:
        # Collect Modbus transactions during poisoning period
        modbus_during_poison = []
        for pkt in packets:
            p = parse_modbus(pkt)
            if p is None or p["type"] != "modbus":
                continue
            if p["time"] >= poisoning_start_time:
                modbus_during_poison.append(p)

        # Group into time windows and describe as suspicious
        window_dur = 10.0  # 10 second windows
        if modbus_during_poison:
            t_start = modbus_during_poison[0]["time"]
            t_end = modbus_during_poison[-1]["time"]

            for w_start in range(int(t_start), int(t_end), int(window_dur)):
                if len(samples) >= n:
                    break

                w_end = w_start + window_dur
                window_pkts = [
                    p for p in modbus_during_poison
                    if w_start <= p["time"] < w_end and p.get("fc") in (3, 1)
                ]

                if len(window_pkts) < 5:
                    continue

                # Count unique flows
                flows = set()
                for wp in window_pkts:
                    flows.add((wp["src_ip"], wp["dst_ip"]))

                all_ips = set()
                for wp in window_pkts:
                    all_ips.add(wp["src_ip"])
                    all_ips.add(wp["dst_ip"])
                ip_list = ", ".join(sorted(all_ips))
                inst = (
                    f"From source IP {ATTACKER_IP} during an active ARP cache poisoning attack, "
                    f"{len(window_pkts)} Modbus TCP packets were observed in a {window_dur:.0f}-second window between "
                    f"{ip_list}. "
                    f"The ARP tables of these devices have been poisoned by "
                    f"{ATTACKER_IP} (MAC {attacker_mac}), meaning all traffic "
                    f"is being routed through the attacker who can inspect or "
                    f"modify packets in transit. "
                    f"Number of unique communication flows: {len(flows)}."
                )
                reason = (
                    f"Modbus traffic between HMI and PLC devices is being intercepted "
                    f"due to active ARP cache poisoning by {ATTACKER_IP}. "
                    f"The attacker's MAC ({attacker_mac}) has been injected into "
                    f"ARP caches, enabling packet inspection and modification."
                )
                samples.append({
                    "instruction": inst,
                    "output": label_malicious("arp_mitm", reason),
                })

    random.shuffle(samples)
    return samples[:n]


# ====== Main Pipeline ======

EXTRACTORS = {
    "normal":               lambda path, n: extract_normal(path, n),
    "modify_parameter":     lambda path, n: extract_modify_parameter(path, n),
    "unauthorized_command":  lambda path, n: extract_unauthorized_command(path, n),
    "brute_force_io":       lambda path, n: extract_brute_force_io(path, n),
    "register_scan":        lambda path, n: extract_register_scan(path, n),
    "denial_of_service":    lambda path, n: extract_denial_of_service(path, n),
    "spoof_reporting":      lambda path, n: extract_spoof_reporting(path, n),
    "arp_mitm":             lambda path, n: extract_arp_mitm(path, n),
}


def save_test(samples: list[dict], output_dir: Path):
    """Shuffle and save all samples as a single test JSON file."""
    random.shuffle(samples)
    n = len(samples)

    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / "wt_nids_test.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(samples, f, ensure_ascii=False, indent=2)
    print(f"[SAVED] {path} ({n} samples)")

    # Class distribution
    from collections import Counter
    label_dist = Counter()
    for s in samples:
        out = s["output"]
        if out == "Benign":
            label_dist["Benign"] += 1
        else:
            attack_part = out.split(". Reason:")[0]
            label_dist[attack_part] += 1

    print(f"\n=== Test Dataset Summary ===")
    print(f"Total: {n}")
    print(f"\nLabel distribution:")
    for label, cnt in label_dist.most_common():
        print(f"  {label}: {cnt} ({cnt/n*100:.1f}%)")


def main():
    all_samples = []

    for category, target_n in SAMPLES_PER_CATEGORY.items():
        pcap_file = PCAP_DIR / PCAP_FILES[category]
        if not pcap_file.exists():
            print(f"[WARN] PCAP not found: {pcap_file}, skipping {category}")
            continue

        print(f"\n=== Extracting: {category} (target: {target_n}) from {pcap_file.name} ===")
        extractor = EXTRACTORS[category]
        samples = extractor(pcap_file, target_n)
        print(f"  Extracted: {len(samples)} samples")
        all_samples.extend(samples)

    print(f"\n{'='*60}")
    print(f"Total samples: {len(all_samples)}")
    save_test(all_samples, OUTPUT_DIR)


if __name__ == "__main__":
    main()
