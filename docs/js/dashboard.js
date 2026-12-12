/* Dashboard: status, readings, and the time-range graphs. */

const RANGES = [
  { id: "24h", label: "24 hours", file: "data/series-24h.json" },
  { id: "7d", label: "7 days", file: "data/series-7d.json" },
  { id: "30d", label: "30 days", file: "data/series-30d.json" },
];

const GROUP_TITLES = {
  temperature: "Temperatures",
  operation: "What the pump is doing",
  setting: "Settings",
  hours: "Running totals",
  power: "Power",
  other: "Other registers",
};

const charts = {};
const seriesCache = {};

function destroyChart(id) {
  if (charts[id]) {
    charts[id].destroy();
    delete charts[id];
  }
}

function dataset(points, key, label, color, extra) {
  return Object.assign(
    {
      label,
      data: points.map((point) => ({
        x: Date.parse(point.t),
        y: point._gap ? null : point[key],
      })),
      borderColor: color,
      backgroundColor: color,
      pointRadius: 0,
      borderWidth: 2,
      spanGaps: false,
      tension: 0.25,
    },
    extra || {}
  );
}

function mountChart(id, config) {
  destroyChart(id);
  const canvas = document.getElementById(id);
  if (!canvas || typeof Chart === "undefined") return;
  charts[id] = new Chart(canvas, config);
}

function lineOptions() {
  return {
    responsive: true,
    maintainAspectRatio: false,
    interaction: { mode: "index", intersect: false },
    scales: baseScales(false),
  };
}

function timeOptions(duty, legend) {
  const scales = baseScales(duty);
  scales.y.min = 0;
  scales.y.max = 1;
  scales.y.ticks.stepSize = duty ? 0.5 : 1;
  return {
    responsive: true,
    maintainAspectRatio: false,
    interaction: { mode: "index", intersect: false },
    plugins: { legend: { display: Boolean(legend) } },
    scales,
  };
}

