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

function ruleActivitySection(doc) {
  const section = el("section", { class: "section" });
  section.append(
    el("div", { class: "section-head" }, [el("h2", { text: "Rule activity" })]),
    el("p", {
      class: "note",
      text: "Each Hubitat sewage rule as it fired, in " + PAGE_TZ_LABEL + ". Closely spaced commands from the same rule are shown as one entry.",
    })
  );
  const list = el("ol", { class: "rule-feed panel" });
  const items = doc.rule_activity || [];
  if (!items.length) {
    list.append(el("li", {}, [el("span", { text: "No rule activity in the last 48 hours." })]));
  }
  items.forEach((item) => {
    const row = el("li");
    const head = el("div", { class: "rule-feed-head" });
    head.append(el("span", { class: "rule-badge", text: item.badge || "Sewage plant" }));
    head.append(el("time", { datetime: item.t, text: formatWhenSeconds(item.t) }));
    row.append(head);
    row.append(el("p", { class: "rule-summary", text: item.summary || "" }));
    list.append(row);
  });
  section.append(list);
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
