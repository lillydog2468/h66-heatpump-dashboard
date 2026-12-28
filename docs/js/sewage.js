/* Garden sewage plant: live schematic, status cards, and a 48 hour timeline. */

const state = { live: false, intervalMs: 60000, timer: null, lastUpdated: null };

function escapeHtml(text) {
  return String(text)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function durationSince(iso, fallbackSeconds) {
  if (iso) {
    const seconds = Math.max(0, (Date.now() - Date.parse(iso)) / 1000);
    if (!Number.isNaN(seconds)) return secondsText(seconds);
  }
  if (fallbackSeconds != null) return secondsText(fallbackSeconds);
  return "—";
}

function waterLabel(level) {
  if (level === "high") return "High";
  if (level === "low") return "Low";
  return "Unknown";
}

function valveLabel(position) {
  if (position === "pumping") return "Pumping";
  if (position === "aeration") return "Aeration";
  return "Unknown";
}

function setBadge(kind, text) {
  const badge = document.getElementById("live-badge");
  if (!badge) return;
  badge.className = "live-badge " + kind;
  badge.textContent = text;
}

function updateBadge(doc, ok) {
  const intervalText = Math.round(state.intervalMs / 1000) + " s";
  if (!ok) {
    setBadge("bad", state.live ? "Live · connection lost, retrying" : "Could not refresh, retrying");
    return;
  }
  if (!doc || doc.available === false) {
    setBadge("static", "Sewage readings not available yet");
    return;
  }
  if (state.live) {
    const age = ageMillis(doc.updated);
    if (age > 120000) setBadge("warn", "Live · readings " + Math.round(age / 60000) + " min old");
    else setBadge("live", "Live · " + Math.round(state.intervalMs / 1000) + " s");
  } else if (isStale(doc.updated)) {
    setBadge("warn", "Published copy · stale, checked every " + intervalText);
  } else {
    setBadge("static", "Published copy · refreshed about every 10 min");
  }
}

function tankWater(level, x, y, w, h) {
  const high = level === "high";
  const low = level === "low";
  const fill = high ? 0.78 : low ? 0.32 : 0.5;
  const waterH = Math.round(h * fill);
  const waterY = y + h - waterH;
  const colour = high ? "#3d7ea6" : "#6fa0c4";
  return { waterY, waterH, colour, high, low };
}

function plantSvg(doc) {
  const water = (doc.water && doc.water.level) || null;
  const valve = doc.valve || {};
  const compressor = doc.compressor || {};
  const agitation = doc.agitation || {};
  const pumping = valve.position === "pumping";
  const aeration = valve.position === "aeration";
  const moving = Boolean(valve.moving);
  const running = Boolean(compressor.running);
  const conflict = Boolean(doc.warnings && doc.warnings.valve_conflict);
  const t1 = tankWater(water, 28, 318, 164, 168);
  const t2Level = pumping && water === "high" ? "high" : "low";
  const t2 = tankWater(t2Level, 248, 318, 164, 168);
  const valveAngle = pumping ? -16 : aeration ? -42 : 0;
  const flowPump = pumping && running && !moving;
  const flowAir = aeration && running && !moving;
  const bubbles = (aeration && (running || agitation.active) && !moving) || (agitation.active && aeration);
  const lifting = flowPump;

  const bubbleMarks = bubbles
    ? [0, 1, 2, 3, 4]
        .map((i) => {
          const cx = 78 + (i % 3) * 22;
          const delay = (i * 0.35).toFixed(2);
          return `<circle class="sewage-bubble" cx="${cx}" cy="${t1.waterY + 28}" r="${5 + (i % 3)}" style="animation-delay:${delay}s" />`;
        })
        .join("")
    : "";

  const liftBubbles = lifting
    ? [0, 1, 2]
        .map((i) => {
          const delay = (i * 0.28).toFixed(2);
          return `<circle class="sewage-bubble" cx="168" cy="${t1.waterY + 36}" r="${3 + (i % 2)}" style="animation-delay:${delay}s" />`;
        })
        .join("")
    : "";

  const floatHigh = water === "high";
  const floatLow = water === "low";
  // 0deg hangs straight down. Negative tilt lifts the float up on the high water surface.
  const floatTilt = floatHigh ? -62 : floatLow ? 0 : -28;
  const floatPivotX = 46;
  const floatPivotY = 334;
  const floatNeckX = floatHigh ? 78 : floatLow ? 46 : 60;
  const floatNeckY = floatHigh ? t1.waterY - 2 : floatLow ? t1.waterY + 2 : t1.waterY;
  const floatLabel = floatHigh ? "Tilted up · High" : floatLow ? "Hanging down · Low" : "Float";
  const floatClass = floatHigh ? "is-high" : floatLow ? "is-low" : "";
  const modeDesc = pumping
    ? "pumping air into the container 1 airlift, lifting water over into container 2"
    : aeration
      ? "aerating container 1 through the diffuser"
      : "valve position unknown";

  return `
    <svg class="sewage-svg${running ? " is-running" : ""}${moving ? " is-moving" : ""}${conflict ? " is-fault" : ""}" viewBox="0 0 440 560" role="img" aria-labelledby="sewage-svg-title sewage-svg-desc">
      <title id="sewage-svg-title">Garden sewage plant</title>
      <desc id="sewage-svg-desc">Water ${escapeHtml(waterLabel(water).toLowerCase())} in container 1, ${escapeHtml(modeDesc)}, compressor ${running ? "running" : "off"}.</desc>
      <defs>
        <marker id="sewage-water-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
          <path d="M0,0 L10,5 L0,10 Z" fill="#1e4f78"/>
        </marker>
      </defs>
      <rect x="0" y="0" width="440" height="560" rx="18" fill="#f7f1e6"/>

      <g class="sewage-compressor">
        <rect x="110" y="18" width="200" height="78" rx="14" fill="#fffdf9" stroke="#d9cbb8"/>
        <text x="210" y="38" text-anchor="middle" class="svg-kicker">Compressor</text>
        <circle cx="150" cy="64" r="18" fill="${running ? "#e6f3ec" : "#efe8dc"}" stroke="${running ? "#1c6b4a" : "#cbbba6"}"/>
        <g transform="translate(150 64)">
          <g class="${running ? "sewage-fan" : ""}">
            <path d="M0,-11 C5,-11 7,-4 0,0 C-7,-4 -5,-11 0,-11 Z" fill="${running ? "#1c6b4a" : "#8a8176"}"/>
            <path d="M11,0 C11,5 4,7 0,0 C4,-7 11,-5 11,0 Z" fill="${running ? "#1c6b4a" : "#8a8176"}"/>
            <path d="M0,11 C-5,11 -7,4 0,0 C7,4 5,11 0,11 Z" fill="${running ? "#1c6b4a" : "#8a8176"}"/>
            <path d="M-11,0 C-11,-5 -4,-7 0,0 C-4,7 -11,5 -11,0 Z" fill="${running ? "#1c6b4a" : "#8a8176"}"/>
          </g>
        </g>
        <text x="236" y="62" text-anchor="middle" class="svg-value ${running ? "ok" : ""}">${running ? "Running" : "Off"}</text>
        <text x="236" y="80" text-anchor="middle" class="svg-detail">${running ? escapeHtml(durationSince(compressor.since, compressor.run_seconds)) : "Idle"}</text>
      </g>

      <path class="sewage-pipe ${running ? "air" : ""}" d="M210 96 V128" />
      ${running ? '<path class="sewage-airflow" d="M210 100 V124" />' : ""}

      <g class="sewage-valve" transform="translate(210 162)">
        <circle r="32" fill="#fffdf9" stroke="${conflict ? "#9c2432" : moving ? "#8a6a2f" : "#1e4f78"}" stroke-width="3"/>
        <g transform="rotate(${valveAngle})">
          <rect x="-6" y="-24" width="12" height="48" rx="4" fill="${pumping ? "#1e4f78" : aeration ? "#1a6874" : "#8a8176"}"/>
          <polygon points="0,-28 -8,-16 8,-16" fill="${pumping ? "#1e4f78" : aeration ? "#1a6874" : "#8a8176"}"/>
        </g>
      </g>
      <text x="252" y="156" class="svg-kicker">2-way valve</text>
      <text x="252" y="176" class="svg-value">${escapeHtml(moving ? "Moving…" : valveLabel(valve.position))}</text>

      <path class="sewage-pipe ${flowAir ? "air" : ""}" d="M210 194 V236 H86 V430" />
      <path class="sewage-pipe ${flowPump ? "air" : ""}" d="M210 194 V236 H168 V360" />
      <path class="sewage-pipe ${lifting ? "pump" : ""}" d="M168 338 H248 V360" />
      ${flowAir ? '<path class="sewage-airflow" d="M210 200 V236 H86 V422" />' : ""}
      ${flowPump ? '<path class="sewage-airflow" d="M210 200 V236 H168 V352" />' : ""}
      ${lifting ? '<path class="sewage-flow" d="M168 338 H240" marker-end="url(#sewage-water-arrow)" />' : ""}
      <text x="28" y="222" class="svg-detail">${aeration ? "Air to diffuser" : "To diffuser"}</text>
      <text x="188" y="222" class="svg-detail">${pumping ? "Air to airlift" : "To airlift"}</text>
      ${lifting ? '<text x="220" y="328" text-anchor="middle" class="svg-detail">Water to 2</text>' : ""}

      <g class="sewage-tank">
        <rect x="28" y="318" width="164" height="168" rx="16" fill="#eef4f7" stroke="#c5d5de"/>
        <clipPath id="tank1-clip"><rect x="30" y="320" width="160" height="164" rx="14"/></clipPath>
        <g clip-path="url(#tank1-clip)">
          <rect class="sewage-water" x="30" y="${t1.waterY}" width="160" height="${t1.waterH + 8}" fill="${t1.colour}" opacity="0.88"/>
          ${bubbleMarks}
          ${liftBubbles}
        </g>
        <rect class="sewage-airlift ${lifting ? "is-active" : ""}" x="158" y="332" width="20" height="138" rx="6"/>
        <ellipse class="sewage-diffuser ${flowAir ? "is-active" : ""}" cx="86" cy="448" rx="26" ry="7"/>
        <rect x="28" y="318" width="164" height="168" rx="16" fill="none" stroke="#8aa4b3" stroke-width="2"/>
        <g class="sewage-float ${floatClass}">
          <circle cx="${floatPivotX}" cy="${floatPivotY}" r="4" fill="#5e574e"/>
          <line class="sewage-float-cable" x1="${floatPivotX}" y1="${floatPivotY}" x2="${floatNeckX}" y2="${floatNeckY}" />
          <g class="sewage-float-body" transform="translate(${floatNeckX} ${floatNeckY}) rotate(${floatTilt})">
            <line x1="0" y1="0" x2="0" y2="12" stroke="#5e574e" stroke-width="2.4"/>
            <ellipse cx="0" cy="28" rx="11" ry="16" fill="${floatHigh ? "#b85c2c" : "#1c6b4a"}" stroke="#3f342c" stroke-width="1.4"/>
            <ellipse cx="-3" cy="23" rx="3" ry="4.2" fill="#fffdf9" opacity="0.5"/>
          </g>
        </g>
        <text x="118" y="340" text-anchor="middle" class="svg-kicker">Container 1</text>
        <text x="110" y="512" text-anchor="middle" class="svg-value">${escapeHtml(waterLabel(water))}</text>
        <text x="110" y="532" text-anchor="middle" class="svg-detail">${escapeHtml(floatLabel)}</text>
        <text x="168" y="468" text-anchor="middle" class="svg-float-label">Airlift</text>
      </g>

      <g class="sewage-tank">
        <rect x="248" y="318" width="164" height="168" rx="16" fill="#eef4f7" stroke="#c5d5de"/>
        <clipPath id="tank2-clip"><rect x="250" y="320" width="160" height="164" rx="14"/></clipPath>
        <g clip-path="url(#tank2-clip)">
          <rect class="sewage-water" x="250" y="${t2.waterY}" width="160" height="${t2.waterH + 8}" fill="${t2.colour}" opacity="0.8"/>
        </g>
        <rect x="248" y="318" width="164" height="168" rx="16" fill="none" stroke="#8aa4b3" stroke-width="2"/>
        <text x="330" y="340" text-anchor="middle" class="svg-kicker">Container 2</text>
        <text x="330" y="512" text-anchor="middle" class="svg-detail">${pumping ? "Receiving water" : "Holding water"}</text>
      </g>

      ${moving ? '<text x="210" y="544" text-anchor="middle" class="svg-moving">Moving…</text>' : ""}
    </svg>
  `;
}

function statusCards(doc) {
  const water = doc.water || {};
  const valve = doc.valve || {};
  const compressor = doc.compressor || {};
  const pump = doc.last_pump_down;
  const cards = el("div", { class: "cards" });

  const waterCard = el("article", { class: "card" + (water.level === "high" ? " hot" : water.level === "low" ? " ok" : "") });
  waterCard.append(
    el("p", { class: "kicker", text: "Water level · container 1" }),
    el("p", { class: "value", text: waterLabel(water.level) }),
    el("p", {
      class: "detail",
      text: water.since
        ? "Float switch in container 1 · for " + durationSince(water.since, water.duration_seconds)
        : "No float reading yet from container 1",
    })
  );
  cards.append(waterCard);

  const valveCard = el("article", {
    class: "card" + (valve.moving ? " heat" : valve.position === "pumping" ? " hot" : valve.position === "aeration" ? " ok" : ""),
  });
  valveCard.append(
    el("p", { class: "kicker", text: "Mode / valve position" }),
    el("p", { class: "value", text: valve.moving ? "Moving…" : valveLabel(valve.position) }),
    el("p", {
      class: "detail",
      text:
        (valve.position === "pumping"
          ? "Air into the container 1 airlift, lifting water across into container 2"
          : valve.position === "aeration"
            ? "Air bubbling into container 1 only, with no transfer to container 2"
            : "Waiting for a valve pulse") +
        (valve.since ? " · last switched " + formatWhen(valve.since) : ""),
    })
  );
  cards.append(valveCard);

  const compCard = el("article", {
    class: "card" + (compressor.long_run ? " heat" : compressor.running ? " ok" : ""),
  });
  compCard.append(
    el("p", { class: "kicker", text: "Compressor" }),
    el("p", { class: "value", text: compressor.running ? "Running" : compressor.state === "off" ? "Off" : "Unknown" })
  );
  const runDetail = compressor.running
    ? "Current run " + durationSince(compressor.since, compressor.run_seconds)
    : compressor.since
      ? "Off since " + formatWhen(compressor.since)
      : "No compressor reading yet";
  compCard.append(el("p", { class: "detail", text: runDetail }));
  if (compressor.long_run) {
    compCard.append(el("p", { class: "detail warn-badge", text: "Running for more than 12 hours" }));
  }
  cards.append(compCard);

  const pumpCard = el("article", { class: "card" });
  pumpCard.append(el("p", { class: "kicker", text: "Last pump-down" }));
  if (!pump) {
    pumpCard.append(el("p", { class: "value", text: "None yet" }), el("p", { class: "detail", text: "Starts when the water last went from high to low" }));
  } else {
    pumpCard.append(
      el("p", { class: "value", text: secondsText(pump.duration_seconds) }),
      el("p", { class: "detail", text: "Finished " + formatWhen(pump.end) })
    );
  }
  cards.append(pumpCard);
  return cards;
}

function ruleNowBanner(doc) {
  const water = waterLabel((doc.water || {}).level).toLowerCase();
  const mode = (doc.valve || {}).moving ? "moving" : valveLabel((doc.valve || {}).position).toLowerCase();
  const running = (doc.compressor || {}).running ? "running" : "off";
  const latest = (doc.rule_activity || [])[0];
  const banner = el("div", { class: "banner rule-now" });
  banner.append(el("strong", { text: "What the rules are doing. " }));
  let text = "The water in container 1 is " + water + ", the valve is " + mode + ", and the compressor is " + running + ".";
  if (!(doc.valve || {}).moving && (doc.valve || {}).position === "pumping") {
    text += " Compressed air is going into the container 1 airlift, which lifts water across into container 2.";
  } else if (!(doc.valve || {}).moving && (doc.valve || {}).position === "aeration") {
    text += " Compressed air is bubbling into container 1 only, with no transfer to container 2.";
  }
  if (latest) {
    text +=
      " Last driven by " +
      (latest.badge || "the plant") +
      " at " +
      formatWhenSeconds(latest.t) +
      ". " +
      (latest.summary || "");
  } else {
    text += " No rule activity has been recorded in the last 48 hours.";
  }
  banner.append(text);
  return banner;
}

const ACTIVITY_LABELS = {
  valve_pumping: "Valve → Pumping",
  valve_aeration: "Valve → Aeration",
  valve_moving: "Valve moving",
  aeration_start: "Aeration started",
  aeration_stop: "Aeration finished",
  pumping_start: "Pumping started",
  pumping_stop: "Pumping stopped",
  float_high: "Float high",
  float_low: "Float low",
  compressor_on: "Compressor on",
  compressor_off: "Compressor off",
  agitation_start: "Agitation started",
  agitation_stop: "Agitation finished",
  interlock: "Valve interlock",
  stuck_high: "Stuck-high alert",
  scheduled_pump: "Daily pump",
  forced_pump: "Forced pump",
  manual: "Manual action",
  settled: "Level settled",
  other: "Rule activity",
};

const ACTIVITY_KIND_ORDER = [
  "float_high",
  "float_low",
  "valve_aeration",
  "valve_pumping",
  "valve_moving",
  "aeration_start",
  "aeration_stop",
  "pumping_start",
  "pumping_stop",
  "agitation_start",
  "agitation_stop",
  "compressor_on",
  "compressor_off",
  "scheduled_pump",
  "forced_pump",
  "interlock",
  "stuck_high",
  "manual",
  "settled",
  "other",
];

const LEGEND_KINDS = [
  "valve_aeration",
  "valve_pumping",
  "aeration_start",
  "aeration_stop",
  "pumping_start",
  "float_high",
  "float_low",
  "compressor_on",
  "compressor_off",
];

const ACTIVITY_ICONS = {
  valve_aeration:
    '<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M17 3.2 V11.2" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round"/><path d="M22.4 17.2 H29" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" opacity="0.35"/><path d="M17 17.2 H10.4" fill="none" stroke="currentColor" stroke-width="2.8" stroke-linecap="round"/><circle cx="17" cy="17.2" r="5.6" fill="#fffdf9" stroke="currentColor" stroke-width="2"/><path d="M17 12.2 V17.2 H12.2" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/><polygon points="2.4,17.2 8.6,13.4 8.6,21" fill="currentColor"/></svg>',
  valve_pumping:
    '<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M15 3.2 V11.2" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round"/><path d="M3 17.2 H9.6" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" opacity="0.35"/><path d="M15 17.2 H21.6" fill="none" stroke="currentColor" stroke-width="2.8" stroke-linecap="round"/><circle cx="15" cy="17.2" r="5.6" fill="#fffdf9" stroke="currentColor" stroke-width="2"/><path d="M15 12.2 V17.2 H19.8" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/><polygon points="29.6,17.2 23.4,13.4 23.4,21" fill="currentColor"/></svg>',
  valve_moving:
    '<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M16 3.2 V10.4 M4.2 18 H10.2 M21.8 18 H27.8" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"/><circle cx="16" cy="18" r="5.6" fill="#fffdf9" stroke="currentColor" stroke-width="2"/><path d="M16 18 V12.6" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round"/><polygon points="16,3.4 12.4,8.6 19.6,8.6" fill="currentColor"/></svg>',
  aeration_start:
    '<svg viewBox="0 0 32 32" aria-hidden="true"><rect x="6" y="6" width="20" height="20" rx="4" fill="#eef4f7" stroke="currentColor" stroke-width="2"/><rect x="8" y="16" width="16" height="8" rx="2" fill="#6fa0c4" opacity="0.85"/><circle cx="12" cy="14" r="1.7" fill="#fff"/><circle cx="16.5" cy="11.5" r="2.1" fill="#fff"/><circle cx="21" cy="14.2" r="1.5" fill="#fff"/></svg>',
  aeration_stop:
    '<svg viewBox="0 0 32 32" aria-hidden="true"><rect x="6" y="6" width="20" height="20" rx="4" fill="#eef4f7" stroke="currentColor" stroke-width="2"/><rect x="8" y="16" width="16" height="8" rx="2" fill="#6fa0c4" opacity="0.55"/><circle cx="13" cy="13" r="1.4" fill="#fff" opacity="0.7"/><path d="M11 21.5 H21" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>',
  pumping_start:
    '<svg viewBox="0 0 32 32" aria-hidden="true"><rect x="2.5" y="10" width="11" height="16" rx="2.5" fill="#eef4f7" stroke="currentColor" stroke-width="1.8"/><rect x="18.5" y="10" width="11" height="16" rx="2.5" fill="#eef4f7" stroke="currentColor" stroke-width="1.8"/><rect x="4" y="18" width="8" height="6.5" rx="1.4" fill="#6fa0c4"/><rect x="20" y="20" width="8" height="4.5" rx="1.4" fill="#6fa0c4" opacity="0.7"/><path d="M13.5 14.5 H18.5" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/><path d="M17.2 12.4 L20.2 14.5 L17.2 16.6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  pumping_stop:
    '<svg viewBox="0 0 32 32" aria-hidden="true"><rect x="2.5" y="10" width="11" height="16" rx="2.5" fill="#eef4f7" stroke="currentColor" stroke-width="1.8"/><rect x="18.5" y="10" width="11" height="16" rx="2.5" fill="#eef4f7" stroke="currentColor" stroke-width="1.8"/><rect x="4" y="20" width="8" height="4.5" rx="1.4" fill="#6fa0c4" opacity="0.55"/><rect x="20" y="18" width="8" height="6.5" rx="1.4" fill="#6fa0c4"/><path d="M13.5 14.5 H18.5" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/><path d="M12 8.5 L20 22.5" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>',
  float_high:
    '<svg viewBox="0 0 32 32" aria-hidden="true"><rect x="7" y="5" width="18" height="22" rx="3.5" fill="#eef4f7" stroke="currentColor" stroke-width="2"/><rect x="9" y="12" width="14" height="13" rx="2" fill="#3d7ea6"/><circle cx="11.5" cy="10" r="1.5" fill="#5e574e"/><path d="M11.5 10 L20 13.5" stroke="#5e574e" stroke-width="1.8" stroke-linecap="round"/><ellipse cx="21.2" cy="14.2" rx="3.1" ry="4.2" transform="rotate(-58 21.2 14.2)" fill="#b85c2c" stroke="#3f342c" stroke-width="1"/></svg>',
  float_low:
    '<svg viewBox="0 0 32 32" aria-hidden="true"><rect x="7" y="5" width="18" height="22" rx="3.5" fill="#eef4f7" stroke="currentColor" stroke-width="2"/><rect x="9" y="19" width="14" height="6" rx="2" fill="#6fa0c4"/><circle cx="12" cy="10" r="1.5" fill="#5e574e"/><path d="M12 10 V16" stroke="#5e574e" stroke-width="1.8" stroke-linecap="round"/><ellipse cx="12" cy="20.2" rx="3.1" ry="4.2" fill="#1c6b4a" stroke="#3f342c" stroke-width="1"/></svg>',
  compressor_on:
    '<svg viewBox="0 0 32 32" aria-hidden="true"><circle cx="16" cy="16" r="11" fill="#e6f3ec" stroke="currentColor" stroke-width="2"/><path d="M16 7.5 C19.2 7.5 20.4 12 16 16 C11.6 12 12.8 7.5 16 7.5 Z" fill="currentColor"/><path d="M24.5 16 C24.5 19.2 20 20.4 16 16 C20 11.6 24.5 12.8 24.5 16 Z" fill="currentColor"/><path d="M16 24.5 C12.8 24.5 11.6 20 16 16 C20.4 20 19.2 24.5 16 24.5 Z" fill="currentColor"/><path d="M7.5 16 C7.5 12.8 12 11.6 16 16 C12 20.4 7.5 19.2 7.5 16 Z" fill="currentColor"/></svg>',
  compressor_off:
    '<svg viewBox="0 0 32 32" aria-hidden="true"><circle cx="16" cy="16" r="11" fill="#efe8dc" stroke="currentColor" stroke-width="2"/><path d="M16 7.5 C19.2 7.5 20.4 12 16 16 C11.6 12 12.8 7.5 16 7.5 Z" fill="currentColor" opacity="0.55"/><path d="M24.5 16 C24.5 19.2 20 20.4 16 16 C20 11.6 24.5 12.8 24.5 16 Z" fill="currentColor" opacity="0.55"/><path d="M16 24.5 C12.8 24.5 11.6 20 16 16 C20.4 20 19.2 24.5 16 24.5 Z" fill="currentColor" opacity="0.55"/><path d="M7.5 16 C7.5 12.8 12 11.6 16 16 C12 20.4 7.5 19.2 7.5 16 Z" fill="currentColor" opacity="0.55"/></svg>',
  agitation_start:
    '<svg viewBox="0 0 32 32" aria-hidden="true"><rect x="6" y="6" width="20" height="20" rx="4" fill="#eef4f7" stroke="currentColor" stroke-width="2"/><rect x="8" y="16" width="16" height="8" rx="2" fill="#6fa0c4" opacity="0.85"/><circle cx="12" cy="14" r="1.7" fill="#fff"/><circle cx="16.5" cy="11.5" r="2.1" fill="#fff"/><circle cx="21" cy="14.2" r="1.5" fill="#fff"/></svg>',
  agitation_stop:
    '<svg viewBox="0 0 32 32" aria-hidden="true"><rect x="6" y="6" width="20" height="20" rx="4" fill="#eef4f7" stroke="currentColor" stroke-width="2"/><rect x="8" y="16" width="16" height="8" rx="2" fill="#6fa0c4" opacity="0.55"/><path d="M11 21.5 H21" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>',
  interlock:
    '<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M16 4.5 L26 8.5 V15.5 C26 21.2 21.8 25.8 16 27.5 C10.2 25.8 6 21.2 6 15.5 V8.5 Z" fill="#fffdf9" stroke="currentColor" stroke-width="2"/><path d="M11.5 16.2 L14.4 19.1 L20.8 12.6" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  stuck_high:
    '<svg viewBox="0 0 32 32" aria-hidden="true"><path d="M16 5 L28 26 H4 Z" fill="#f6efd8" stroke="currentColor" stroke-width="2" stroke-linejoin="round"/><path d="M16 13 V19" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/><circle cx="16" cy="22.4" r="1.3" fill="currentColor"/></svg>',
  scheduled_pump:
    '<svg viewBox="0 0 32 32" aria-hidden="true"><circle cx="16" cy="16" r="11" fill="#fffdf9" stroke="currentColor" stroke-width="2"/><path d="M16 9.5 V16 L20.5 18.5" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  forced_pump:
    '<svg viewBox="0 0 32 32" aria-hidden="true"><circle cx="16" cy="16" r="11" fill="#fffdf9" stroke="currentColor" stroke-width="2"/><path d="M16 9 V17" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/><circle cx="16" cy="21.5" r="1.3" fill="currentColor"/></svg>',
  manual:
    '<svg viewBox="0 0 32 32" aria-hidden="true"><circle cx="16" cy="12" r="4.2" fill="#fffdf9" stroke="currentColor" stroke-width="2"/><path d="M8.5 25 C9.4 19.8 12.2 17.5 16 17.5 C19.8 17.5 22.6 19.8 23.5 25" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>',
  settled:
    '<svg viewBox="0 0 32 32" aria-hidden="true"><rect x="7" y="5" width="18" height="22" rx="3.5" fill="#eef4f7" stroke="currentColor" stroke-width="2"/><rect x="9" y="15" width="14" height="10" rx="2" fill="#6fa0c4" opacity="0.7"/><path d="M11 12 H21" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>',
  other:
    '<svg viewBox="0 0 32 32" aria-hidden="true"><circle cx="16" cy="16" r="11" fill="#fffdf9" stroke="currentColor" stroke-width="2"/><circle cx="16" cy="16" r="3" fill="currentColor"/></svg>',
};

function activityIcon(kind) {
  const wrap = el("span", { class: "rule-icon rule-icon-" + kind, "aria-hidden": "true" });
  wrap.innerHTML = ACTIVITY_ICONS[kind] || ACTIVITY_ICONS.other;
  return wrap;
}

function inferActivityKinds(item) {
  if (Array.isArray(item.kinds) && item.kinds.length) return item.kinds.slice();
  const text = String(item.summary || "");
  const devices = item.devices || [];
  const kinds = [];
  const add = (kind) => {
    if (!kinds.includes(kind)) kinds.push(kind);
  };
  if (/rose to High|went high|Float high/i.test(text)) add("float_high");
  if (/dropped to Low|went low|Float low/i.test(text)) add("float_low");
  if (/valve to Pumping|turned the valve to Pumping/i.test(text) || (devices.includes(461) && /Pumping/.test(text))) {
    add("valve_pumping");
    add("pumping_start");
  }
  if (/valve to Aeration|back to aeration/i.test(text)) add("valve_aeration");
  if (/Aeration run started|started agitation/i.test(text)) add("aeration_start");
  if (/cancelled agitation|Aeration run finished|agitation in container 1 ended|stopped agitation/i.test(text)) {
    add("aeration_stop");
  }
  if (/compressor on|ran the compressor|turned the compressor on/i.test(text)) add("compressor_on");
  if (/compressor off|compressor was turned off|turned the compressor off/i.test(text)) add("compressor_off");
  if (/Interlock|Valve interlock/i.test(text) || item.rule_id === 783 || item.rule_id === 784) add("interlock");
  if (/^Stuck-high alert/i.test(text)) add("stuck_high");
  if (/Daily 09:00/i.test(text)) {
    add("scheduled_pump");
    add("pumping_start");
    add("valve_pumping");
  }
  if (/stayed low for 8 hours/i.test(text)) {
    add("forced_pump");
    add("pumping_start");
    add("valve_pumping");
  }
  if (/pumping cycle/i.test(text)) add("pumping_start");
  if (/settled/i.test(text)) add("settled");
  if (/Valve pulse finished/i.test(text)) add("valve_moving");
  if (item.source === "manual" && !kinds.length) add("manual");
  if (!kinds.length) add(item.kind || "other");
  return kinds;
}

function displayKinds(kinds) {
  const unique = [];
  (kinds || []).forEach((kind) => {
    if (kind === "valve_moving") return;
    if (kind === "agitation_start" && (kinds.includes("aeration_start") || unique.includes("aeration_start"))) return;
    if (kind === "agitation_stop" && (kinds.includes("aeration_stop") || unique.includes("aeration_stop"))) return;
    if (!unique.includes(kind)) unique.push(kind);
  });
  if (unique.length > 1) {
    const filtered = unique.filter((kind) => kind !== "other");
    if (filtered.length) return ACTIVITY_KIND_ORDER.filter((kind) => filtered.includes(kind));
  }
  return ACTIVITY_KIND_ORDER.filter((kind) => unique.includes(kind));
}

function mergeDisplayItems(prev, next) {
  prev.devices = Array.from(new Set([].concat(prev.devices || [], next.devices || []))).sort((a, b) => a - b);
  (next.kinds || []).forEach((kind) => {
    if (!prev.kinds.includes(kind)) prev.kinds.push(kind);
  });
  const summaries = [];
  [prev.summary, next.summary].forEach((text) => {
    const cleaned = String(text || "").trim();
    if (cleaned && !summaries.includes(cleaned)) summaries.push(cleaned);
  });
  prev.summary = summaries.join(" ");
}

function collapseActivityForDisplay(items) {
  const collapsed = [];
  (items || []).forEach((item) => {
    const summary = String(item.summary || "");
    if (summary.startsWith("Valve pulse finished")) return;
    if (summary.includes("water level in container 1 settled")) return;
    const kinds = inferActivityKinds(item);
    const next = Object.assign({}, item, { kinds: kinds });
    if (collapsed.length) {
      const prev = collapsed[collapsed.length - 1];
      const prevTs = Date.parse(prev.t);
      const nextTs = Date.parse(next.t);
      const close = !Number.isNaN(prevTs) && !Number.isNaN(nextTs) && Math.abs(prevTs - nextTs) <= 20000;
      const sameRule = prev.rule_id != null && prev.rule_id === next.rule_id;
      if (sameRule && close) {
        mergeDisplayItems(prev, next);
        return;
      }
    }
    collapsed.push(next);
  });
  const tightened = [];
  collapsed.forEach((item) => {
    if (tightened.length) {
      const prev = tightened[tightened.length - 1];
      const prevTs = Date.parse(prev.t);
      const nextTs = Date.parse(item.t);
      const close = !Number.isNaN(prevTs) && !Number.isNaN(nextTs) && Math.abs(prevTs - nextTs) <= 20000;
      if (prev.rule_id === item.rule_id && prev.summary === item.summary && close) {
        mergeDisplayItems(prev, item);
        return;
      }
    }
    tightened.push(item);
  });
  return tightened;
}

function activityLegend() {
  const legend = el("ul", { class: "rule-legend", "aria-label": "Rule activity key" });
  LEGEND_KINDS.forEach((kind) => {
    const item = el("li");
    item.append(activityIcon(kind), el("span", { text: ACTIVITY_LABELS[kind] }));
    legend.append(item);
  });
  return legend;
}

function ruleActivitySection(doc) {
  const section = el("section", { class: "section" });
  const head = el("div", { class: "section-head" });
  head.append(el("h2", { text: "Rule activity" }));
  const detailsToggle = el("label", { class: "rule-details-toggle" });
  const checkbox = el("input", { type: "checkbox", id: "rule-details-toggle" });
  detailsToggle.append(checkbox, document.createTextNode(" Show full details"));
  head.append(detailsToggle);
  section.append(
    head,
    el("p", {
      class: "note",
      text: "Each plant action as a short icon and label, in " + PAGE_TZ_LABEL + ". Hover a row for the full rule note.",
    }),
    activityLegend()
  );
  const list = el("ol", { class: "rule-feed panel" });
  const items = collapseActivityForDisplay(doc.rule_activity || []);
  if (!items.length) {
    list.append(el("li", { class: "rule-feed-empty" }, [el("span", { text: "No rule activity in the last 48 hours." })]));
  }
  items.forEach((item) => {
    const kinds = displayKinds(item.kinds);
    const labels = kinds.map((kind) => ACTIVITY_LABELS[kind] || item.label || "Rule activity");
    const detail = [item.badge || "Sewage plant", item.summary || ""].filter(Boolean).join(" — ");
    const row = el("li", {
      class: "rule-feed-row",
      title: detail,
    });
    row.append(el("time", { datetime: item.t, text: formatWhenSeconds(item.t) }));
    const chips = el("div", { class: "rule-chips" });
    kinds.forEach((kind, index) => {
      const chip = el("span", { class: "rule-chip rule-chip-" + kind });
      chip.append(activityIcon(kind), el("span", { class: "rule-chip-label", text: labels[index] }));
      chips.append(chip);
    });
    row.append(chips);
    const extra = el("div", { class: "rule-feed-details" });
    extra.append(el("span", { class: "rule-badge", text: item.badge || "Sewage plant" }));
    extra.append(el("p", { class: "rule-summary", text: item.summary || "" }));
    row.append(extra);
    list.append(row);
  });
  section.append(list);
  checkbox.addEventListener("change", () => {
    section.classList.toggle("show-rule-details", checkbox.checked);
  });
  return section;
}

function rulesGuideSection(doc) {
  const section = el("section", { class: "section" });
  const details = el("details", { class: "panel rules-guide" });
  details.append(el("summary", { text: "How the rules work" }));
  const guide = doc.rules_guide || [];
  if (!guide.length) {
    details.append(el("p", { class: "quiet", text: "The rule guide is not in this reading." }));
  }
  guide.forEach((rule) => {
    const block = el("article", { class: "rule-guide-item" });
    block.append(el("h3", { text: rule.badge || ("Rule " + rule.id) }));
    block.append(el("p", { text: rule.summary || "" }));
    details.append(block);
  });
  section.append(details);
  return section;
}

function timelineList(doc) {
  const list = el("ol", { class: "activity panel sewage-timeline" });
  const items = (doc.timeline || []).slice().reverse();
  if (!items.length) {
    list.append(el("li", {}, [el("span", { text: "No sewage events in the last 48 hours." })]));
    return list;
  }
  items.forEach((item) => {
    const row = el("li", { class: "kind-" + (item.kind || "event") });
    let summary = item.summary || item.kind;
    if (item.kind === "water_high") summary = "Water level in container 1 went high";
    else if (item.kind === "water_low") summary = "Water level in container 1 went low";
    else if (item.kind === "valve_pumping") {
      summary = "Valve switched to pumping: air into the container 1 airlift, lifting water across into container 2";
    } else if (item.kind === "valve_aeration") {
      summary = "Valve switched to aeration: air bubbling into container 1 only, with no transfer to container 2";
    } else if (item.kind === "agitation_start") summary = "Agitation cycle started in container 1";
    else if (item.kind === "agitation_stop") summary = "Agitation cycle ended in container 1";
    if (item.kind === "compressor_run" && item.running) {
      summary = "Compressor running for " + durationSince(item.start, item.duration_seconds);
    }
    row.append(el("span", { text: summary }));
    row.append(el("time", { datetime: item.t || item.start, text: formatWhen(item.t || item.start) }));
    list.append(row);
  });
  return list;
}

function renderMissing(message) {
  const app = document.getElementById("app");
  app.replaceChildren(
    el("div", { class: "banner" }, [
      el("strong", { text: "Sewage readings are not available yet. " }),
      message || "The poller has not published sewage.json. The heat pump pages are unaffected.",
    ])
  );
  updateBadge(null, true);
}

function render(doc) {
  const app = document.getElementById("app");
  app.replaceChildren();
  if (!doc || doc.available === false) {
    renderMissing("Hubitat sewage polling is off, or the first read has not succeeded.");
    return;
  }

  if (doc.sample) {
    app.append(
      el("div", { class: "banner" }, [
        el("strong", { text: "Sample reading. " }),
        "This is preview data so the page can be opened before the Mac has polled Hubitat. The poller replaces it when sewage polling is enabled.",
      ])
    );
  } else if (isStale(doc.updated, state.live ? 120000 : undefined)) {
    app.append(
      el("div", { class: "banner stale", role: "alert" }, [
        el("strong", { text: "Sewage readings are stale. " }),
        ageText(doc.updated) + ".",
      ])
    );
  }

  if (doc.warnings && doc.warnings.valve_conflict) {
    app.append(
      el("div", { class: "banner fault", role: "alert" }, [
        el("strong", { text: "Fault: both valve actuators are on. " }),
        "Sewage bubbles 1 (421) and Sewage bubbles 2 (461) must never be on at the same time.",
      ])
    );
  } else if (doc.warnings && doc.warnings.compressor_long_run) {
    app.append(
      el("div", { class: "banner" }, [
        el("strong", { text: "Unusual compressor run. " }),
        "The sewage compressor has been running for more than 12 hours.",
      ])
    );
  }

  const lead = el("p", { class: "lead" });
  const water = waterLabel((doc.water || {}).level).toLowerCase();
  const mode = (doc.valve || {}).moving ? "moving" : valveLabel((doc.valve || {}).position).toLowerCase();
  const comp = (doc.compressor || {}).running ? "running" : "off";
  lead.textContent =
    "The water in container 1 is " + water + ". The valve is " + mode + ". The compressor is " + comp + ".";
  app.append(lead);
  app.append(statusCards(doc));

  const figure = el("figure", { class: "panel sewage-plant" });
  figure.innerHTML = plantSvg(doc);
  figure.append(
    el("figcaption", {
      class: "caption",
      text: "Container 1 holds the float switch. In pumping mode the compressor blows air into the airlift in container 1, which lifts water across into container 2. In aeration mode the compressor bubbles air into container 1 only, with no transfer to container 2.",
    })
  );
  app.append(el("section", { class: "section" }, [el("div", { class: "section-head" }, [el("h2", { text: "Plant" })]), figure]));

  const relay = el("p", {
    class: "quiet",
    text:
      "Actuator relays: aeration / valve 1 (421) " +
      (((doc.valve || {}).aeration_relay) || "unknown") +
      " sends air into container 1 only, pumping / valve 2 (461) " +
      (((doc.valve || {}).pumping_relay) || "unknown") +
      " sends air into the container 1 airlift. Agitation switch: " +
      ((doc.agitation || {}).active ? "on" : (doc.agitation || {}).switch === "off" ? "off" : "unknown") +
      ".",
  });
  app.append(relay);

  app.append(ruleNowBanner(doc));
  app.append(ruleActivitySection(doc));
  app.append(rulesGuideSection(doc));

  app.append(
    el("section", { class: "section" }, [
      el("div", { class: "section-head" }, [el("h2", { text: "Last 48 hours" })]),
      el("p", {
        class: "note",
        text: "Container 1 float high and low, valve changes, agitation, and compressor runs, in " + PAGE_TZ_LABEL + ". The last pump-down is the time from high water to low water in container 1.",
      }),
      timelineList(doc),
    ])
  );
  updateBadge(doc, true);
}

async function loadSewage() {
  const response = await fetch("data/sewage.json", { cache: "no-store" });
  if (response.status === 404) return null;
  if (!response.ok) throw new Error("Could not load data/sewage.json");
  return response.json();
}

async function detectLive() {
  try {
    const latest = await loadJson("data/latest.json");
    state.live = Boolean(latest.live_interval_seconds);
    state.intervalMs = state.live ? Math.max(10, latest.live_interval_seconds) * 1000 : 60000;
  } catch (error) {
    state.live = false;
    state.intervalMs = 60000;
  }
}

async function refresh() {
  try {
    const doc = await loadSewage();
    if (!doc) {
      renderMissing();
      return;
    }
    state.lastUpdated = doc.updated;
    render(doc);
  } catch (error) {
    updateBadge(null, false);
    const app = document.getElementById("app");
    if (!app.querySelector(".sewage-plant")) {
      renderMissing(error.message);
    }
  }
}

function schedule() {
  if (state.timer) clearInterval(state.timer);
  state.timer = setInterval(() => {
    if (document.hidden) return;
    refresh();
  }, state.intervalMs);
}

async function main() {
  await detectLive();
  await refresh();
  schedule();
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) refresh();
  });
}

main();
