"""Static architecture diagrams for the WT-NIDS simulator.

Generates three PNG files suitable for paper / slide insertion:
    - dashboard_network.png      (left panel: network topology)
    - dashboard_pid.png          (right panel: 3-stage P&ID)
    - dashboard_overview.png     (both side-by-side, single slide)

These diagrams show the *architecture* (no live data); they pair with the
live dashboard for runtime visualization.

Run from project root (wt-nids-simulator) or with PYTHONPATH including src:

    python -m src.dashboard.render_static_diagram --out output/diagrams

No Redis or Docker required.
"""
from __future__ import annotations

import argparse
from pathlib import Path

import matplotlib as mpl
import matplotlib.patches as mpatches
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, Rectangle, Circle, FancyArrowPatch


# Try a Korean-friendly font when available; fall back silently otherwise.
for cand in ("Malgun Gothic", "AppleGothic", "NanumGothic", "Noto Sans CJK KR"):
    try:
        mpl.rcParams["font.family"] = cand
        break
    except Exception:
        continue
mpl.rcParams["axes.unicode_minus"] = False

DARK = {
    "bg": "#0b1220", "panel": "#131e36", "panel2": "#18253f",
    "line": "#243454", "text": "#e8eefc", "dim": "#94a3b8",
    "ok": "#22c55e", "warn": "#f59e0b", "bad": "#ef4444",
    "accent": "#38bdf8", "plc": "#2563eb", "hmi": "#0891b2",
    "redis": "#7c3aed", "attacker": "#dc2626", "purple": "#a855f7",
    "amber": "#fbbf24",
}


def _box(ax, x, y, w, h, fill, edge, label, sub=None, label_color=None, lw=1.6):
    label_color = label_color or DARK["text"]
    box = FancyBboxPatch(
        (x, y), w, h, boxstyle="round,pad=0.02,rounding_size=4",
        linewidth=lw, edgecolor=edge, facecolor=fill,
    )
    ax.add_patch(box)
    if sub:
        # Multi-line sub: support \n
        sub_lines = sub.split("\n")
        ax.text(x + w/2, y + h*0.72, label, ha="center", va="center",
                fontsize=10, fontweight="bold", color=label_color)
        line_y = y + h*0.45
        for line in sub_lines:
            ax.text(x + w/2, line_y, line, ha="center", va="center",
                    fontsize=8.5, color=DARK["dim"])
            line_y -= 12
    else:
        ax.text(x + w/2, y + h/2, label, ha="center", va="center",
                fontsize=10, fontweight="bold", color=label_color)


def _bus(ax, x, y, w, h, fill, label, label_above=False):
    ax.add_patch(Rectangle((x, y), w, h, facecolor=fill, edgecolor=DARK["line"], lw=1))
    if not label:
        return
    if label_above:
        ax.text(x + 4, y + h + 4, label, va="bottom", ha="left",
                fontsize=10, color=DARK["dim"], fontweight="600")
    else:
        ax.text(x + 8, y + h/2, label, va="center", ha="left",
                fontsize=10, color=DARK["dim"], fontweight="600")


def _line(ax, x1, y1, x2, y2, color=None, lw=1.5, dashed=False):
    color = color or "#4b6691"
    ls = (0, (5, 3)) if dashed else "-"
    ax.plot([x1, x2], [y1, y2], color=color, linewidth=lw, linestyle=ls, solid_capstyle="round")


def _arrow(ax, x1, y1, x2, y2, color="#6b7c97", lw=2.0, mut=10):
    arr = FancyArrowPatch((x1, y1), (x2, y2), arrowstyle="-|>", mutation_scale=mut,
                          linewidth=lw, color=color)
    ax.add_patch(arr)


def _capture(ax, x, y):
    ax.add_patch(Circle((x, y), 8, facecolor=DARK["warn"], edgecolor="#b25e00", lw=1, zorder=5))
    ax.text(x, y, "P", ha="center", va="center", fontsize=8.5,
            color="#1a1a1a", fontweight="bold", zorder=6)


def _setup(ax, w, h, title=None):
    ax.set_xlim(0, w)
    ax.set_ylim(0, h)
    ax.set_aspect("equal")
    ax.set_facecolor(DARK["panel"])
    ax.axis("off")
    if title:
        ax.set_title(title, fontsize=13, color=DARK["text"], fontweight="bold", pad=8, loc="left")


