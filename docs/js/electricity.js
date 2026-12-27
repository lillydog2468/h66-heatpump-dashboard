/* Whole house electricity: live cards, power chart, tariffs, EV ceiling, washing machine. */

const STALE_MS = 10 * 60 * 1000;
const NT_RATE = 3.37;
const VT_RATE = 4.14;
const VT_WINDOWS = [
  [7 * 60 + 15, 8 * 60 + 15],
  [12 * 60 + 35, 13 * 60 + 35],
  [19 * 60 + 15, 20 * 60 + 15],
  [22 * 60 + 35, 24 * 60],
];
const RANGES = [
  { id: "1h", label: "1 h", hours: 1, series: "series_48h" },
  { id: "6h", label: "6 h", hours: 6, series: "series_48h" },
  { id: "24h", label: "24 h", hours: 24, series: "series_48h" },
  { id: "3d", label: "3 d", hours: 72, series: "series_7d" },
  { id: "7d", label: "7 d", hours: 168, series: "series_7d" },
  { id: "30d", label: "30 d", hours: 720, series: "series_30d" },
];
const SERIES = [
  { key: "total", label: "Total", color: "#b85c2c", on: true },
  { key: "l1", label: "L1", color: "#1e4f78", on: true },
  { key: "l2", label: "L2", color: "#1a6874", on: true },
  { key: "l3", label: "L3", color: "#1c6b4a", on: true },
  { key: "hp", label: "Heat pump (provisional)", color: "#8a6a2f", on: false },
  { key: "rest", label: "Rest of house", color: "#5e574e", on: false },
  { key: "wash", label: "Washing machine", color: "#9c2432", on: false },
];

const state = {
  live: false,
  intervalMs: 60000,
  timer: null,
  range: "24h",
  seriesOn: Object.fromEntries(SERIES.map((item) => [item.key, item.on])),
  chart: null,
  costChart: null,
  doc: null,
  calcPreset: "today",
  supplyAmps: 25,
  chargerKw: 11,
};