function renderCharts(doc) {
  const duty = doc.binary === "duty";
  const points = withGaps(doc.points || [], doc.break_gap_seconds || 900);
  const note = document.getElementById("range-note");
  note.textContent = duty
    ? "On this view the on/off bands show the share of each period the output was on."
    : "Each point is one reading from the poller.";

  mountChart("c-brine", {
    type: "line",
    data: {
      datasets: [
        dataset(points, "brine_in", "Brine in", "#1e4f78"),
        dataset(points, "brine_out", "Brine out", "#6fa0c4"),
      ],
    },
    options: lineOptions(),
  });

  const carrierScales = baseScales(false);
  carrierScales.y1 = {
    position: "right",
    title: { display: true, text: "Difference °C" },
    grid: { drawOnChartArea: false },
  };
  mountChart("c-carrier", {
    type: "line",
    data: {
      datasets: [
        dataset(points, "hc_forward", "Forward", "#b85c2c"),
        dataset(points, "hc_return", "Return", "#e0a06a"),
        dataset(points, "hc_delta", "Difference", "#5c3b2e", { yAxisID: "y1", borderDash: [4, 3] }),
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      scales: carrierScales,
    },
  });

  const hotSets = [dataset(points, "hot_gas", "Hot gas", "#9c2432")];
  if (seriesHas(points, "ww_top")) hotSets.push(dataset(points, "ww_top", "Hot water, top", "#1a6874"));
  if (seriesHas(points, "ww_mid")) hotSets.push(dataset(points, "ww_mid", "Hot water, middle", "#8ec4cc"));
  mountChart("c-hot", { type: "line", data: { datasets: hotSets }, options: lineOptions() });

  const outSets = [];
  if (seriesHas(points, "outdoor")) outSets.push(dataset(points, "outdoor", "Outdoor", "#3d6b4f"));
  if (seriesHas(points, "rad_return")) outSets.push(dataset(points, "rad_return", "Radiator return", "#8a5a2a"));
  if (seriesHas(points, "rad_forward")) outSets.push(dataset(points, "rad_forward", "Radiator forward", "#c49a6c"));
  mountChart("c-out", { type: "line", data: { datasets: outSets }, options: lineOptions() });

  const band = (id, key, color, ticks) => {
    const options = timeOptions(duty);
    if (ticks) options.scales.y.ticks.callback = ticks;
    mountChart(id, {
      type: "line",
      data: {
        datasets: [
          dataset(points, key, key, color, {
            backgroundColor: color + "33",
            fill: "origin",
            stepped: "before",
            tension: 0,
          }),
        ],
      },
      options,
    });
  };
  band("c-comp", "compressor", "#1c6b4a", null);
  band("c-valve", "valve", "#1e4f78", (value) => {
    if (value === 0) return "Heating";
    if (value === 1) return "Hot water";
    return duty ? Math.round(value * 100) + "%" : "";
  });

  mountChart("c-pumps", {
    type: "line",
    data: {
      datasets: [
        dataset(points, "pump_cold", "Ground source", "#1e4f78", { stepped: "before", tension: 0, fill: false }),
        dataset(points, "pump_heat", "Heat circuit", "#1c6b4a", { stepped: "before", tension: 0 }),
        dataset(points, "pump_rad", "Radiator", "#b85c2c", { stepped: "before", tension: 0 }),
      ],
    },
    options: timeOptions(duty, true),
  });

  destroyChart("c-grid");
  const gridPanel = document.getElementById("grid-panel");
  gridPanel.replaceChildren();
  gridPanel.hidden = !seriesHas(points, "grid_w");
  if (!gridPanel.hidden) {
    gridPanel.append(
      el("figcaption", { text: "Grid draw (whole house)" }),
      el("div", { class: "chart-box" }, [el("canvas", { id: "c-grid" })]),
      el("p", { class: "caption", text: "Live watts at the mains from the Smappee, with the 3-phase current on the right. Kept on this Mac only; it is not published." })
    );
    const gridScales = baseScales(false);
    gridScales.y.title = { display: true, text: "W" };
    gridScales.y1 = { position: "right", title: { display: true, text: "A (3 phases)" }, grid: { drawOnChartArea: false } };
    mountChart("c-grid", {
      type: "line",
      data: {
        datasets: [
          dataset(points, "grid_w", "Grid draw (W)", "#8a3b12"),
          dataset(points, "grid_a", "Current (A)", "#8a8fa0", { yAxisID: "y1", borderDash: [4, 3] }),
        ],
      },
      options: { responsive: true, maintainAspectRatio: false, interaction: { mode: "index", intersect: false }, scales: gridScales },
    });
  }

  destroyChart("c-power");
  const power = document.getElementById("power-panel");
  power.replaceChildren();
  if (!doc.power_configured) {
    power.append(
      el("h3", { text: "Power" }),
      el("p", {
        text: "The power counter is reading 0 W. It is not configured on the gateway, so there is nothing to plot.",
      })
    );
  } else {
    power.append(el("h3", { text: "Power" }), el("div", { class: "chart-box" }, [el("canvas", { id: "c-power" })]));
    const powerScales = baseScales(false);
    powerScales.y.title = { display: true, text: "W" };
    mountChart("c-power", {
      type: "line",
      data: { datasets: [dataset(points, "power_w", "Power", "#1c6b4a")] },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: { mode: "index", intersect: false },
        scales: powerScales,
      },
    });
  }
}