# ----- Network topology ----------------------------------------------------
def draw_network(ax):
    _setup(ax, 600, 720, "Network Topology — OT 172.20.0.0/24 + internal control plane")

    # Internal bus (top) — boxes flank the bus, label placed in central empty zone
    _bus(ax, 40, 624, 520, 56, "#1a233a", "")
    ax.text(265, 652, "internal (control plane)", ha="center", va="center",
            color=DARK["dim"], fontsize=10, fontweight="600")
    _box(ax, 60,  636, 90, 32, (0.13, 0.77, 0.36, 0.18), DARK["ok"], "physics")
    _box(ax, 450, 636, 100, 32, (0.49, 0.23, 0.93, 0.22), DARK["redis"], "shared-state")

    # OT bus (middle) — label centered above the rect to avoid overlap with vertical wires
    _bus(ax, 40, 344, 520, 56, "#1f2a48", "")
    ax.text(40, 408, "OT 172.20.0.0/24", ha="left", va="bottom",
            color=DARK["dim"], fontsize=10, fontweight="600")

    # HMI / Attacker row (above OT bus)
    HMI_FILL = (0.03, 0.57, 0.70, 0.18)
    PLC_FILL = (0.15, 0.39, 0.92, 0.18)
    ATK_FILL = (0.86, 0.15, 0.15, 0.20)
    _box(ax, 70, 460, 160, 80, HMI_FILL, DARK["hmi"], "HMI-OPS",
         sub="172.20.0.100  ·  poll 1.0s")
    _box(ax, 240, 460, 160, 80, HMI_FILL, DARK["hmi"], "HMI-ENG",
         sub="172.20.0.101  ·  poll 2.0s · sp write")
    _box(ax, 410, 460, 150, 80, ATK_FILL, DARK["attacker"], "ATTACKER",
         sub="172.20.0.200  ·  profile: attack")

    # PLC row (below OT bus)
    _box(ax, 70,  180, 140, 100, PLC_FILL, DARK["plc"], "PLC-1 (Stage 1)",
         sub="172.20.0.10:502\nLIT101 / FIT101\nMV101 / P101")
    _box(ax, 230, 180, 140, 100, PLC_FILL, DARK["plc"], "PLC-2 (Stage 2)",
         sub="172.20.0.20:502\nLIT201 / AIT201 / FIT201\nMV201 / P201")
    _box(ax, 390, 180, 170, 100, PLC_FILL, DARK["plc"], "PLC-3 (Stage 3)",
         sub="172.20.0.30:502\nLIT301 / AIT301 / FIT301\nP301 / MV301 / MV302")

    # Wires: HMI/Attacker → OT bus
    for x_top in (150, 320, 485):
        _line(ax, x_top, 460, x_top, 400)
    # Wires: PLC → OT bus
    for x_top in (140, 300, 475):
        _line(ax, x_top, 280, x_top, 344)
    # physics & shared-state sit directly on the internal bus.
    # PLCs are dual-homed (internal + ot_network) — captured by the layout itself.

    # PCAP capture points on HMI ↔ OT links
    _capture(ax, 155, 430)
    _capture(ax, 325, 430)

    # Modbus arrows (representative): HMI-OPS polls all 3 PLCs
    _arrow(ax, 150, 460, 140, 280, color="#67e8f9", lw=1.5, mut=8)
    _arrow(ax, 150, 460, 300, 280, color="#67e8f9", lw=1.2, mut=8)
    _arrow(ax, 150, 460, 475, 280, color="#67e8f9", lw=1.2, mut=8)
    # HMI-ENG polls PLC-2/3 + setpoint write
    _arrow(ax, 320, 460, 300, 280, color="#5eead4", lw=1.5, mut=8)
    _arrow(ax, 320, 460, 475, 280, color="#5eead4", lw=1.5, mut=8)
    # Attacker → PLC-2 (representative attack path)
    _arrow(ax, 485, 460, 300, 280, color=DARK["bad"], lw=2.2, mut=12)

    # Legend
    _bus(ax, 40, 60, 520, 80, DARK["panel2"], "")
    ax.text(54, 124, "Legend", color=DARK["dim"], fontsize=10, fontweight="600")
    items = [
        ((0.15, 0.39, 0.92, 0.5), DARK["plc"], "PLC", 54),
        ((0.03, 0.57, 0.70, 0.5), DARK["hmi"], "HMI", 130),
        ((0.86, 0.15, 0.15, 0.5), DARK["attacker"], "Attacker", 200),
        ((0.49, 0.23, 0.93, 0.5), DARK["redis"], "Redis", 300),
    ]
    for fill, edge, name, x in items:
        ax.add_patch(Rectangle((x, 100), 14, 14, facecolor=fill, edgecolor=edge, lw=1))
        ax.text(x + 22, 107, name, color=DARK["text"], fontsize=10, va="center")
    _capture(ax, 380, 107)
    ax.text(396, 107, "PCAP point", color=DARK["text"], fontsize=10, va="center")
    ax.add_patch(FancyArrowPatch((54, 76), (94, 76), arrowstyle="-|>", color="#67e8f9",
                                  mutation_scale=10, lw=1.5))
    ax.text(102, 76, "HMI-OPS Modbus poll", color=DARK["text"], fontsize=9.5, va="center")
    ax.add_patch(FancyArrowPatch((230, 76), (270, 76), arrowstyle="-|>", color="#5eead4",
                                  mutation_scale=10, lw=1.5))
    ax.text(278, 76, "HMI-ENG Modbus poll/write", color=DARK["text"], fontsize=9.5, va="center")
    ax.add_patch(FancyArrowPatch((430, 76), (470, 76), arrowstyle="-|>", color=DARK["bad"],
                                  mutation_scale=10, lw=2))
    ax.text(478, 76, "Attack flow", color=DARK["text"], fontsize=9.5, va="center")


