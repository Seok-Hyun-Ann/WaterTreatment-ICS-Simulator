// WT-NIDS Live Dashboard — SSE consumer + SVG animator

(function () {
  "use strict";

  // ---------- Constants tied to the simulator ----------
  const TANK_HEIGHT_MAX_MM = { T1: 1000, T2: 1000, T3: 1200 };
  const TANK_FILL_HEIGHT_PX = { T1: 200, T2: 200, T3: 220 };
  const TIMELINE_LEN = 120;

  // Modbus packet routes — start/end in NETWORK SVG (viewBox 600x720)
  // HMI mid-bottom y=260, OT bus y=320..376, PLC top y=440
  const HMI_MID = { hmi1: 150, hmi2: 320 };
  const PLC_MID = { plc1: 140, plc2: 300, plc3: 475 };
  const ATTACKER_MID = 485;

  const ROUTES = {
    "pkt-h1-p1": { from: HMI_MID.hmi1, to: PLC_MID.plc1, period: 1000 },
    "pkt-h1-p2": { from: HMI_MID.hmi1, to: PLC_MID.plc2, period: 1000 },
    "pkt-h1-p3": { from: HMI_MID.hmi1, to: PLC_MID.plc3, period: 1000 },
    "pkt-h2-p2": { from: HMI_MID.hmi2, to: PLC_MID.plc2, period: 2000 },
    "pkt-h2-p3": { from: HMI_MID.hmi2, to: PLC_MID.plc3, period: 2000 },
    "pkt-att":   { from: ATTACKER_MID, to: PLC_MID.plc2, period: 700  },
  };

  // Mapping from attack scenario → highlighted actuator/sensor element IDs
  // The pid sensor pod values display "BIAS" badge when this list has matches.
  const ATTACK_TARGETS = {
    "mv201_stuck_on": ["actu-MV201"],
    "mv302_stuck_on": ["actu-MV302"],
    "p201_stuck_off": ["actu-P201"],
    "mv101_stuck_off": ["actu-MV101"],
    "p301_stuck_off": ["actu-P301"],
    "lit201_bias_high": ["val-LIT201"], "lit201_bias_low": ["val-LIT201"], "lit201_bias_mid": ["val-LIT201"],
    "lit301_bias_high": ["val-LIT301"], "lit301_bias_low": ["val-LIT301"],
    "lit101_bias_high": ["val-LIT101"], "lit101_bias_low": ["val-LIT101"],
    "ait201_bias_high": ["val-AIT201"], "ait201_bias_low": ["val-AIT201"],
    "ait301_bias_low": ["val-AIT301"],  "ait301_bias_high": ["val-AIT301"],
    "fit201_bias_low": ["val-FIT201"],  "fit201_bias_high": ["val-FIT201"],
  };

  // ---------- State ----------
  const labelHistory = new Array(TIMELINE_LEN).fill(0);
  let lastSnapshot = null;

  // ---------- Modbus packet animation ----------
  function startPacketAnimation() {
    const rafStart = performance.now();
    function tick(now) {
      const elapsed = now - rafStart;
      Object.keys(ROUTES).forEach((id) => {
        const el = document.getElementById(id);
        if (!el) return;
        const r = ROUTES[id];
        const phase = (elapsed % r.period) / r.period; // 0..1
        // Hide for the attacker route unless attack is active
        if (id === "pkt-att") {
          const active = lastSnapshot && lastSnapshot.attack && lastSnapshot.attack.active;
          el.style.opacity = active ? Math.min(1, 0.4 + Math.sin(phase * Math.PI) * 0.6) : "0";
        } else {
          el.style.opacity = Math.min(1, 0.25 + Math.sin(phase * Math.PI) * 0.7);
        }
        // HMI nodes are at y=180..260 (bottom 260), OT bus at 320..376, PLC top 440.
        // Animate cy from 260 → 440 (passing through OT bus). cx is from→to interpolation.
        const cy = 260 + (440 - 260) * phase;
        const cx = r.from + (r.to - r.from) * phase;
        el.setAttribute("cx", cx);
        el.setAttribute("cy", cy);
      });
      requestAnimationFrame(tick);
    }
    requestAnimationFrame(tick);
  }

  // ---------- Update logic ----------
  function setText(id, txt) {
    const el = document.getElementById(id);
    if (el) el.textContent = txt;
  }

  function updateTanks(sensors) {
    const tanks = [
      { key: "T1", level: sensors.LIT101, max: TANK_HEIGHT_MAX_MM.T1, h: TANK_FILL_HEIGHT_PX.T1 },
      { key: "T2", level: sensors.LIT201, max: TANK_HEIGHT_MAX_MM.T2, h: TANK_FILL_HEIGHT_PX.T2 },
      { key: "T3", level: sensors.LIT301, max: TANK_HEIGHT_MAX_MM.T3, h: TANK_FILL_HEIGHT_PX.T3 },
    ];
    tanks.forEach(({ key, level, max, h }) => {
      const fill = document.getElementById("fill-" + key);
      const wave = document.getElementById("wave-wrap-" + key);
      const pct  = document.getElementById("pct-" + key);
      if (!fill) return;
      const ratio = Math.max(0, Math.min(1, level / max));
      const fillH = ratio * h;
      const surfaceY = h - fillH;
      fill.setAttribute("y", surfaceY);
      fill.setAttribute("height", fillH);
      fill.classList.toggle("low",  ratio < 0.20);
      fill.classList.toggle("high", ratio > 0.85);
      if (wave) {
        wave.setAttribute("transform", `translate(0, ${surfaceY})`);
      }
      if (pct) {
        pct.textContent = `${Math.round(ratio * 100)}%`;
        pct.classList.toggle("low",  ratio < 0.20);
        pct.classList.toggle("high", ratio > 0.85);
      }
    });
  }

  function fmt(value, digits) {
    if (value === undefined || value === null || Number.isNaN(value)) return "—";
    return Number(value).toFixed(digits);
  }

  function updateSensorReadouts(sensors, biasedTags) {
    const items = [
      ["val-LIT101", fmt(sensors.LIT101, 0) + " mm"],
      ["val-FIT101", fmt(sensors.FIT101, 2) + " m³/h"],
      ["val-LIT201", fmt(sensors.LIT201, 0) + " mm"],
      ["val-AIT201", fmt(sensors.AIT201, 2) + " pH"],
      ["val-FIT201", fmt(sensors.FIT201, 2) + " m³/h"],
      ["val-LIT301", fmt(sensors.LIT301, 0) + " mm"],
      ["val-AIT301", fmt(sensors.AIT301, 2) + " mg/L"],
      ["val-FIT301", fmt(sensors.FIT301, 2) + " m³/h"],
    ];
    items.forEach(([id, txt]) => {
      const el = document.getElementById(id);
      if (!el) return;
      el.textContent = txt;
      el.classList.toggle("bias", biasedTags.has(id));
    });
  }

  function updateActuators(actuators, attackedIds) {
    Object.keys(actuators).forEach((tag) => {
      const el = document.getElementById("actu-" + tag);
      if (!el) return;
      el.classList.toggle("on", !!actuators[tag]);
      el.classList.toggle("attacked", attackedIds.has("actu-" + tag));
    });
  }

  function updatePipes(actuators) {
    // Each downstream pipe segment carries a class that identifies its
    // source actuator. Toggle the .flowing class on every segment.
    const setFlow = (sel, on) => {
      document.querySelectorAll(sel).forEach((p) => p.classList.toggle("flowing", !!on));
    };
    setFlow(".pipe-mv101", actuators.MV101);
    setFlow(".pipe-p101",  actuators.P101);
    setFlow(".pipe-p201",  actuators.P201);
    setFlow(".pipe-out",   actuators.P301 && actuators.MV301);
  }

  function updateAttackPanel(attack, label) {
    const labelEl = document.getElementById("label");
    const scEl = document.getElementById("scenario");
    const atkActive = document.getElementById("atk-active");
    const atkWindow = document.getElementById("atk-window");
    const attackerNode = document.getElementById("node-attacker");

    const isMal = (label.label === 1);
    labelEl.textContent = isMal ? "malicious" : "normal";
    labelEl.className = "v " + (isMal ? "label-bad" : "label-ok");
    scEl.textContent = label.scenario || "none";

    if (attack.active) {
      atkActive.textContent = "yes";
      atkActive.className = "badge badge-on";
      atkWindow.textContent = `${attack.start_tick} + ${attack.duration_ticks}`;
      attackerNode.classList.add("active");
    } else {
      atkActive.textContent = "no";
      atkActive.className = "badge badge-off";
      atkWindow.textContent = "—";
      attackerNode.classList.remove("active");
    }
  }

  function pushTimeline(label) {
    labelHistory.push(label);
    while (labelHistory.length > TIMELINE_LEN) labelHistory.shift();
    const tl = document.getElementById("timeline");
    if (!tl.children.length) {
      for (let i = 0; i < TIMELINE_LEN; i++) {
        const d = document.createElement("div");
        d.className = "tick";
        tl.appendChild(d);
      }
    }
    for (let i = 0; i < TIMELINE_LEN; i++) {
      tl.children[i].classList.toggle("mal", labelHistory[i] === 1);
    }
  }

  function updateChemistryPanel(chem) {
    if (!chem) return;
    const badge = document.getElementById("chem-tier-badge");
    if (badge) {
      const tier = (chem.tier || "—").toLowerCase();
      badge.textContent = "tier: " + (chem.tier || "—");
      badge.classList.remove("buffered", "simple");
      if (tier === "buffered") badge.classList.add("buffered");
      else if (tier === "simple") badge.classList.add("simple");
    }
    const isBuffered = (chem.tier || "").toLowerCase() === "buffered";

    // Primary values (always visible)
    const pH = document.getElementById("chem-pH-T2");
    if (pH) pH.textContent = Number(chem.pH_T2_true || 0).toFixed(3);

    const dT3 = document.getElementById("chem-D-T3");
    if (dT3) {
      if (isBuffered) {
        dT3.textContent = Number(chem.D_T3_mgL || 0).toFixed(3);
        dT3.classList.remove("unavailable");
      } else {
        dT3.textContent = "n/a";
        dT3.classList.add("unavailable");
      }
    }

    // Caption — alkalinity in small text below the pH big number
    const alkCap = document.getElementById("chem-Alk-T2-caption");
    if (alkCap) {
      if (isBuffered) {
        alkCap.textContent = "Alk " + Number(chem.Alk_T2_meqL || 0).toFixed(3)
                             + "  meq/L  (source-water buffer)";
      } else {
        alkCap.textContent = "Alk n/a  (simple tier — pH 1st-order filter)";
      }
    }

    // HOCl/OCl⁻ partition bar (width 280 in svg, x=20 → 300)
    const hocl = chem.HOCl_T3 || 0;
    const ocl = chem.OCl_T3 || 0;
    const total = hocl + ocl;
    const alpha = total > 1e-9 ? hocl / total : 0;
    const barW = 280;
    const xStart = 20;
    const fillW = alpha * barW;
    const bar = document.getElementById("chem-bar-hocl");
    if (bar) bar.setAttribute("width", fillW.toFixed(1));
    const needle = document.getElementById("chem-bar-needle");
    if (needle) {
      const nx = (xStart + fillW).toFixed(1);
      needle.setAttribute("x1", nx);
      needle.setAttribute("x2", nx);
    }
    const lbl = document.getElementById("chem-bar-label");
    if (lbl) {
      lbl.textContent = "α(HOCl) = " + alpha.toFixed(3);
    }
  }

  function applySnapshot(snap) {
    lastSnapshot = snap;
    setText("tick", snap.tick.toLocaleString());
    setText("state", snap.state || "—");

    const scenario = snap.attack && snap.attack.scenario;
    const targets = (snap.attack && snap.attack.active) ? (ATTACK_TARGETS[scenario] || []) : [];
    const attackedIds = new Set(targets.filter((t) => t.startsWith("actu-")));
    const biasedTags = new Set(targets.filter((t) => t.startsWith("val-")));

    updateTanks(snap.sensors);
    updateSensorReadouts(snap.sensors, biasedTags);
    updateActuators(snap.actuators, attackedIds);
    updatePipes(snap.actuators);
    updateAttackPanel(snap.attack, snap.label);
    if (snap.chem) updateChemistryPanel(snap.chem);
    pushTimeline(snap.label.label || 0);
  }

  // ---------- SSE ----------
  function connectSSE() {
    const es = new EventSource("/events");
    es.onmessage = (e) => {
      try {
        applySnapshot(JSON.parse(e.data));
      } catch (err) {
        console.error("Bad SSE payload", err);
      }
    };
    es.onerror = () => {
      // Browser auto-reconnects; just log.
      console.warn("SSE stream interrupted, reconnecting…");
    };
  }

  // ---------- Attack control ----------
  function postJSON(url, body) {
    return fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }).then((r) => r.json());
  }

  function bindControls() {
    document.getElementById("btn-trigger").addEventListener("click", () => {
      const scenario = document.getElementById("scenario-select").value;
      const duration = parseInt(document.getElementById("duration-input").value || "600", 10);
      postJSON("/api/attack", { action: "trigger", scenario, duration_ticks: duration })
        .then((res) => console.log("trigger", res));
    });
    document.getElementById("btn-stop").addEventListener("click", () => {
      postJSON("/api/attack", { action: "stop" }).then((res) => console.log("stop", res));
    });
  }

  // ---------- Boot ----------
  document.addEventListener("DOMContentLoaded", () => {
    bindControls();
    fetch("/api/snapshot").then((r) => r.json()).then(applySnapshot).catch(() => {});
    connectSSE();
    startPacketAnimation();
  });
})();