function readingsTable(latest) {
  const table = el("table", { class: "readings" });
  table.append(
    el("thead", {}, [
      el("tr", {}, [el("th", { text: "Reading" }), el("th", { text: "Register" }), el("th", { class: "num", text: "Value" })]),
    ])
  );
  const body = el("tbody");
  const buckets = new Map();
  (latest.readings || []).forEach((row) => {
    const name = row.group || "other";
    if (!buckets.has(name)) buckets.set(name, []);
    buckets.get(name).push(row);
  });
  const groups = ["temperature", "operation", "setting", "hours", "power", "other"]
    .filter((name) => buckets.has(name))
    .map((name) => ({ name, rows: buckets.get(name) }));
  groups.forEach((group) => {
    body.append(el("tr", { class: "group" }, [el("th", { colspan: "3", text: GROUP_TITLES[group.name] || group.name })]));
    group.rows.forEach((row) => {
      body.append(
        el("tr", {}, [
          el("td", { text: row.label }),
          el("td", { class: "id", text: row.id }),
          el("td", { class: "num", text: row.display }),
        ])
      );
    });
  });
  table.append(body);
  return table;
}

function boostBlock(latest) {
  const block = el("div");
  const minutes = Number(latest.boost_minutes || 0);
  const href = window.H66_SITE && window.H66_SITE.boostHref;
  if (minutes > 0) {
    block.append(el("p", { class: "value", text: "Boost active, " + minutes + " min left" }));
  } else {
    block.append(el("p", { class: "value", text: "No boost" }));
  }
  if (href) {
    block.append(
      el("a", { class: "link-button", href, rel: "noopener noreferrer", text: window.H66_SITE.boostLabel || "Open the boost switch" })
    );
  } else {
    block.append(
      el("p", {
        class: "detail",
        text: "There is no boost control on this page. A HomeKit switch would live on Hubitat, not here.",
      })
    );
  }
  return block;
}

const state = { live: false, intervalMs: 60000, alarms: null, events: null, ticks: 0, lastUpdated: null, timer: null, range: "24h" };

function readingById(latest, id) {
  return (latest.readings || []).find((r) => r.id === id) || null;
}

function readingText(latest, id) {
  const r = readingById(latest, id);
  return r && r.display ? r.display : "—";
}

function renderTempStrip(latest) {
  const strip = document.getElementById("temp-strip");
  if (!strip) return;
  const delta = latest.heat_carrier_delta != null ? Number(latest.heat_carrier_delta).toFixed(1) + " K" : "—";
  const wideGap = latest.heat_carrier_delta != null && Number(latest.heat_carrier_delta) >= 15;
  const pill = (lbl, val, cls) =>
    el("span", { class: "pill" + (cls ? " " + cls : "") }, [
      el("span", { class: "lbl", text: lbl }),
      el("span", { class: "val", text: val }),
    ]);
  const modeLabel = latest.mode === "hot_water" ? "Hot water" : latest.mode === "heating" ? "Heating" : "—";
  const compLabel = latest.compressor === "running" ? "Comp ON" : "Comp idle";
  const wrap = el("div", { class: "wrap" }, [
    pill("Flow", readingText(latest, "0004"), "hot"),
    pill("Return", readingText(latest, "0003"), ""),
    pill("Gap", delta, wideGap ? "warn" : ""),
    pill("Tank", readingText(latest, "0009"), "hot"),
    pill("Outdoor", readingText(latest, "0007"), ""),
    ...(latest.grid ? [pill("Grid", formatWatts(latest.grid.watts), "")] : []),
    el("span", {
      class: "pill meta",
      text: compLabel + " · " + modeLabel + " · " + formatWhen(latest.updated),
    }),
  ]);
  strip.replaceChildren(wrap);
}

