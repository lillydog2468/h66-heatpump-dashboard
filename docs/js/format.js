/* Shared formatting for the static dashboard. British English, Prague time. */

const PAGE_TZ = "Europe/Prague";
const PAGE_TZ_LABEL = "Prague time";

function loadJson(path) {
  return fetch(path, { cache: "no-store" }).then((response) => {
    if (!response.ok) {
      throw new Error("Could not load " + path);
    }
    return response.json();
  });
}

function el(tag, attrs, children) {
  const node = document.createElement(tag);
  Object.entries(attrs || {}).forEach(([key, value]) => {
    if (value == null || value === false) return;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else node.setAttribute(key, value);
  });
  (children || []).forEach((child) => {
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  });
  return node;
}

// Whole watts with a narrow no-break space between thousands: 2450 -> "2 450 W".
function formatWatts(watts) {
  if (watts == null || isNaN(Number(watts))) return "—";
  const n = Math.round(Number(watts));
  return String(Math.abs(n)).replace(/\B(?=(\d{3})+(?!\d))/g, "\u202f").replace(/^/, n < 0 ? "-" : "") + " W";
}

function formatKw(watts) {
  if (watts == null || isNaN(Number(watts))) return "—";
  return (Number(watts) / 1000).toFixed(2) + " kW";
}

function formatAmps(amps) {
  if (amps == null || isNaN(Number(amps))) return "—";
  return Number(amps).toFixed(1) + " A";
}

function formatWhen(iso) {
  if (!iso) return "";
  return new Intl.DateTimeFormat("en-GB", {
    timeZone: PAGE_TZ,
    weekday: "short",
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  }).format(new Date(iso));
}

function formatWhenSeconds(iso) {
  if (!iso) return "";
  return new Intl.DateTimeFormat("en-GB", {
    timeZone: PAGE_TZ,
    weekday: "short",
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  }).format(new Date(iso));
}

function formatClock(iso) {
  if (!iso) return "";
  return new Intl.DateTimeFormat("en-GB", {
    timeZone: PAGE_TZ,
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  }).format(new Date(iso));
}

function secondsText(seconds) {
  if (seconds == null || Number.isNaN(Number(seconds))) return "—";
  const total = Math.max(0, Math.round(Number(seconds)));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const sec = total % 60;
  if (h > 0) return h + " h " + String(m).padStart(2, "0") + " min";
  if (m > 0) return m + " min " + String(sec).padStart(2, "0") + " s";
  return sec + " s";
}

function formatDay(isoDate) {
  const [year, month, day] = isoDate.split("-").map(Number);
  return new Intl.DateTimeFormat("en-GB", {
    timeZone: "UTC",
    day: "numeric",
    month: "short",
  }).format(new Date(Date.UTC(year, month - 1, day)));
}