function formatKwh(value) {
  if (value == null || Number.isNaN(Number(value))) return "—";
  return Number(value).toLocaleString("en-GB", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + " kWh";
}

function formatKc(value) {
  if (value == null || Number.isNaN(Number(value))) return "—";
  const text = Number(value).toLocaleString("en-GB", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return text.replace(/,/g, "\u202f") + " Kč";
}

function pragueTick(value) {
  const date = new Date(value);
  if (state.range === "1h" || state.range === "6h" || state.range === "24h") {
    return new Intl.DateTimeFormat("en-GB", {
      timeZone: PAGE_TZ,
      hour: "2-digit",
      minute: "2-digit",
      hourCycle: "h23",
    }).format(date);
  }
  return new Intl.DateTimeFormat("en-GB", {
    timeZone: PAGE_TZ,
    day: "numeric",
    month: "short",
  }).format(date);
}

function peakValue(row, key, fallback) {
  if (row[key] != null) return row[key];
  return row[fallback];
}

function pragueParts(date) {
  const parts = new Intl.DateTimeFormat("en-GB", {
    timeZone: PAGE_TZ,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
    weekday: "short",
  }).formatToParts(date);
  const found = {};
  parts.forEach((part) => {
    found[part.type] = part.value;
  });
  return found;
}

function pragueDate(date) {
  const parts = pragueParts(date);
  return parts.year + "-" + parts.month + "-" + parts.day;
}

function pragueMinutes(ms) {
  const parts = pragueParts(new Date(ms));
  return Number(parts.hour) * 60 + Number(parts.minute);
}

function isHighTariff(ms) {
  const minutes = pragueMinutes(ms);
  return VT_WINDOWS.some(([start, end]) => minutes >= start && minutes < end);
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
    setBadge("static", "Electricity readings not available yet");
    return;
  }
  const stamp = (doc.now && doc.now.t) || doc.updated;
  if (state.live) {
    if (ageMillis(stamp) > STALE_MS) setBadge("warn", "Live · readings " + Math.round(ageMillis(stamp) / 60000) + " min old");
    else setBadge("live", "Live · " + Math.round(state.intervalMs / 1000) + " s");
  } else if (ageMillis(stamp) > STALE_MS) {
    setBadge("warn", "Published copy · stale, checked every " + intervalText);
  } else {
    setBadge("static", "Published copy · refreshed about every 10 min");
  }
}

function fallbackDoc() {
  const now = new Date();
  const points = [];
  for (let i = 48 * 12; i >= 0; i -= 1) {
    const t = new Date(now.getTime() - i * 5 * 60 * 1000);
    const hour = Number(pragueParts(t).hour) + Number(pragueParts(t).minute) / 60;
    const total = 1800 + 700 * Math.sin((hour - 7) / 24 * Math.PI * 2) + (hour > 17 && hour < 21 ? 900 : 0);
    const l1 = total * 0.42;
    const l2 = total * 0.28;
    const l3 = total * 0.30;
    const hp = 1500 + 200 * Math.sin(i / 8);
    points.push({
      t: t.toISOString(),
      l1: Math.round(l1),
      l2: Math.round(l2),
      l3: Math.round(l3),
      total: Math.round(total),
      hp: Math.round(hp),
      rest: Math.round(total - hp),
      wash: hour > 10 && hour < 11 ? 420 : 2,
    });
  }
  const daily = [];
  for (let d = 13; d >= 0; d -= 1) {
    const day = new Date(now.getTime() - d * 86400000);
    const date = pragueDate(day);
    const nt = 18 + (d % 3);
    const vt = 6 + (d % 2);
    daily.push({
      date,
      kwh: nt + vt,
      nt_kwh: nt,
      vt_kwh: vt,
      l1_kwh: (nt + vt) * 0.42,
      l2_kwh: (nt + vt) * 0.28,
      l3_kwh: (nt + vt) * 0.3,
      cost_kc: nt * NT_RATE + vt * VT_RATE,
      nt_cost_kc: nt * NT_RATE,
      vt_cost_kc: vt * VT_RATE,
      peak_l1_w: 3200,
      peak_l2_w: 2400,
      peak_l3_w: 2600,
      peak_total_w: 7400,
    });
  }
  const last = points[points.length - 1];
  const high = isHighTariff(now.getTime());
  return {
    schema: 1,
    sample: true,
    available: true,
    fallback: true,
    updated: last.t,
    timezone: PAGE_TZ,
    tariff: {
      name: "ČEZ D56d",
      current: high ? "VT" : "NT",
      current_label: high ? "Expensive VT" : "Cheap NT",
      nt_kc_per_kwh: NT_RATE,
      vt_kc_per_kwh: VT_RATE,
      rate_kc_per_kwh: high ? VT_RATE : NT_RATE,
    },
    now: {
      t: last.t,
      total_w: last.total,
      l1_w: last.l1,
      l2_w: last.l2,
      l3_w: last.l3,
      rest_w: last.rest,
      stale: false,
      heatpump: { available: true, stale: false, total_w: last.hp },
      washing: { t: last.t, switch: "off", power_w: last.wash, energy_kwh: 14.2, stale: false },
    },
    today: {
      date: pragueDate(now),
      kwh: 22.4,
      nt_kwh: 16.1,
      vt_kwh: 6.3,
      cost_kc: 16.1 * NT_RATE + 6.3 * VT_RATE,
      projected_cost_kc: 92.4,
      l1_kwh: 9.4,
      l2_kwh: 6.3,
      l3_kwh: 6.7,
    },
    series_48h: { bucket_seconds: 300, break_gap_seconds: 21600, points },
    series_7d: { bucket_seconds: 900, break_gap_seconds: 21600, points: points.filter((_, i) => i % 3 === 0) },
    series_30d: { bucket_seconds: 3600, break_gap_seconds: 21600, points: points.filter((_, i) => i % 12 === 0) },
    daily,
    washing_7d: daily.slice(-7).map((row) => ({
      date: row.date,
      kwh: 0.85,
      nt_kwh: 0.7,
      vt_kwh: 0.15,
      cost_kc: 0.7 * NT_RATE + 0.15 * VT_RATE,
    })),
    supply: { volts: 232, default_amps: 25, default_charger_kw: 11, tesla_wh_per_km: 160, tesla_battery_kwh: 75 },
  };
}

function destroyCharts() {
  if (state.chart) {
    state.chart.destroy();
    state.chart = null;
  }
  if (state.costChart) {
    state.costChart.destroy();
    state.costChart = null;
  }
}

function rangePoints(doc) {
  const preset = RANGES.find((item) => item.id === state.range) || RANGES[2];
  const series = doc[preset.series] || {};
  const points = series.points || [];
  const cutoff = Date.now() - preset.hours * 3600 * 1000;
  const chosen = points.filter((point) => Date.parse(point.t) >= cutoff);
  return withGaps(chosen, series.break_gap_seconds || 21600);
}

const tariffBands = {
  id: "tariffBands",
  beforeDraw(chart) {
    const { ctx, chartArea, scales } = chart;
    if (!chartArea || !scales.x) return;
    const x = scales.x;
    const start = x.min;
    const end = x.max;
    if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) return;
    ctx.save();
    ctx.fillStyle = "rgba(184, 92, 44, 0.10)";
    const step = 5 * 60 * 1000;
    let bandStart = null;
    for (let t = start; t <= end + step; t += step) {
      const high = t <= end && isHighTariff(t);
      if (high && bandStart == null) bandStart = t;
      if ((!high || t > end) && bandStart != null) {
        const x0 = x.getPixelForValue(bandStart);
        const x1 = x.getPixelForValue(Math.min(t, end));
        ctx.fillRect(x0, chartArea.top, Math.max(1, x1 - x0), chartArea.bottom - chartArea.top);
        bandStart = null;
      }
    }
    ctx.restore();
  },
};