function renderTempCards(latest) {
  const temps = el("div", { class: "cards" });
  const delta = latest.heat_carrier_delta != null ? Number(latest.heat_carrier_delta).toFixed(1) + " K gap" : "";
  const wideGap = latest.heat_carrier_delta != null && Number(latest.heat_carrier_delta) >= 15;
  temps.append(
    el("article", { class: "card" + (wideGap ? " hot" : "") }, [
      el("p", { class: "kicker", text: "Flow temp" }),
      el("p", { class: "value", text: readingText(latest, "0004") }),
      el("p", { class: "detail", text: delta || "Heat carrier forward" }),
    ]),
    el("article", { class: "card" }, [
      el("p", { class: "kicker", text: "Return temp" }),
      el("p", { class: "value", text: readingText(latest, "0003") }),
      el("p", { class: "detail", text: "Radiator return " + readingText(latest, "0001") }),
    ]),
    el("article", { class: "card hot" }, [
      el("p", { class: "kicker", text: "Hot water tank" }),
      el("p", { class: "value", text: readingText(latest, "0009") }),
      el("p", { class: "detail", text: "Setpoint " + readingText(latest, "0111") }),
    ]),
    el("article", { class: "card" }, [
      el("p", { class: "kicker", text: "Outdoor" }),
      el("p", { class: "value", text: readingText(latest, "0007") }),
      el("p", { class: "detail", text: "Brine " + readingText(latest, "0005") + " / " + readingText(latest, "0006") }),
    ])
  );
  return temps;
}

// Live grid draw from the Smappee at the mains. Only the local live server sends it;
// the published copy of the page has no "grid" key, so no card is drawn there.
function renderGridCard(latest) {
  if (!state.live && !latest.grid) return null;
  const grid = latest.grid;
  const card = el("article", { class: "card grid-card" + (grid ? "" : " stale"), id: "grid-draw" });
  card.append(el("p", { class: "kicker", text: "Grid draw" }));
  if (!grid) {
    card.append(
      el("p", { class: "value", id: "grid-draw-value", text: "—" }),
      el("p", { class: "detail", text: "The Smappee did not answer on the last poll." })
    );
    return card;
  }
  card.append(
    el("p", { class: "value", id: "grid-draw-value", text: formatWatts(grid.watts) }),
    el("p", { class: "detail", text: formatKw(grid.watts) + " · " + formatAmps(grid.amps) + " total across 3 phases" + (grid.volts != null ? " · " + Math.round(grid.volts) + " V" : "") })
  );
  const phases = grid.phases || [];
  if (phases.length) {
    card.append(
      el("p", { class: "detail", text: phases.map((ph, i) => "L" + (i + 1) + " " + formatAmps(ph.amps) + " / " + formatWatts(ph.watts)).join("  ·  ") }),
      el("p", { class: "detail", text: "Whole house, measured by the Smappee at the mains, so the heat pump is part of this." })
    );
  }
  return card;
}