# ----- 3-stage P&ID --------------------------------------------------------
def _tank(ax, x, y, w, h, fill_pct, label, cap_label):
    ax.add_patch(Rectangle((x, y), w, h, facecolor=(0.06, 0.09, 0.16, 0.55),
                           edgecolor=DARK["dim"], lw=1.5))
    fh = max(0.0, min(1.0, fill_pct)) * h
    ax.add_patch(Rectangle((x + 2, y), w - 4, fh,
                           facecolor=(0.22, 0.74, 0.96, 0.55), edgecolor="none"))
    ax.text(x + w/2, y + h + 12, label, ha="center", color=DARK["text"],
            fontsize=11, fontweight="bold")
    ax.text(x + w/2, y - 12, cap_label, ha="center", color=DARK["dim"], fontsize=9)


def _valve(ax, x, y, label, on=False, dosing=False, attacked=False):
    if attacked:
        fill, edge, lw, ls = (0.94, 0.27, 0.27, 0.55), DARK["bad"], 2.0, "-"
    elif on:
        fill, edge, lw, ls = (0.13, 0.77, 0.36, 0.45), DARK["ok"], 1.6, "-"
    else:
        fill, edge, lw, ls = (0.58, 0.64, 0.72, 0.18), DARK["dim"], 1.4, "-"
    rect = Rectangle((x, y), 36, 22, facecolor=fill, edgecolor=edge, lw=lw, linestyle=ls)
    if dosing:
        rect.set_linestyle((0, (3, 2)))
    ax.add_patch(rect)
    ax.text(x + 18, y + 11, label, ha="center", va="center",
            fontsize=8.5, color=DARK["text"], fontweight="600")


def _pump(ax, cx, cy, label, on=False, attacked=False):
    if attacked:
        fill, edge, lw = (0.94, 0.27, 0.27, 0.55), DARK["bad"], 2.0
    elif on:
        fill, edge, lw = (0.13, 0.77, 0.36, 0.45), DARK["ok"], 1.6
    else:
        fill, edge, lw = (0.58, 0.64, 0.72, 0.18), DARK["dim"], 1.4
    ax.add_patch(Circle((cx, cy), 14, facecolor=fill, edgecolor=edge, lw=lw))
    ax.text(cx, cy, label, ha="center", va="center", fontsize=8.5,
            color=DARK["text"], fontweight="600")


def _pipe(ax, x1, y1, x2, y2, flowing=False):
    color = DARK["accent"] if flowing else "#6b7c97"
    ax.plot([x1, x2], [y1, y2], color=color, lw=4, solid_capstyle="round")