function drawPowerChart(doc) {
  const canvas = document.getElementById("power-chart");
  if (!canvas || typeof Chart === "undefined") return;
  if (state.chart) state.chart.destroy();
  const points = rangePoints(doc);
  const datasets = SERIES.filter((item) => state.seriesOn[item.key]).map((item) => ({
    label: item.label,
    data: points.map((point) => ({ x: Date.parse(point.t), y: point._gap ? null : point[item.key] })),
    borderColor: item.color,
    backgroundColor: item.color,
    pointRadius: 0,
    borderWidth: item.key === "total" ? 2.4 : 1.6,
    spanGaps: false,
    tension: 0.2,
  }));
  state.chart = new Chart(canvas, {
    type: "line",
    data: { datasets },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { display: true },
        tooltip: {
          callbacks: {
            title(items) {
              if (!items.length) return "";
              return formatWhen(new Date(items[0].parsed.x).toISOString());
            },
            label(context) {
              const value = context.parsed.y;
              if (value == null) return context.dataset.label + ": —";
              return context.dataset.label + ": " + formatWatts(value);
            },
          },
        },
      },
      scales: {
        x: {
          type: "time",
          time: { tooltipFormat: "EEE d MMM HH:mm" },
          ticks: { maxRotation: 0, autoSkipPadding: 12, callback: (value) => pragueTick(value) },
        },
        y: { title: { display: true, text: "Watts" }, ticks: { callback: (value) => formatWatts(value) } },
      },
    },
    plugins: [tariffBands],
  });
}

function drawCostChart(doc) {
  const canvas = document.getElementById("cost-chart");
  if (!canvas || typeof Chart === "undefined") return;
  if (state.costChart) state.costChart.destroy();
  const rows = doc.daily || [];
  state.costChart = new Chart(canvas, {
    type: "bar",
    data: {
      labels: rows.map((row) => formatDay(row.date)),
      datasets: [
        { label: "Cheap NT", data: rows.map((row) => row.nt_kwh), backgroundColor: "#1c6b4a", stack: "kwh" },
        { label: "Expensive VT", data: rows.map((row) => row.vt_kwh), backgroundColor: "#b85c2c", stack: "kwh" },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: { display: true },
        tooltip: {
          callbacks: {
            afterBody(items) {
              const row = rows[items[0].dataIndex];
              return row ? "Cost " + formatKc(row.cost_kc) : "";
            },
          },
        },
      },
      scales: {
        x: { stacked: true },
        y: { stacked: true, title: { display: true, text: "kWh" } },
      },
    },
  });
}