function renderTop(latest, alarms) {
  const top = document.getElementById("live-top");
  top.replaceChildren();
  if (latest.sample) {
    top.append(
      el("div", { class: "banner" }, [
        el("strong", { text: "Sample reading. " }),
        "Captured " + formatWhen(latest.updated) + " " + PAGE_TZ_LABEL + ", from one saved gateway page. Not a live reading. The poller replaces this when it publishes.",
      ])
    );
  } else if (isStale(latest.updated, state.live ? 120000 : undefined)) {
    top.append(
      el("div", { class: "banner stale", role: "alert" }, [
        el("strong", { text: "Readings are stale. " }),
        ageText(latest.updated) + (state.live ? ". The poller has not read the heat pump for more than 2 minutes. The gateway or the Mac may be offline." : ". The poller has not published for more than 20 minutes. The gateway may be offline."),
      ])
    );
  }

  const trip = lastHighPressure(alarms);
  const alarmOn = latest.status && latest.status.alarm_active;
  const cards = el("div", { class: "cards" });
  const gridCard = renderGridCard(latest);
  if (gridCard) cards.append(gridCard);
  cards.append(
    el("article", { class: "card " + (latest.compressor === "running" ? "ok" : "") }, [
      el("p", { class: "kicker", text: "Compressor" }),
      el("p", { class: "value", text: latest.compressor === "running" ? "Running" : "Idle" }),
    ])
  );
  const modeClass = latest.mode === "hot_water" ? "hot" : latest.mode === "heating" ? "heat" : "";
  cards.append(
    el("article", { class: "card " + modeClass }, [
      el("p", { class: "kicker", text: "Diverter valve" }),
      el("p", { class: "value", text: latest.mode === "hot_water" ? "Hot water" : latest.mode === "heating" ? "Heating" : "Unknown" }),
    ])
  );
  cards.append(
    el("article", { class: "card " + (alarmOn ? "alarm" : "ok") }, [
      el("p", { class: "kicker", text: "Alarm" }),
      el("p", {
        class: "value",
        text: alarmOn ? latest.status.alarm_description || "Alarm" : "Clear",
      }),
      alarmOn && latest.status.alarm_code != null
        ? el("p", { class: "detail", text: "Code " + latest.status.alarm_code })
        : el("p", { class: "detail", text: "No active alarm" }),
    ])
  );
  const tripCard = el("article", { class: "card" + (trip && trip.active ? " alarm" : "") });
  tripCard.append(el("p", { class: "kicker", text: "Last high-pressure trip" }));
  if (!trip) {
    tripCard.append(el("p", { class: "value", text: "None recorded" }), el("p", { class: "detail", text: "Since polling started" }));
  } else {
    tripCard.append(
      el("p", { class: "value", text: formatWhen(trip.t) }),
      el("p", {
        class: "detail",
        text: (trip.active ? "Still active. " : "Cleared. ") + (humanDuration(trip.compressor_run_seconds) ? "Compressor ran " + humanDuration(trip.compressor_run_seconds) + "." : ""),
      })
    );
  }
  cards.append(tripCard);

  const boostCard = el("article", { class: "card" + (Number(latest.boost_minutes) > 0 ? " hot" : "") });
  boostCard.append(el("p", { class: "kicker", text: "Extra hot water" }));
  boostCard.append(boostBlock(latest));
  cards.append(boostCard);

  const updated = el("article", { class: "card" });
  updated.append(el("p", { class: "kicker", text: "Data" }));
  if (latest.sample) {
    updated.append(el("p", { class: "value", text: "Sample" }), el("p", { class: "detail", text: formatWhen(latest.updated) + " Prague" }));
  } else {
    updated.append(
      el("p", { class: "value", text: ageText(latest.updated).replace("Updated ", "") }),
      el("p", { class: "detail", text: formatWhen(latest.updated) + " Prague" })
    );
  }
  cards.append(updated);
  top.append(cards);
  top.append(renderTempCards(latest));
  renderTempStrip(latest);

  const lead = el("p", { class: "lead", text: describe(latest) });
  top.append(lead);
  if (trip) {
    const extra = el("p", { class: "quiet" });
    extra.append("Last high-pressure trip " + formatWhen(trip.t) + ". " + runSentence(trip) + " ");
    extra.append(el("a", { href: "alarms.html", text: "Open the alarm log." }));
    top.append(extra);
  }
  const clock = latest.status && latest.status.system_time ? " Controller clock " + latest.status.system_time + "." : "";
  const uptime = latest.status && latest.status.uptime ? " Gateway uptime " + latest.status.uptime + "." : "";
  const sets = latest.status && latest.status.set_count != null ? " Gateway setting-count " + latest.status.set_count + " (a read-only poller should not make this rise)." : "";
  top.append(el("p", { class: "quiet", text: (latest.status.controller || "Rego 600") + " · gateway " + (latest.status.version || "unknown") + "." + clock + uptime + sets }));

}

function runsStatusCard(title, info, idleText) {
  const running = info && info.running;
  const card = el("article", { class: "card " + (running ? "ok" : "") });
  card.append(el("p", { class: "kicker", text: title }));
  card.append(el("p", { class: "value", text: running ? "Running" : "Idle" }));
  if (running) {
    const since = info.since_seen === false ? "at least since " : "since ";
    const mins = secondsText((Date.now() - Date.parse(info.since)) / 1000);
    card.append(el("p", { class: "detail", text: since + formatClock(info.since) + " (" + mins + ")" }));
  } else {
    card.append(el("p", { class: "detail", text: idleText }));
  }
  return card;
}

function hoursCell(value) {
  return el("td", { class: "num", text: hoursText(value) });
}