def _sensor_pod(ax, x, y, w, h, items):
    ax.add_patch(Rectangle((x, y), w, h, facecolor=(0.06, 0.09, 0.16, 0.6),
                           edgecolor=DARK["line"], lw=1))
    line_h = h / max(len(items), 1)
    for i, (tag, val) in enumerate(items):
        ty = y + h - (i + 0.5) * line_h
        ax.text(x + 10, ty, tag, color=DARK["dim"], fontsize=10, fontweight="600",
                va="center", ha="left")
        ax.text(x + w - 10, ty, val, color=DARK["text"], fontsize=10, fontweight="700",
                va="center", ha="right", family="Consolas")


def draw_pid(ax):
    _setup(ax, 800, 720, "P&ID — 3-Stage Water Treatment Process")

    # Stage banners (top)
    ax.add_patch(Rectangle((20,  666), 240, 34, facecolor=(0.22, 0.74, 0.96, 0.18),
                           edgecolor=DARK["line"], lw=1))
    ax.text(140, 683, "Stage 1 · Intake / Storage", ha="center", va="center",
            fontsize=11.5, fontweight="bold", color=DARK["text"])
    ax.add_patch(Rectangle((280, 666), 240, 34, facecolor=(0.66, 0.33, 0.97, 0.18),
                           edgecolor=DARK["line"], lw=1))
    ax.text(400, 683, "Stage 2 · pH Neutralization", ha="center", va="center",
            fontsize=11.5, fontweight="bold", color=DARK["text"])
    ax.add_patch(Rectangle((540, 666), 240, 34, facecolor=(0.98, 0.75, 0.14, 0.18),
                           edgecolor=DARK["line"], lw=1))
    ax.text(660, 683, "Stage 3 · Cl₂ Disinfect / Outlet", ha="center", va="center",
            fontsize=11.5, fontweight="bold", color=DARK["text"])

    # ---- Stage 1 ----
    # Source
    ax.add_patch(Rectangle((60, 600), 40, 20, facecolor=(0.22, 0.74, 0.96, 0.35),
                           edgecolor=DARK["accent"], lw=1.4))
    ax.text(80, 580, "Source", ha="center", color=DARK["dim"], fontsize=9)
    _valve(ax, 125, 600, "MV101", on=True)
    _pipe(ax, 100, 610, 200, 610, flowing=True)
    _tank(ax, 170, 380, 80, 200, fill_pct=0.55, label="T-101", cap_label="cap 1.0 m")
    _sensor_pod(ax, 60, 460, 100, 60, [("LIT101", "528 mm"), ("FIT101", "2.88")])
    _pipe(ax, 210, 380, 210, 360, flowing=True)
    _pump(ax, 212, 360, "P101", on=True)
    _pipe(ax, 226, 360, 290, 360, flowing=True)

    # ---- Stage 2 ----
    _tank(ax, 360, 380, 80, 200, fill_pct=0.45, label="T-201", cap_label="cap 1.0 m")
    _valve(ax, 320, 540, "MV201", on=False, dosing=True)
    ax.text(310, 555, "pH dose", color=DARK["dim"], fontsize=9.5)
    _pipe(ax, 338, 540, 338, 510)
    _pipe(ax, 338, 510, 360, 510)
    _sensor_pod(ax, 450, 420, 100, 90, [
        ("LIT201", "452 mm"), ("AIT201", "7.04 pH"), ("FIT201", "2.51")
    ])
    _pipe(ax, 400, 380, 400, 360, flowing=True)
    _pump(ax, 402, 360, "P201", on=True)
    _pipe(ax, 416, 360, 540, 360, flowing=True)

    # ---- Stage 3 ----
    _tank(ax, 600, 380, 90, 220, fill_pct=0.62, label="T-301", cap_label="cap 1.2 m")
    _valve(ax, 560, 540, "MV302", on=True, dosing=True, attacked=True)
    ax.text(548, 555, "Cl₂ dose", color=DARK["dim"], fontsize=9.5)
    _pipe(ax, 578, 540, 578, 510)
    _pipe(ax, 578, 510, 600, 510)
    _sensor_pod(ax, 700, 420, 100, 90, [
        ("LIT301", "742 mm"), ("AIT301", "0.51 mg/L"), ("FIT301", "2.74")
    ])
    _pipe(ax, 645, 380, 645, 340)
    _pump(ax, 647, 340, "P301", on=True)
    _pipe(ax, 661, 340, 720, 340, flowing=True)
    _valve(ax, 720, 328, "MV301", on=True)
    _pipe(ax, 756, 340, 776, 340, flowing=True)
    ax.add_patch(Rectangle((776, 332), 16, 16, facecolor=(0.13, 0.77, 0.36, 0.35),
                           edgecolor=DARK["ok"], lw=1.4))
    ax.text(784, 318, "Outlet", ha="center", color=DARK["dim"], fontsize=9)

    # Annotation: highlight the active attacked actuator (example: MV302)
    ax.annotate("attack: mv302_stuck_on\n(Modbus FC05 write)",
                xy=(560 + 18, 540 + 11), xytext=(380, 250),
                color=DARK["bad"], fontsize=10, fontweight="bold",
                arrowprops=dict(arrowstyle="->", color=DARK["bad"], lw=1.5))

    # Legend
    _bus(ax, 20, 60, 760, 80, DARK["panel2"], "")
    ax.text(34, 124, "Legend", color=DARK["dim"], fontsize=10, fontweight="600")
    # tank fill swatch
    ax.add_patch(Rectangle((34, 96), 14, 14, facecolor=(0.22, 0.74, 0.96, 0.55),
                           edgecolor=DARK["dim"], lw=1))
    ax.text(56, 103, "tank water level", color=DARK["text"], fontsize=10, va="center")
    # pump/valve states
    _pump(ax, 200, 103, "ON", on=True)
    ax.text(220, 103, "actuator ON", color=DARK["text"], fontsize=10, va="center")
    _pump(ax, 320, 103, "OFF", on=False)
    ax.text(342, 103, "actuator OFF", color=DARK["text"], fontsize=10, va="center")
    _pump(ax, 450, 103, "ATK", attacked=True)
    ax.text(472, 103, "under attack", color=DARK["bad"], fontsize=10, va="center", fontweight="bold")
    # flow vs no-flow pipe
    ax.plot([580, 620], [103, 103], color=DARK["accent"], lw=4, solid_capstyle="round")
    ax.text(626, 103, "flow", color=DARK["text"], fontsize=10, va="center")
    ax.plot([670, 710], [103, 103], color="#6b7c97", lw=4, solid_capstyle="round")
    ax.text(716, 103, "no flow", color=DARK["text"], fontsize=10, va="center")
    # dosing valve
    rect = Rectangle((34, 70), 36, 14, facecolor=(0.58, 0.64, 0.72, 0.18),
                     edgecolor=DARK["dim"], linestyle=(0, (3, 2)), lw=1.4)
    ax.add_patch(rect)
    ax.text(80, 77, "dosing valve (MV201/MV302)", color=DARK["text"], fontsize=10, va="center")