function summaryCards(doc) {
  const now = doc.now || {};
  const today = doc.today || {};
  const tariff = doc.tariff || {};
  const stale = Boolean(now.stale) || ageMillis(now.t || doc.updated) > STALE_MS;
  const cards = el("div", { class: "cards" });
  const total = el("article", { class: "card power-card" + (stale ? " stale" : "") });
  total.append(
    el("p", { class: "kicker", text: "Total power" }),
    el("p", { class: "value", text: formatWatts(now.total_w) }),
    el("p", { class: "detail", text: stale ? "Reading is more than 10 minutes old" : "Whole-house Smappee" })
  );
  cards.append(total);
  [
    ["L1", now.l1_w],
    ["L2", now.l2_w],
    ["L3", now.l3_w],
  ].forEach(([label, value]) => {
    const card = el("article", { class: "card" });
    card.append(el("p", { class: "kicker", text: label }), el("p", { class: "value", text: formatWatts(value) }));
    cards.append(card);
  });
  const tariffCard = el("article", { class: "card" });
  tariffCard.append(
    el("p", { class: "kicker", text: "ČEZ tariff now" }),
    el("p", { class: "value" }, [
      el("span", {
        class: "pill " + (tariff.current === "VT" ? "tariff-vt" : "tariff-nt"),
        text: tariff.current_label || (tariff.current === "VT" ? "Expensive VT" : "Cheap NT"),
      }),
    ]),
    el("p", {
      class: "detail",
      text: (tariff.rate_kc_per_kwh || (tariff.current === "VT" ? VT_RATE : NT_RATE)) + " Kč/kWh · D56d, Prague time",
    })
  );
  cards.append(tariffCard);
  const cost = el("article", { class: "card" });
  cost.append(
    el("p", { class: "kicker", text: "Projected daily cost" }),
    el("p", { class: "value", text: formatKc(today.projected_cost_kc) }),
    el("p", { class: "detail", text: "Today so far " + formatKc(today.cost_kc) + " · " + formatKwh(today.kwh) })
  );
  cards.append(cost);
  const updated = el("article", { class: "card" + (stale ? " heat" : "") });
  updated.append(
    el("p", { class: "kicker", text: "Last updated" }),
    el("p", { class: "value", text: now.t ? formatClock(now.t) : "—" }),
    el("p", { class: "detail", text: now.t ? ageText(now.t) : "No reading yet" })
  );
  cards.append(updated);
  return cards;
}

function powerSection(doc) {
  const section = el("section", { class: "section" });
  const head = el("div", { class: "section-head" }, [el("h2", { text: "Whole-house power" })]);
  const presets = el("div", { class: "switch range-presets", role: "group", "aria-label": "Time range" });
  RANGES.forEach((item) => {
    const button = el("button", { type: "button", text: item.label });
    button.setAttribute("aria-pressed", item.id === state.range ? "true" : "false");
    button.addEventListener("click", () => {
      state.range = item.id;
      render(state.doc);
    });
    presets.append(button);
  });
  head.append(presets);
  section.append(head);
  section.append(
    el("p", {
      class: "note",
      text: "Shaded bands are the expensive VT windows. A break in the line is a logging gap, not a held stale reading. Times are " + PAGE_TZ_LABEL + ".",
    })
  );
  const toggles = el("div", { class: "series-toggles" });
  SERIES.forEach((item) => {
    const id = "series-" + item.key;
    const label = el("label", { for: id });
    const box = el("input", { id, type: "checkbox" });
    box.checked = Boolean(state.seriesOn[item.key]);
    if (box.checked) box.setAttribute("checked", "checked");
    box.addEventListener("change", () => {
      state.seriesOn[item.key] = box.checked;
      drawPowerChart(state.doc);
    });
    label.append(box, document.createTextNode(item.label));
    toggles.append(label);
  });
  section.append(toggles);
  const figure = el("figure", { class: "chart" });
  figure.append(el("figcaption", { text: "Power" }));
  const box = el("div", { class: "chart-box tall" });
  box.append(el("canvas", { id: "power-chart" }));
  figure.append(box);
  figure.append(el("p", { class: "caption", text: "Hover or touch the chart for the reading at that time." }));
  section.append(figure);
  return section;
}