function renderRuns(runs) {
  const section = document.getElementById("runs-section");
  section.replaceChildren();
  section.append(
    el("div", { class: "section-head" }, [el("h2", { text: "Compressor & immersion runs" })]),
    el("p", { class: "note", text: "Run times only, in " + PAGE_TZ_LABEL + ". The pump's power and energy counters are not set up, so no energy is shown or estimated." })
  );
  if (!runs) {
    section.append(el("p", { class: "quiet", text: "No run data yet." }));
    return;
  }
  const cards = el("div", { class: "cards" });
  const comp = runs.status.compressor;
  const imm = runs.status.immersion;
  cards.append(
    runsStatusCard("Compressor", comp, "Not running"),
    runsStatusCard("Immersion (add heat)", imm, "Off")
  );
  const compDetail = comp.running && comp.valve ? el("p", { class: "detail", text: "On " + comp.valve }) : null;
  if (compDetail) cards.children[0].append(compDetail);
  if (imm.running) {
    const steps = [imm.step1 ? "step 1" : null, imm.step2 ? "step 2" : null].filter(Boolean).join(" + ");
    cards.children[1].append(el("p", { class: "detail", text: steps ? "Now: " + steps : "Add heat on" }));
  }
  section.append(cards);

  const hours = el("table", { class: "readings runs-hours" });
  hours.append(
    el("thead", {}, [
      el("tr", {}, [
        el("th", { text: "Run hours" }),
        el("th", { class: "num", text: "Compressor" }),
        el("th", { class: "num", text: "of which heating" }),
        el("th", { class: "num", text: "of which hot water" }),
        el("th", { class: "num", text: "Immersion" }),
        el("th", { class: "num", text: "Combined" }),
      ]),
    ])
  );
  const hb = el("tbody");
  [["Last 24 hours", runs.summary.last_24h], ["Last 7 days", runs.summary.last_7d]].forEach(([label, row]) => {
    hb.append(
      el("tr", {}, [
        el("td", { text: label }),
        hoursCell(row.compressor_h),
        hoursCell(row.compressor_heating_h),
        hoursCell(row.compressor_hot_water_h),
        hoursCell(row.immersion_h),
        hoursCell(row.combined_h),
      ])
    );
  });
  hours.append(hb);
  section.append(el("div", { class: "panel scroll" }, [hours]));
  const life = runs.lifetime_h || {};
  section.append(
    el("p", {
      class: "quiet",
      text:
        "Combined is compressor hours plus immersion hours added together. Since the pump was installed, the Rego counters read " +
        hoursText(life.compressor) + " compressor and " + hoursText(life.immersion) + " add heat.",
    })
  );

  const table = el("table", { class: "readings runs-table" });
  table.append(
    el("thead", {}, [
      el("tr", {}, [
        el("th", { text: "Start" }),
        el("th", { text: "Stop" }),
        el("th", { class: "num", text: "Duration" }),
        el("th", { text: "Unit" }),
        el("th", { text: "Mode / step" }),
      ]),
    ])
  );
  const body = el("tbody");
  const list = runs.runs || [];
  if (!list.length) {
    body.append(el("tr", {}, [el("td", { colspan: "5", text: "No runs recorded yet." })]));
  }
  list.forEach((run) => {
    const seconds = run.running ? Math.max(run.duration_seconds, (Date.now() - Date.parse(run.start)) / 1000) : run.duration_seconds;
    const startText = (run.start_seen ? "" : "≈ ") + formatWhenSeconds(run.start);
    const stopText = run.running ? "Running" : (run.stop_estimated ? "≈ " : "") + formatWhenSeconds(run.stop);
    const attrs = {};
    if (!run.start_seen) attrs.title = "The poller did not see this run start, so the start is the first time it saw it on.";
    if (run.stop_estimated) attrs.title = "The poller lost contact, so the stop time is the last time it saw the unit on.";
    body.append(
      el("tr", { class: run.running ? "running" : "" }, [
        el("td", { text: startText, title: attrs.title }),
        el("td", { text: stopText }),
        el("td", { class: "num", text: secondsText(seconds) }),
        el("td", { text: run.unit === "compressor" ? "Compressor" : "Immersion" }),
        el("td", { text: run.detail }),
      ])
    );
  });
  table.append(body);
  section.append(
    el("div", { class: "section-head" }, [el("h3", { text: "Recent runs (newest first)" })]),
    el("div", { class: "panel scroll" }, [table])
  );
}

