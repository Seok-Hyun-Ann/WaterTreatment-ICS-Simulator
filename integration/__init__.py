"""Integration layer — bridges between the new sim core and the legacy
Docker / Modbus / Redis infrastructure (``wt-nids-simulator``).

Lightweight integration:
  * ``physics_v2`` is a drop-in replacement for the legacy physics
    container. It runs WTNIDSRuntime and writes the same Redis hashes the
    legacy stack expects, so the legacy plc / hmi / attacker / capture
    containers continue to work unchanged.
"""