function pragueWeekStart(dateText) {
  const [year, month, day] = dateText.split("-").map(Number);
  const utc = new Date(Date.UTC(year, month - 1, day));
  const weekday = utc.getUTCDay();
  const offset = weekday === 0 ? 6 : weekday - 1;
  utc.setUTCDate(utc.getUTCDate() - offset);
  return utc.toISOString().slice(0, 10);
}

function selectedRange(doc) {
  const today = (doc.today && doc.today.date) || pragueDate(new Date());
  const startInput = document.getElementById("calc-start");
  const endInput = document.getElementById("calc-end");
  if (state.calcPreset === "today") return [today, today];
  if (state.calcPreset === "yesterday") {
    const [y, m, d] = today.split("-").map(Number);
    const prev = new Date(Date.UTC(y, m - 1, d - 1));
    const text = prev.toISOString().slice(0, 10);
    return [text, text];
  }
  if (state.calcPreset === "week") return [pragueWeekStart(today), today];
  if (state.calcPreset === "month") return [today.slice(0, 8) + "01", today];
  const start = (startInput && startInput.value) || today;
  const end = (endInput && endInput.value) || today;
  return start <= end ? [start, end] : [end, start];
}

function sumRange(doc, start, end) {
  const rows = (doc.daily || []).filter((row) => row.date >= start && row.date <= end);
  const totals = { kwh: 0, nt_kwh: 0, vt_kwh: 0, cost_kc: 0, l1_kwh: 0, l2_kwh: 0, l3_kwh: 0, days: rows.length };
  rows.forEach((row) => {
    totals.kwh += Number(row.kwh || 0);
    totals.nt_kwh += Number(row.nt_kwh || 0);
    totals.vt_kwh += Number(row.vt_kwh || 0);
    totals.cost_kc += Number(row.cost_kc || 0);
    totals.l1_kwh += Number(row.l1_kwh || 0);
    totals.l2_kwh += Number(row.l2_kwh || 0);
    totals.l3_kwh += Number(row.l3_kwh || 0);
  });
  return totals;
}