function renderReadings(latest) {
  const readings = document.getElementById("readings-section");
  readings.replaceChildren(
    el("div", { class: "section-head" }, [el("h2", { text: "Live readings" })]),
    el("p", { class: "note", text: "Sensors that read about −48 °C are not fitted, and they are hidden. Power is hidden while it reads 0." }),
    el("div", { class: "panel" }, [readingsTable(latest)])
  );
}

function renderActivity(events) {
  const list = document.getElementById("activity-list");
  if (!list) return;
  list.replaceChildren();
  const recent = (events.events || []).slice(-12).reverse();
  if (!recent.length) {
    list.append(el("li", {}, [el("span", { text: "No changes recorded yet." })]));
  }
  recent.forEach((event) => {
    const row = el("li");
    row.append(el("span", { text: event.summary || event.kind }));
    row.append(el("time", { datetime: event.t, text: formatWhen(event.t) }));
    list.append(row);
  });
}

function setBadge(kind, text) {
  const badge = document.getElementById("live-badge");
  if (!badge) return;
  badge.className = "live-badge " + kind;
  badge.textContent = text;
}

function updateBadge(latest, ok) {
  const intervalText = Math.round(state.intervalMs / 1000) + " s";
  if (!ok) {
    setBadge("bad", state.live ? "Live · connection lost, retrying" : "Could not refresh, retrying");
    return;
  }
  if (state.live) {
    const age = ageMillis(latest.updated);
    if (age > 120000) setBadge("warn", "Live · readings " + Math.round(age / 60000) + " min old");
    else setBadge("live", "Live · " + Math.round((latest.live_interval_seconds || 15)) + " s");
  } else if (isStale(latest.updated)) {
    setBadge("warn", "Published copy · stale, checked every " + intervalText);
  } else {
    setBadge("static", "Published copy · refreshed about every 10 min");
  }
}

function render(latest, alarms, events, runs) {
  const app = document.getElementById("app");
  app.replaceChildren();
  state.alarms = alarms;
  state.events = events;
  app.append(
    el("div", { id: "live-top" }),
    el("section", { class: "section", id: "readings-section" }),
    el("section", { class: "section", id: "runs-section" })
  );
  renderTop(latest, alarms);
  renderRuns(runs);
  renderReadings(latest);
  updateBadge(latest, true);

  const graphs = el("section", { class: "section", id: "graphs" });
  const switcher = el("div", { class: "switch", role: "group", "aria-label": "Time range" });
  RANGES.forEach((range) => {
    switcher.append(
      el("button", {
        type: "button",
        text: range.label,
        "data-range": range.id,
        "aria-pressed": range.id === "24h" ? "true" : "false",
      })
    );
  });
  graphs.append(
    el("div", { class: "section-head" }, [el("h2", { text: "Graphs" }), switcher]),
    el("p", { class: "note", id: "range-note", text: "" })
  );
  const grid = el("div", { class: "chart-grid" });
  const figure = (title, canvasId, wide, caption, slim) => {
    const box = el("div", { class: slim ? "chart-box slim" : "chart-box" }, [el("canvas", { id: canvasId })]);
    const node = el("figure", { class: "chart" + (wide ? " wide" : "") }, [el("figcaption", { text: title }), box]);
    if (caption) node.append(el("p", { class: "caption", text: caption }));
    return node;
  };
  grid.append(
    figure("Brine in and out", "c-brine", false),
    figure("Outdoor and radiator return", "c-out", false),
    figure(
      "Heat carrier forward, return, and the difference",
      "c-carrier",
      true,
      "Forward minus return. A wide gap while the pumps are running means the water is moving slowly, which is a common way into a high-pressure trip."
    ),
    figure("Hot gas and hot water", "c-hot", true),
    figure("Compressor", "c-comp", true, "", true),
    figure("Diverter valve", "c-valve", true, "Heating is the low line. Hot water is the high line.", true),
    figure("Pumps", "c-pumps", true, "Ground-source pump, heat-circuit pump, and radiator pump.", true),
    el("figure", { class: "chart wide", id: "grid-panel", hidden: "" }),
    el("figure", { class: "chart wide", id: "power-panel" })
  );
  graphs.append(grid);
  app.append(graphs);

  const activity = el("section", { class: "section" });
  activity.append(el("div", { class: "section-head" }, [el("h2", { text: "Recent activity" })]));
  activity.append(el("ol", { class: "activity panel", id: "activity-list" }));
  app.append(activity);
  renderActivity(events);

  switcher.addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (!button) return;
    switcher.querySelectorAll("button").forEach((item) => item.setAttribute("aria-pressed", item === button ? "true" : "false"));
    showRange(button.getAttribute("data-range"));
  });
  showRange("24h");
}

