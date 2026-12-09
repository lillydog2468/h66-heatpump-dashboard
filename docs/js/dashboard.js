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

function render(latest, alarms, events) {
  const app = document.getElementById("app");
  app.replaceChildren();
  if (latest.sample) {
    app.append(
      el("div", { class: "banner" }, [
        el("strong", { text: "Sample reading. " }),
        "Captured " + formatWhen(latest.updated) + " UK time, from one saved gateway page. Not a live reading. The poller replaces this when it publishes.",
      ])
    );
  } else if (isStale(latest.updated)) {
    app.append(
      el("div", { class: "banner stale", role: "alert" }, [
        el("strong", { text: "Readings are stale. " }),
        ageText(latest.updated) + ". The poller has not published for more than 20 minutes. The gateway may be offline.",
      ])
    );
  }

  const trip = lastHighPressure(alarms);
  const alarmOn = latest.status && latest.status.alarm_active;
  const cards = el("div", { class: "cards" });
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
    updated.append(el("p", { class: "value", text: "Sample" }), el("p", { class: "detail", text: formatWhen(latest.updated) + " UK" }));
  } else {
    updated.append(
      el("p", { class: "value", text: ageText(latest.updated).replace("Updated ", "") }),
      el("p", { class: "detail", text: formatWhen(latest.updated) + " UK" })
    );
  }
  cards.append(updated);
  app.append(cards);

  const lead = el("p", { class: "lead", text: describe(latest) });
  app.append(lead);
  if (trip) {
    const extra = el("p", { class: "quiet" });
    extra.append("Last high-pressure trip " + formatWhen(trip.t) + ". " + runSentence(trip) + " ");
    extra.append(el("a", { href: "alarms.html", text: "Open the alarm log." }));
    app.append(extra);
  }
  const clock = latest.status && latest.status.system_time ? " Controller clock " + latest.status.system_time + "." : "";
  const uptime = latest.status && latest.status.uptime ? " Gateway uptime " + latest.status.uptime + "." : "";
  const sets = latest.status && latest.status.set_count != null ? " Gateway setting-count " + latest.status.set_count + " (a read-only poller should not make this rise)." : "";
  app.append(el("p", { class: "quiet", text: (latest.status.controller || "Rego 600") + " · gateway " + (latest.status.version || "unknown") + "." + clock + uptime + sets }));

  const readings = el("section", { class: "section" });
  readings.append(
    el("div", { class: "section-head" }, [el("h2", { text: "Live readings" })]),
    el("p", { class: "note", text: "Sensors that read about −48 °C are not fitted, and they are hidden. Power is hidden while it reads 0." }),
    el("div", { class: "panel" }, [readingsTable(latest)])
  );
  app.append(readings);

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
    el("figure", { class: "chart wide", id: "power-panel" })
  );
  graphs.append(grid);
  app.append(graphs);

  const activity = el("section", { class: "section" });
  activity.append(el("div", { class: "section-head" }, [el("h2", { text: "Recent activity" })]));
  const list = el("ol", { class: "activity panel" });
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
  activity.append(list);
  app.append(activity);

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
  try {
    if (!seriesCache[id]) seriesCache[id] = await loadJson(range.file);
    renderCharts(seriesCache[id]);
  } catch (error) {
    const note = document.getElementById("range-note");
    if (note) note.textContent = error.message;
  }
}

async function main() {
  chartDefaults();
  try {
    const [latest, alarms, events] = await Promise.all([
      loadJson("data/latest.json"),
      loadJson("data/alarms.json"),
      loadJson("data/events.json"),
    ]);
    render(latest, alarms, events);
  } catch (error) {
    document.getElementById("app").replaceChildren(el("p", { class: "banner stale", text: error.message }));
  }
}

main();