# ----- Drivers --------------------------------------------------------------
def render(out_dir: Path):
    out_dir.mkdir(parents=True, exist_ok=True)

    # Network only
    fig, ax = plt.subplots(figsize=(9, 11), dpi=180)
    fig.patch.set_facecolor(DARK["bg"])
    draw_network(ax)
    fig.tight_layout(pad=0.4)
    p1 = out_dir / "dashboard_network.png"
    fig.savefig(p1, dpi=180, facecolor=DARK["bg"])
    plt.close(fig)
    print(f"  saved → {p1}")

    # P&ID only
    fig, ax = plt.subplots(figsize=(12, 11), dpi=180)
    fig.patch.set_facecolor(DARK["bg"])
    draw_pid(ax)
    fig.tight_layout(pad=0.4)
    p2 = out_dir / "dashboard_pid.png"
    fig.savefig(p2, dpi=180, facecolor=DARK["bg"])
    plt.close(fig)
    print(f"  saved → {p2}")

    # Combined
    fig, axes = plt.subplots(1, 2, figsize=(20, 11), dpi=180,
                             gridspec_kw={"width_ratios": [1.0, 1.4]})
    fig.patch.set_facecolor(DARK["bg"])
    draw_network(axes[0])
    draw_pid(axes[1])
    fig.suptitle(
        "WT-NIDS Simulator — System Architecture (Network ↔ Process)",
        fontsize=15, color=DARK["text"], fontweight="bold", y=0.995,
    )
    fig.tight_layout(rect=[0, 0, 1, 0.97], pad=0.4)
    p3 = out_dir / "dashboard_overview.png"
    fig.savefig(p3, dpi=180, facecolor=DARK["bg"])
    plt.close(fig)
    print(f"  saved → {p3}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="output/diagrams",
                    help="output directory for PNGs (default: output/diagrams)")
    args = ap.parse_args()
    render(Path(args.out))


if __name__ == "__main__":
    main()