async function showRange(id) {
  const range = RANGES.find((item) => item.id === id);
  state.range = id;
  try {
    if (!seriesCache[id]) seriesCache[id] = await loadJson(range.file);
    renderCharts(seriesCache[id]);
  } catch (error) {
    const note = document.getElementById("range-note");
    if (note) note.textContent = error.message;
  }
}

async function refresh(full) {
  let latest;
  try {
    latest = await loadJson("data/latest.json");
  } catch (error) {
    updateBadge(null, false);
    return;
  }
  const changed = latest.updated !== state.lastUpdated;
  state.lastUpdated = latest.updated;
  state.live = Boolean(latest.live_interval_seconds);
  const wanted = state.live ? Math.max(10, latest.live_interval_seconds) * 1000 : 60000;
  if (wanted !== state.intervalMs) {
    state.intervalMs = wanted;
    schedule();
  }
  try {
    const runs = await loadJson("data/runs.json").catch(() => null);
    const slow = full || (!state.live && changed);
    if (slow) {
      const [alarms, events] = await Promise.all([loadJson("data/alarms.json"), loadJson("data/events.json")]);
      state.alarms = alarms;
      state.events = events;
      renderActivity(events);
    }
    renderTop(latest, state.alarms);
    renderRuns(runs);
    renderReadings(latest);
    updateBadge(latest, true);
    if (slow) {
      Object.keys(seriesCache).forEach((key) => delete seriesCache[key]);
      await showRange(state.range);
    }
  } catch (error) {
    updateBadge(latest, false);
  }
}

function schedule() {
  if (state.timer) clearInterval(state.timer);
  state.timer = setInterval(() => {
    if (document.hidden) return;
    state.ticks += 1;
    // Cheap files every tick. Alarms, activity and graphs about once a minute.
    const every = Math.max(1, Math.round(60000 / state.intervalMs));
    refresh(state.live && state.ticks % every === 0);
  }, state.intervalMs);
}

async function main() {
  chartDefaults();
  try {
    const [latest, alarms, events, runs] = await Promise.all([
      loadJson("data/latest.json"),
      loadJson("data/alarms.json"),
      loadJson("data/events.json"),
      loadJson("data/runs.json").catch(() => null),
    ]);
    state.live = Boolean(latest.live_interval_seconds);
    state.intervalMs = state.live ? Math.max(10, latest.live_interval_seconds) * 1000 : 60000;
    state.lastUpdated = latest.updated;
    render(latest, alarms, events, runs);
    schedule();
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) refresh(true);
    });
  } catch (error) {
    document.getElementById("app").replaceChildren(el("p", { class: "banner stale", text: error.message }));
  }
}

main();