function calculatorSection(doc) {
  const section = el("section", { class: "section" });
  section.append(
    el("div", { class: "section-head" }, [el("h2", { text: "Tariffs, daily costs and date range" })]),
    el("p", {
      class: "note",
      text: "Cheap NT is 3.37 Kč/kWh. Expensive VT is 4.14 Kč/kWh. Both include VAT. Windows follow Europe/Prague.",
    })
  );
  const figure = el("figure", { class: "chart" });
  figure.append(el("figcaption", { text: "Daily energy, cheap NT and expensive VT" }));
  const box = el("div", { class: "chart-box" });
  box.append(el("canvas", { id: "cost-chart" }));
  figure.append(box);
  section.append(figure);

  const tableWrap = el("div", { class: "panel scroll" });
  const table = el("table");
  table.append(
    el("thead", {}, [
      el("tr", {}, [
        el("th", { text: "Day" }),
        el("th", { class: "num", text: "L1 peak" }),
        el("th", { class: "num", text: "L2 peak" }),
        el("th", { class: "num", text: "L3 peak" }),
        el("th", { class: "num", text: "Total peak" }),
        el("th", { class: "num", text: "kWh" }),
        el("th", { class: "num", text: "Cost" }),
      ]),
    ])
  );
  const body = el("tbody");
  (doc.daily || [])
    .slice()
    .reverse()
    .forEach((row) => {
      body.append(
        el("tr", {}, [
          el("td", { text: formatDay(row.date) + (row.partial ? " · today" : "") }),
          el("td", { class: "num", text: formatWatts(peakValue(row, "peak_l1_w", "l1_w")) }),
          el("td", { class: "num", text: formatWatts(peakValue(row, "peak_l2_w", "l2_w")) }),
          el("td", { class: "num", text: formatWatts(peakValue(row, "peak_l3_w", "l3_w")) }),
          el("td", { class: "num", text: formatWatts(peakValue(row, "peak_total_w", "total_w")) }),
          el("td", { class: "num", text: formatKwh(row.kwh) }),
          el("td", { class: "num", text: formatKc(row.cost_kc) }),
        ])
      );
    });
  table.append(body);
  tableWrap.append(table);
  section.append(el("h3", { text: "Daily peaks" }), tableWrap);

  const calc = el("div", { class: "panel ev-panel" });
  const presets = el("div", { class: "switch", role: "group", "aria-label": "Date range" });
  [
    ["today", "Today"],
    ["yesterday", "Yesterday"],
    ["week", "This week"],
    ["month", "This month"],
    ["custom", "Custom"],
  ].forEach(([id, label]) => {
    const button = el("button", { type: "button", text: label });
    button.setAttribute("aria-pressed", state.calcPreset === id ? "true" : "false");
    button.addEventListener("click", () => {
      state.calcPreset = id;
      render(state.doc);
    });
    presets.append(button);
  });
  calc.append(el("h3", { text: "Date-range calculator" }), presets);
  const today = (doc.today && doc.today.date) || pragueDate(new Date());
  const [start, end] = selectedRange(doc);
  const grid = el("div", { class: "calc-grid" });
  const startLabel = el("label", {}, ["Start date"]);
  const startInput = el("input", { id: "calc-start", type: "date", value: start });
  const endLabel = el("label", {}, ["End date"]);
  const endInput = el("input", { id: "calc-end", type: "date", value: end });
  startInput.addEventListener("change", () => {
    state.calcPreset = "custom";
    renderCalculatorResult(doc);
  });
  endInput.addEventListener("change", () => {
    state.calcPreset = "custom";
    renderCalculatorResult(doc);
  });
  startLabel.append(startInput);
  endLabel.append(endInput);
  grid.append(startLabel, endLabel);
  calc.append(grid);
  calc.append(el("div", { id: "calc-result" }));
  section.append(calc);
  return section;
}

function renderCalculatorResult(doc) {
  const host = document.getElementById("calc-result");
  if (!host) return;
  const [start, end] = selectedRange(doc);
  const totals = sumRange(doc, start, end);
  host.replaceChildren(
    el("p", { class: "lead", text: formatKwh(totals.kwh) + " · " + formatKc(totals.cost_kc) }),
    el("p", {
      class: "note",
      text:
        "From " +
        formatDay(start) +
        " to " +
        formatDay(end) +
        " · cheap NT " +
        formatKwh(totals.nt_kwh) +
        " · expensive VT " +
        formatKwh(totals.vt_kwh) +
        " · L1 " +
        formatKwh(totals.l1_kwh) +
        " · L2 " +
        formatKwh(totals.l2_kwh) +
        " · L3 " +
        formatKwh(totals.l3_kwh) +
        (totals.days ? "" : " · no daily rows in this range"),
    })
  );
}

function chargerMath(doc) {
  const now = doc.now || {};
  const volts = (doc.supply && doc.supply.volts) || 232;
  const supplyW = state.supplyAmps * volts;
  const chargerW = state.chargerKw * 1000;
  const perPhase = chargerW / 3;
  const phases = [
    ["L1", Number(now.l1_w || 0)],
    ["L2", Number(now.l2_w || 0)],
    ["L3", Number(now.l3_w || 0)],
  ].map(([label, house]) => {
    const combined = house + perPhase;
    return { label, house, charger: perPhase, combined, supplyW, over: combined > supplyW };
  });
  const worst = phases.reduce((best, row) => (row.combined > best.combined ? row : best), phases[0]);
  const headroom = Math.min(...phases.map((row) => Math.max(0, supplyW - row.house)));
  const maxChargerKw = (headroom * 3) / 1000;
  const kmh = state.chargerKw > 0 ? (state.chargerKw * 1000) / 160 : 0;
  const hours = state.chargerKw > 0 ? (75 * 0.9) / state.chargerKw : null;
  return { phases, worst, maxChargerKw, kmh, hours, supplyW, volts };
}

