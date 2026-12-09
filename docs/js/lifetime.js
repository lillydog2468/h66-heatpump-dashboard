/* Lifetime counters, hours added, and the setpoint log. */

const COUNTER_SERIES = [
  ["compressor_heating_h", "Compressor, heating", "#b85c2c"],
  ["compressor_hot_water_h", "Compressor, hot water", "#1a6874"],
  ["aux_heating_h", "Auxiliary, heating", "#e0a06a"],
  ["aux_hot_water_h", "Auxiliary, hot water", "#6fa0c4"],
];

function splitBar(heatingPct) {
  const heat = heatingPct == null ? 50 : Number(heatingPct);
  const bar = el("div", { class: "split" });
  bar.append(el("span", { class: "heat", style: "width:" + heat + "%" }), el("span", { class: "hot" }));
  return bar;
}

function legend() {
  return el("div", { class: "legend" }, [
    el("span", {}, [el("i", { class: "swatch", style: "background:#b85c2c" }), "Heating"]),
    el("span", {}, [el("i", { class: "swatch", style: "background:#1a6874" }), "Hot water"]),
  ]);
}

function statBlock(title, total, heating, hot, heatingPct, perYear) {
  const node = el("article", { class: "stat" });
  node.append(
    el("p", { class: "kicker", text: title }),
    el("p", { class: "big", text: hoursText(total) }),
    el("p", { text: "Heating " + hoursText(heating) + " · hot water " + hoursText(hot) }),
    splitBar(heatingPct),
    legend(),
    el("p", { class: "quiet", text: "About " + hoursText(perYear) + " a year." })
  );
  return node;
}

function lineFrom(points, key, label, color) {
  return {
    label,
    data: points.map((point) => ({ x: Date.parse(point.t), y: point[key] })),
    borderColor: color,
    backgroundColor: color,
    pointRadius: 0,
    borderWidth: 2,
    tension: 0.15,
  };
}

