/* Alarm log, with code 15 (high pressure switch) shown first. */

const KEYS = [
  ["hot_gas", "Hot gas", "°C"],
  ["hc_forward", "Heat carrier forward", "°C"],
  ["hc_return", "Heat carrier return", "°C"],
  ["hc_delta", "Forward minus return", "°C"],
  ["brine_in", "Brine in", "°C"],
  ["brine_out", "Brine out", "°C"],
  ["ww_top", "Hot water, top", "°C"],
  ["outdoor", "Outdoor", "°C"],
  ["rad_return", "Radiator return", "°C"],
];

function formatContext(key, value) {
  if (value == null) return "—";
  if (key === "compressor") return Number(value) >= 0.5 ? "Running" : "Idle";
  if (key === "valve") return Number(value) >= 0.5 ? "Hot water" : "Heating";
  if (typeof value === "number" && !Number.isInteger(value)) return value.toFixed(1) + " °C";
  if (typeof value === "number") return value + " °C";
  return String(value);
}

function contextTable(context) {
  const table = el("table");
  const body = el("tbody");
  KEYS.forEach(([key, label]) => {
    if (!context || context[key] == null) return;
    body.append(el("tr", {}, [el("td", { text: label }), el("td", { class: "num", text: formatContext(key, context[key]) })]));
  });
  if (context) {
    body.append(
      el("tr", {}, [
        el("td", { text: "Compressor" }),
        el("td", { class: "num", text: formatContext("compressor", context.compressor) }),
      ]),
      el("tr", {}, [
        el("td", { text: "Diverter valve" }),
        el("td", { class: "num", text: formatContext("valve", context.valve) }),
      ])
    );
  }
  table.append(body);
  return table;
}

function precedingTable(samples) {
  const table = el("table");
  table.append(
    el("thead", {}, [
      el("tr", {}, [
        el("th", { text: "Time" }),
        el("th", { class: "num", text: "Hot gas" }),
        el("th", { class: "num", text: "Forward" }),
        el("th", { class: "num", text: "Return" }),
        el("th", { class: "num", text: "Difference" }),
        el("th", { class: "num", text: "Brine in" }),
      ]),
    ])
  );
  const body = el("tbody");
  (samples || []).forEach((sample) => {
    const ctx = sample.context || {};
    body.append(
      el("tr", {}, [
        el("td", { text: formatWhen(sample.t) }),
        el("td", { class: "num", text: formatContext("hot_gas", ctx.hot_gas) }),
        el("td", { class: "num", text: formatContext("hc_forward", ctx.hc_forward) }),
        el("td", { class: "num", text: formatContext("hc_return", ctx.hc_return) }),
        el("td", { class: "num", text: formatContext("hc_delta", ctx.hc_delta) }),
        el("td", { class: "num", text: formatContext("brine_in", ctx.brine_in) }),
      ])
    );
  });
  table.append(body);
  return el("div", { style: "overflow-x:auto" }, [table]);
}

function allReadings(readings) {
  const table = el("table");
  const body = el("tbody");
  (readings || []).forEach((row) => {
    const unit = row.unit ? " " + row.unit : "";
    body.append(
      el("tr", {}, [
        el("td", { text: row.label }),
        el("td", { class: "id", text: row.id }),
        el("td", { class: "num", text: row.value + unit }),
      ])
    );
  });
  table.append(body);
  return table;
}

function incidentCard(alarm) {
  const card = el("article", { class: "incident" + (alarm.active ? " active" : "") });
  const title = alarm.description || "Alarm " + alarm.code;
  card.append(el("h3", { text: title }));
  const meta = el("p", { class: "quiet" });
  meta.append(formatWhen(alarm.t) + " (" + PAGE_TZ_LABEL + "). ");
  meta.append(el("span", { class: alarm.active ? "pill bad" : "pill", text: alarm.active ? "Still active" : "Cleared" }));
  if (alarm.cleared_at) meta.append(" " + formatWhen(alarm.cleared_at));
  card.append(meta);
  card.append(el("p", { text: runSentence(alarm) }));
  if (alarm.code === 15) {
    card.append(el("p", { class: "quiet", text: "Code 15 is the high pressure switch." }));
  }
  card.append(el("h4", { class: "quiet", text: "Readings when the trip was recorded" }), contextTable(alarm.context || {}));
  if (alarm.preceding && alarm.preceding.length) {
    const earlier = el("details");
    earlier.append(el("summary", { text: "The few readings before the trip" }));
    earlier.append(precedingTable(alarm.preceding));
    card.append(earlier);
  }
  if (alarm.readings && alarm.readings.length) {
    const full = el("details");
    full.append(el("summary", { text: "Every fitted register at the trip" }));
    full.append(allReadings(alarm.readings));
    card.append(full);
  }
  return card;
}

function render(payload, highPressureOnly) {
  const app = document.getElementById("app");
  app.replaceChildren();
  if (payload.sample) {
    app.append(
      el("div", { class: "banner" }, [
        el("strong", { text: "Sample log. " }),
        "These trips are part of the preview, so the page has something to show. Live trips replace them.",
      ])
    );
  }
  const tools = el("div", { class: "section-head" });
  tools.append(el("h2", { text: highPressureOnly ? "High-pressure trips" : "Every recorded alarm" }));
  const switcher = el("div", { class: "switch", role: "group", "aria-label": "Which alarms" });
  switcher.append(
    el("button", { type: "button", text: "Code 15", "aria-pressed": highPressureOnly ? "true" : "false", "data-filter": "15" }),
    el("button", { type: "button", text: "All codes", "aria-pressed": highPressureOnly ? "false" : "true", "data-filter": "all" })
  );
  tools.append(switcher);
  app.append(tools);
  const list = (payload.alarms || []).filter((alarm) => !highPressureOnly || alarm.code === 15).slice().reverse();
  const stack = el("div", { class: "alarm-list" });
  if (!list.length) {
    stack.append(el("p", { text: "No trips of this kind have been recorded since polling started." }));
  }
  list.forEach((alarm) => stack.append(incidentCard(alarm)));
  app.append(stack);
  switcher.addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (!button) return;
    render(payload, button.getAttribute("data-filter") === "15");
  });
}

loadJson("data/alarms.json")
  .then((payload) => render(payload, true))
  .catch((error) => {
    document.getElementById("app").replaceChildren(el("p", { class: "banner stale", text: error.message }));
  });