function evSection(doc) {
  const section = el("section", { class: "section" });
  const details = el("details", { class: "panel ev-panel" });
  details.open = true;
  details.append(el("summary", { text: "EV charger and supply ceiling" }));
  details.append(
    el("p", {
      class: "note",
      text: "Keith’s main breaker is 3 × 25 A at 232 V. The charger is split evenly across the three phases and sits on top of the present house load.",
    })
  );
  const sliders = el("div", { class: "slider-grid" });
  const supplyLabel = el("label", {}, ["Main supply per phase: " + state.supplyAmps + " A"]);
  const supply = el("input", { id: "supply-amps", type: "range", min: "10", max: "63", step: "1", value: String(state.supplyAmps) });
  supply.addEventListener("input", () => {
    state.supplyAmps = Number(supply.value);
    renderEvResult(doc);
    supplyLabel.firstChild.textContent = "Main supply per phase: " + state.supplyAmps + " A";
  });
  supplyLabel.append(supply);
  const chargerLabel = el("label", {}, ["Charger power: " + state.chargerKw.toFixed(1) + " kW"]);
  const charger = el("input", { id: "charger-kw", type: "range", min: "0", max: "22", step: "0.1", value: String(state.chargerKw) });
  charger.addEventListener("input", () => {
    state.chargerKw = Number(charger.value);
    renderEvResult(doc);
    chargerLabel.firstChild.textContent = "Charger power: " + state.chargerKw.toFixed(1) + " kW";
  });
  chargerLabel.append(charger);
  sliders.append(supplyLabel, chargerLabel);
  details.append(sliders);
  details.append(el("div", { id: "ev-result" }));
  section.append(details);
  return section;
}

function renderEvResult(doc) {
  const host = document.getElementById("ev-result");
  if (!host) return;
  const math = chargerMath(doc);
  const wrap = el("div");
  wrap.append(
    el("p", {
      class: "lead",
      text:
        "Worst phase " +
        math.worst.label +
        " at " +
        formatWatts(math.worst.combined) +
        " of " +
        formatWatts(math.supplyW) +
        (math.worst.over ? " · over the supply limit" : " · within the supply limit"),
    }),
    el("p", {
      class: "note",
      text:
        "Largest charger that stays within the supply limit: " +
        math.maxChargerKw.toFixed(1) +
        " kW. Tesla Model Y Long Range at 160 Wh/km: " +
        math.kmh.toFixed(0) +
        " km/h. 10% to 100% of the 75 kWh battery takes " +
        (math.hours == null ? "—" : math.hours.toFixed(1) + " h") +
        ".",
    })
  );
  const bars = el("div", { class: "phase-bars" });
  math.phases.forEach((row) => {
    const scale = Math.max(row.supplyW, row.combined, 1);
    const line = el("div", { class: "phase-bar" });
    const track = el("div", { class: "phase-track" });
    track.append(
      el("span", { class: "house", style: "width:" + (100 * row.house) / scale + "%" }),
      el("span", { class: "charger", style: "left:" + (100 * row.house) / scale + "%;width:" + (100 * row.charger) / scale + "%" }),
      el("span", { class: "limit", style: "left:" + (100 * row.supplyW) / scale + "%" })
    );
    line.append(el("span", { text: row.label }), track, el("span", { class: "quiet", text: formatWatts(row.combined) }));
    bars.append(line);
  });
  wrap.append(bars);
  wrap.append(
    el("p", {
      class: "caption",
      text: "Blue is the present house load. Copper is the charger share on that phase. The red mark is the supply ceiling.",
    })
  );
  host.replaceChildren(wrap);
}