function hoursText(value) {
  if (value == null || Number.isNaN(Number(value))) return "—";
  const number = Number(value);
  const digits = Number.isInteger(number) ? 0 : 1;
  return new Intl.NumberFormat("en-GB", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(number) + " h";
}

function humanDuration(seconds) {
  if (seconds == null) return null;
  const minutes = Math.round(Number(seconds) / 60);
  if (minutes < 1) return "under a minute";
  if (minutes === 1) return "1 min";
  if (minutes < 60) return minutes + " min";
  const hours = Math.floor(minutes / 60);
  const rem = minutes % 60;
  const hourWord = hours === 1 ? "hour" : "hours";
  if (rem === 0) return hours + " " + hourWord;
  return hours + " h " + rem + " min";
}

function ageMillis(iso) {
  return Date.now() - Date.parse(iso);
}

function ageText(iso) {
  const minutes = Math.round(ageMillis(iso) / 60000);
  if (minutes < 1) return "Updated just now";
  if (minutes === 1) return "Updated 1 min ago";
  if (minutes < 60) return "Updated " + minutes + " min ago";
  const hours = Math.round(minutes / 60);
  if (hours < 36) return hours === 1 ? "Updated 1 hour ago" : "Updated " + hours + " hours ago";
  const days = Math.round(hours / 24);
  return days === 1 ? "Updated 1 day ago" : "Updated " + days + " days ago";
}

function isStale(iso, limitMillis) {
  return ageMillis(iso) > (limitMillis || 20 * 60 * 1000);
}

function describe(latest) {
  const running = latest.compressor === "running";
  const hotWater = latest.mode === "hot_water";
  const sentences = [];
  if (running && hotWater) sentences.push("The heat pump is running, heating the hot water.");
  else if (running) sentences.push("The heat pump is running, heating the house.");
  else {
    sentences.push("The heat pump is idle.");
    if (hotWater) sentences.push("The diverter valve is on hot water.");
    else if (latest.mode === "heating") sentences.push("The diverter valve is on heating.");
  }
  if (latest.status && latest.status.alarm_active) {
    const description = latest.status.alarm_description;
    const code = latest.status.alarm_code;
    if (description && code != null) {
      const lower = description.charAt(0).toLowerCase() + description.slice(1);
      sentences.push("It is alarming: " + lower + " (code " + code + ").");
    } else {
      sentences.push("It is alarming.");
    }
  } else {
    sentences.push("There is no active alarm.");
  }
  const boost = Number(latest.boost_minutes || 0);
  if (boost > 0) sentences.push("Hot water boost is active, " + boost + " min left.");
  else sentences.push("No hot water boost.");
  return sentences.join(" ");
}

function lastHighPressure(alarms) {
  const trips = (alarms && alarms.alarms ? alarms.alarms : []).filter((item) => item.code === 15);
  return trips.length ? trips[trips.length - 1] : null;
}

function runSentence(alarm) {
  if (!alarm) return "";
  if (alarm.compressor_run_seconds == null) {
    return alarm.compressor_note || "The poller did not see how long the compressor had been running.";
  }
  const duration = humanDuration(alarm.compressor_run_seconds);
  if (alarm.compressor_run_known) {
    return "The compressor had been running for " + duration + " when this trip was recorded.";
  }
  return "The compressor had been running for at least " + duration + ". The poller did not see the start.";
}

function withGaps(points, gapSeconds) {
  const out = [];
  points.forEach((point, index) => {
    if (index > 0) {
      const gap = (Date.parse(point.t) - Date.parse(points[index - 1].t)) / 1000;
      if (gap > gapSeconds) {
        const mid = (Date.parse(points[index - 1].t) + Date.parse(point.t)) / 2;
        out.push({ t: new Date(mid).toISOString(), _gap: true });
      }
    }
    out.push(point);
  });
  return out;
}

function seriesHas(points, key) {
  return points.some((point) => point[key] != null && !point._gap);
}

function chartDefaults() {
  if (typeof Chart === "undefined") return;
  Chart.defaults.font.family = '"Avenir Next", "Segoe UI", sans-serif';
  Chart.defaults.color = "#5e574e";
  Chart.defaults.animation = false;
  Chart.defaults.plugins.legend.labels.boxWidth = 12;
  Chart.defaults.plugins.legend.labels.boxHeight = 8;
  Chart.defaults.scale.grid.color = "#f0e8dc";
  Chart.defaults.scale.border = Chart.defaults.scale.border || {};
  Chart.defaults.scale.border.color = "#e4d9cb";
}

function baseScales(duty) {
  return {
    x: {
      type: "time",
      time: { tooltipFormat: "EEE d MMM HH:mm" },
      ticks: { maxRotation: 0, autoSkipPadding: 12 },
    },
    y: {
      ticks: duty
        ? {
            callback(value) {
              if (value === 0) return "Off";
              if (value === 1) return "On";
              return Math.round(value * 100) + "%";
            },
          }
        : {},
    },
  };
}
