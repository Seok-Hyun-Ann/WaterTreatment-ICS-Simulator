"""
WT-NIDS Canonical Attack Label Registry
========================================
Single source of truth for attack type names, T-codes, and aliases.
Used by both the data generator (generate_wt_nids_data.py) and
the LLM training/evaluation code (LLM 학습 코드.py).
"""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class AttackLabel:
    canonical: str          # MITRE ATT&CK for ICS official name
    tcode: str              # e.g. "T0836"
    category_key: str       # internal key used in SAMPLES_PER_CATEGORY / CATEGORY_PROMPTS
    aliases: tuple = field(default_factory=tuple)


ATTACK_LABELS: tuple[AttackLabel, ...] = (
    AttackLabel(
        canonical="Modify Parameter",
        tcode="T0836",
        category_key="modify_parameter",
        aliases=(
            "modify parameter", "parameter modification", "setpoint tampering",
            "parameter change", "change parameter", "setpoint change",
            "modify setpoint", "parameter modify",
        ),
    ),
    AttackLabel(
        canonical="Unauthorized Command Message",
        tcode="T0855",
        category_key="unauthorized_command",
        aliases=(
            "unauthorized command message", "unauthorized command",
            "unauthorised command", "unauthorized write",
            "unauthorized coil write", "illegal command",
        ),
    ),
    AttackLabel(
        canonical="Brute Force I/O",
        tcode="T0806",
        category_key="brute_force_io",
        aliases=(
            "brute force i/o", "brute force io", "brute force",
            "rapid toggling", "coil toggling", "io brute force",
            "rapid coil write",
        ),
    ),
    AttackLabel(
        canonical="Point & Tag Identification",
        tcode="T0861",
        category_key="register_scan",
        aliases=(
            "point & tag identification", "point and tag identification",
            "tag identification", "register scan", "register scanning",
            "register enumeration", "address scanning",
            "reconnaissance", "modbus scanning", "register discovery",
        ),
    ),
    AttackLabel(
        canonical="Denial of Service",
        tcode="T0814",
        category_key="denial_of_service",
        aliases=(
            "denial of service", "dos", "dos flood", "flooding",
            "request flooding", "service disruption", "modbus flood",
        ),
    ),
    AttackLabel(
        canonical="Spoof Reporting Message",
        tcode="T0856",
        category_key="spoof_reporting",
        aliases=(
            "spoof reporting message", "spoofed reporting",
            "sensor spoofing", "report spoof", "falsified reporting",
            "spoofed data", "manipulated values", "fake reporting",
        ),
    ),
    AttackLabel(
        canonical="Adversary-in-the-Middle",
        tcode="T0830",
        category_key="arp_mitm",
        aliases=(
            "adversary-in-the-middle", "adversary in the middle",
            "aitm", "man in the middle", "mitm",
            "arp spoofing", "arp poisoning", "arp cache poisoning",
        ),
    ),
)

# --- Derived lookup structures (auto-built from ATTACK_LABELS) ---

# Canonical names list (for sklearn label ordering)
ATTACK_TYPES: list[str] = [a.canonical.lower() for a in ATTACK_LABELS]

# T-code → canonical (lowercase)
TCODE_MAP: dict[str, str] = {a.tcode.lower(): a.canonical.lower() for a in ATTACK_LABELS}

# Alias → canonical (lowercase)
SYN_MAP: dict[str, list[str]] = {
    a.canonical.lower(): list(a.aliases) for a in ATTACK_LABELS
}

# category_key → "Canonical (T-code)" for generation label
LABEL_FORMAT: dict[str, str] = {
    a.category_key: f"{a.canonical} ({a.tcode})" for a in ATTACK_LABELS
}

# category_key → canonical (lowercase) for evaluation
KEY_TO_CANONICAL: dict[str, str] = {
    a.category_key: a.canonical.lower() for a in ATTACK_LABELS
}