function washingSection(doc) {
  const section = el("section", { class: "section" });
  const wash = (doc.now && doc.now.washing) || {};
  section.append(
    el("div", { class: "section-head" }, [el("h2", { text: "Washing machine" })]),
    el("p", {
      class: "note",
      text: "Hubitat plug 498. Energy is the plug power held until the next reading. A gap longer than 5 minutes is left out.",
    })
  );
  const cards = el("div", { class: "cards" });
  const stateCard = el("article", { class: "card" + (wash.switch === "on" ? " ok" : "") });
  stateCard.append(
    el("p", { class: "kicker", text: "Switch" }),
    el("p", { class: "value", text: wash.switch === "on" ? "On" : wash.switch === "off" ? "Off" : "Unknown" }),
    el("p", { class: "detail", text: wash.t ? "Last reading " + formatWhen(wash.t) : "No washing-machine reading yet" })
  );
  const powerCard = el("article", { class: "card" });
  powerCard.append(
    el("p", { class: "kicker", text: "Power" }),
    el("p", { class: "value", text: formatWatts(wash.power_w) }),
    el("p", { class: "detail", text: wash.energy_kwh != null ? "Plug counter " + formatKwh(wash.energy_kwh) : "No energy counter" })
  );
  cards.append(stateCard, powerCard);
  section.append(cards);
  const tableWrap = el("div", { class: "panel scroll" });
  const table = el("table");
  table.append(
    el("thead", {}, [
      el("tr", {}, [
        el("th", { text: "Day" }),
        el("th", { class: "num", text: "Cheap NT" }),
        el("th", { class: "num", text: "Expensive VT" }),
        el("th", { class: "num", text: "Total" }),
        el("th", { class: "num", text: "Cost" }),
      ]),
    ])
  );
  const body = el("tbody");
  (doc.washing_7d || []).forEach((row) => {
    body.append(
      el("tr", {}, [
        el("td", { text: formatDay(row.date) }),
        el("td", { class: "num", text: formatKwh(row.nt_kwh) }),
        el("td", { class: "num", text: formatKwh(row.vt_kwh) }),
        el("td", { class: "num", text: formatKwh(row.kwh) }),
        el("td", { class: "num", text: formatKc(row.cost_kc) }),
      ])
    );
  });
  table.append(body);
  tableWrap.append(table);
  section.append(el("h3", { text: "Last 7 days, cheap and expensive" }), tableWrap);
  return section;
}

function render(doc) {
  const app = document.getElementById("app");
  destroyCharts();
  app.replaceChildren();
  state.doc = doc;
  if (!doc || doc.available === false) {
    app.append(
      el("div", { class: "banner" }, [
        el("strong", { text: "Electricity readings are not available yet. " }),
        "The poller has not published electricity.json. The heat pump and sewage pages are unaffected.",
      ])
    );
    updateBadge(doc, true);
    return;
  }
  if (doc.sample || doc.fallback) {
    app.append(
      el("div", { class: "banner" }, [
        el("strong", { text: "Sample reading. " }),
        "This is preview data so the page can be opened before the Mac has read the Smappee logger. The poller replaces it when electricity logging is enabled.",
      ])
    );
  }
  const stamp = (doc.now && doc.now.t) || doc.updated;
  if (stamp && ageMillis(stamp) > STALE_MS) {
    app.append(
      el("div", { class: "banner stale", role: "alert" }, [
        el("strong", { text: "Electricity readings are stale. " }),
        ageText(stamp) + ". A reading older than 10 minutes is marked stale.",
      ])
    );
  }
  const now = doc.now || {};
  const lead = el("p", { class: "lead" });
  lead.textContent =
    "The house is drawing " +
    formatWatts(now.total_w) +
    ". The tariff is " +
    ((doc.tariff && doc.tariff.current_label) || "unknown") +
    ".";
  app.append(lead);
  app.append(summaryCards(doc));
  app.append(powerSection(doc));
  app.append(calculatorSection(doc));
  app.append(evSection(doc));
  app.append(washingSection(doc));
  drawPowerChart(doc);
  drawCostChart(doc);
  renderCalculatorResult(doc);
  renderEvResult(doc);
  updateBadge(doc, true);
}

async function loadElectricity() {
  const response = await fetch("data/electricity.json", { cache: "no-store" });
  if (response.status === 404) return null;
  if (!response.ok) throw new Error("Could not load data/electricity.json");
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
    const doc = await loadElectricity();
    render(doc || fallbackDoc());
  } catch (error) {
    updateBadge(null, false);
    const app = document.getElementById("app");
    if (!app.querySelector(".power-card")) render(fallbackDoc());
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
  chartDefaults();
  await detectLive();
  await refresh();
  schedule();
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) refresh();
  });
}

main();