function render(life, events) {
  const app = document.getElementById("app");
  app.replaceChildren();
  const age = document.getElementById("age-line");
  if (age) {
    age.textContent = "commissioned " + life.commissioned_year + ", " + life.age_label;
  }
  if (life.sample) {
    app.append(
      el("div", { class: "banner" }, [
        el("strong", { text: "Sample totals. " }),
        "The figures on the right of each counter match the captured page. The month of movement is a preview, not an archive from the pump.",
      ])
    );
  }

  const counters = life.counters || {};
  const totals = life.totals || {};
  const perYear = life.per_year || {};
  const splits = life.splits || {};
  const stats = el("div", { class: "stats" });
  stats.append(
    statBlock(
      "Compressor",
      totals.compressor_h,
      counters.compressor_heating_h,
      counters.compressor_hot_water_h,
      splits.compressor_heating_pct,
      perYear.compressor_h
    ),
    statBlock(
      "Auxiliary heater",
      totals.aux_h,
      counters.aux_heating_h,
      counters.aux_hot_water_h,
      splits.aux_heating_pct,
      perYear.aux_h
    )
  );
  app.append(stats);

  const side = el("div", { class: "stats section" });
  ["Heating", "Hot water"].forEach((title, index) => {
    const total = index === 0 ? totals.heating_h : totals.hot_water_h;
    const comp = index === 0 ? counters.compressor_heating_h : counters.compressor_hot_water_h;
    const aux = index === 0 ? counters.aux_heating_h : counters.aux_hot_water_h;
    const year = index === 0 ? perYear.heating_h : perYear.hot_water_h;
    side.append(
      el("article", { class: "stat" }, [
        el("p", { class: "kicker", text: title }),
        el("p", { class: "big", text: hoursText(total) }),
        el("p", { text: "Compressor " + hoursText(comp) + " · auxiliary " + hoursText(aux) }),
        el("p", { class: "quiet", text: "About " + hoursText(year) + " a year." }),
      ])
    );
  });
  app.append(side);
  app.append(
    el("p", {
      class: "quiet",
      text: "The Rego stores compressor heating, compressor hot water, auxiliary heating, and auxiliary hot water as four separate hour counters. Adding a pair is a split, not a claim that the machine was on for the sum of every counter.",
    })
  );

  if (!life.power_configured) {
    app.append(
      el("p", {
        class: "quiet",
        text: "Power is 0 W and accumulated energy is 0 kWh. Those registers are not configured, so they are hidden.",
      })
    );
  } else {
    app.append(el("p", { text: "Power " + life.power_w + " W · energy " + life.energy_kwh + " kWh." }));
  }

  const since = life.since_start || {};
  app.append(
    el("section", { class: "section" }, [
      el("h2", { text: "Hours gained since the first stored reading" }),
      el("p", {
        class: "note",
        text:
          "From " +
          formatWhen(since.from) +
          ": compressor heating " +
          hoursText(since.compressor_heating_h) +
          ", compressor hot water " +
          hoursText(since.compressor_hot_water_h) +
          ", auxiliary heating " +
          hoursText(since.aux_heating_h) +
          ", auxiliary hot water " +
          hoursText(since.aux_hot_water_h) +
          ". The lines are the counters minus their first stored value, so the climb is visible.",
      }),
      el("figure", { class: "chart" }, [
        el("div", { class: "chart-box" }, [el("canvas", { id: "c-life" })]),
      ]),
    ])
  );

  const daily = life.daily || [];
  const usefulDaily = daily.filter((row) => !row.partial);
  app.append(
    el("section", { class: "section" }, [
      el("h2", { text: "Hours added per day" }),
      usefulDaily.length
        ? el("figure", { class: "chart" }, [el("div", { class: "chart-box" }, [el("canvas", { id: "c-daily" })])])
        : el("p", { text: "Daily changes appear once the poller has more than one day of readings." }),
    ])
  );

  const weeks = (life.weekly || []).slice().reverse();
  const weekTable = el("table");
  weekTable.append(
    el("thead", {}, [
      el("tr", {}, [
        el("th", { text: "Week" }),
        el("th", { class: "num", text: "Compr. heat" }),
        el("th", { class: "num", text: "Compr. hot water" }),
        el("th", { class: "num", text: "Aux heat" }),
        el("th", { class: "num", text: "Aux hot water" }),
      ]),
    ])
  );
  const weekBody = el("tbody");
  weeks.forEach((row) => {
    weekBody.append(
      el("tr", {}, [
        el("td", { text: row.week }),
        el("td", { class: "num", text: hoursText(row.compressor_heating_h) }),
        el("td", { class: "num", text: hoursText(row.compressor_hot_water_h) }),
        el("td", { class: "num", text: hoursText(row.aux_heating_h) }),
        el("td", { class: "num", text: hoursText(row.aux_hot_water_h) }),
      ])
    );
  });
  weekTable.append(weekBody);
  app.append(
    el("section", { class: "section" }, [
      el("h2", { text: "Hours added per week" }),
      weeks.length
        ? el("div", { class: "panel", style: "overflow-x:auto" }, [weekTable])
        : el("p", { text: "Weekly changes appear once a week of readings has been stored." }),
    ])
  );

  const changes = (events.events || []).filter((event) =>
    ["setpoint_change", "boost_start", "boost_end"].includes(event.kind)
  );
  const changeTable = el("table");
  changeTable.append(
    el("thead", {}, [
      el("tr", {}, [el("th", { text: "When" }), el("th", { text: "What changed" })]),
    ])
  );
  const changeBody = el("tbody");
  changes.slice().reverse().forEach((event) => {
    changeBody.append(
      el("tr", {}, [el("td", { text: formatWhen(event.t) }), el("td", { text: event.summary || event.kind })])
    );
  });
  changeTable.append(changeBody);
  app.append(
    el("section", { class: "section" }, [
      el("h2", { text: "Setpoint and boost log" }),
      el("p", {
        class: "note",
        text: "Room setpoint, curve, hot-water temperatures, heater limit, summer and holiday mode, and extra hot water. The boost timer counts down by itself, so those one-minute steps are not listed: only the start, the end, and any increase.",
      }),
      changes.length
        ? el("div", { class: "panel" }, [changeTable])
        : el("p", { text: "No setpoint changes have been seen since polling started." }),
    ])
  );

  chartDefaults();
  const series = life.series || [];
  if (series.length && typeof Chart !== "undefined") {
    const base = series[0];
    const gained = series.map((point) => {
      const row = { t: point.t };
      COUNTER_SERIES.forEach(([key]) => {
        row[key] = point[key] == null || base[key] == null ? null : point[key] - base[key];
      });
      return row;
    });
    new Chart(document.getElementById("c-life"), {
      type: "line",
      data: { datasets: COUNTER_SERIES.map(([key, label, color]) => lineFrom(gained, key, label, color)) },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: { mode: "index", intersect: false },
        scales: Object.assign(baseScales(false), {
          y: { title: { display: true, text: "Hours gained" } },
        }),
      },
    });
  }
  if (usefulDaily.length && typeof Chart !== "undefined") {
    new Chart(document.getElementById("c-daily"), {
      type: "bar",
      data: {
        labels: usefulDaily.map((row) => formatDay(row.date)),
        datasets: COUNTER_SERIES.map(([key, label, color]) => ({
          label,
          data: usefulDaily.map((row) => row[key] || 0),
          backgroundColor: color,
        })),
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        scales: { x: { stacked: true }, y: { stacked: true, title: { display: true, text: "Hours" } } },
      },
    });
  }
}

Promise.all([loadJson("data/lifetime.json"), loadJson("data/events.json")])
  .then(([life, events]) => render(life, events))
  .catch((error) => {
    document.getElementById("app").replaceChildren(el("p", { class: "banner stale", text: error.message }));
  });
