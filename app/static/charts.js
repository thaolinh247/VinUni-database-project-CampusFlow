/* CampusFlow — Shared Chart.js helpers for Admin & Analyst dashboards.
   Colorblind-safe palette (blue / teal / amber / violet / pink; red is kept for denied requests and open alerts). */

window.CFCharts = (function () {
  const PALETTE = {
    primary: "#2f55a4",
    secondary: "#159a86",
    accent: "#c98200",
    danger: "#c83038",
    slate: "#8a97b1",
    violet: "#7b5bd6",
    pink: "#d0608f",
    grid: "#e1e7f1",
    tick: "#4d5a75",
    series: ["#2f55a4", "#159a86", "#c98200", "#7b5bd6", "#d0608f"],
  };

  if (window.Chart) Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;

  const REDUCED_MOTION =
    window.matchMedia &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  const numFmt = new Intl.NumberFormat("en-US");

  function formatNumber(value) {
    return numFmt.format(value);
  }

  // Long codes such as EXIT_WITHOUT_SESSION go on several lines, broken after "_".
  function wrapLabel(text) {
    const lines = [""];
    String(text).split(/(?<=_)/).forEach((part) => {
      const last = lines.length - 1;
      if (lines[last] && (lines[last] + part).length > 14) lines.push(part);
      else lines[last] += part;
    });
    return lines;
  }

  function hasNonZero(values) {
    return Array.isArray(values) && values.some((v) => Number(v) > 0);
  }

  function showEmpty(canvasId, message) {
    const canvas = document.getElementById(canvasId);
    if (!canvas) return;
    const parent = canvas.parentElement;
    canvas.hidden = true;
    const box = document.createElement("div");
    box.className = "cf-empty";
    box.setAttribute("role", "status");
    box.textContent = message || "No data for this period.";
    parent.appendChild(box);
  }

  function baseOptions(extra) {
    return Object.assign(
      {
        responsive: true,
        maintainAspectRatio: false,
        animation: REDUCED_MOTION ? false : { duration: 260 },
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: {
            display: true,
            position: "top",
            align: "start",
            labels: {
              boxWidth: 10,
              boxHeight: 10,
              usePointStyle: true,
              pointStyle: "circle",
              color: PALETTE.tick,
              font: { size: 12 },
              padding: 14,
            },
          },
          tooltip: {
            backgroundColor: "#182848",
            titleColor: "#f8fafc",
            bodyColor: "#e2e8f0",
            padding: 10,
            cornerRadius: 6,
            displayColors: true,
            callbacks: {
              label: function (ctx) {
                const raw = ctx.parsed && (typeof ctx.parsed === "object"
                  ? (ctx.chart.options.indexAxis === "y" ? ctx.parsed.x : ctx.parsed.y)
                  : ctx.parsed);
                const label = ctx.dataset.label ? ctx.dataset.label + ": " : "";
                return label + formatNumber(raw == null ? 0 : raw);
              },
            },
          },
        },
      },
      extra || {}
    );
  }

  function bar(canvasId, labels, datasets, opts) {
    opts = opts || {};
    const anyData =
      labels &&
      labels.length > 0 &&
      datasets.some((ds) => hasNonZero(ds.data));
    if (!anyData) {
      showEmpty(canvasId, opts.emptyText);
      return null;
    }

    const horizontal = Boolean(opts.horizontal);
    const stacked = Boolean(opts.stacked);
    const styledDatasets = datasets.map((ds, i) =>
      Object.assign(
        {
          backgroundColor: ds.backgroundColor || PALETTE.series[i % PALETTE.series.length],
          borderRadius: stacked ? 2 : 4,
          maxBarThickness: horizontal ? 24 : 36,
        },
        ds
      )
    );

    const scales = horizontal
      ? {
          x: {
            stacked: stacked,
            beginAtZero: true,
            grid: { color: PALETTE.grid },
            ticks: { color: PALETTE.tick, precision: 0 },
            border: { display: false },
          },
          y: {
            stacked: stacked,
            grid: { display: false },
            ticks: {
              color: PALETTE.tick,
              autoSkip: false,
              callback: function (value) {
                return wrapLabel(this.getLabelForValue(value));
              },
            },
            border: { display: false },
          },
        }
      : {
          x: {
            stacked: stacked,
            grid: { display: false },
            ticks: { color: PALETTE.tick, maxRotation: 0, autoSkip: true },
            border: { display: false },
          },
          y: {
            stacked: stacked,
            beginAtZero: true,
            grid: { color: PALETTE.grid },
            ticks: { color: PALETTE.tick, precision: 0 },
            border: { display: false },
          },
        };

    const options = baseOptions({
      indexAxis: horizontal ? "y" : "x",
      scales: scales,
    });
    if (opts.showLegend === false) {
      options.plugins.legend.display = false;
    }
    if (horizontal) {
      options.interaction = { mode: "nearest", axis: "y", intersect: false };
    }
    if (opts.unit) {
      options.plugins.tooltip.callbacks.label = function (ctx) {
        const raw = horizontal ? ctx.parsed.x : ctx.parsed.y;
        const label = ctx.dataset.label ? ctx.dataset.label + ": " : "";
        return label + formatNumber(raw == null ? 0 : raw) + " " + opts.unit;
      };
    }

    return new Chart(document.getElementById(canvasId), {
      type: "bar",
      data: { labels: labels, datasets: styledDatasets },
      options: options,
    });
  }

  function line(canvasId, labels, datasets, opts) {
    opts = opts || {};
    const anyData =
      labels &&
      labels.length > 0 &&
      datasets.some((ds) => hasNonZero(ds.data));
    if (!anyData) {
      showEmpty(canvasId, opts.emptyText);
      return null;
    }

    const styledDatasets = datasets.map((ds, i) => {
      const color = ds.borderColor || PALETTE.series[i % PALETTE.series.length];
      return Object.assign(
        {
          borderColor: color,
          backgroundColor: color,
          borderWidth: 2,
          tension: 0.25,
          fill: false,
          pointRadius: labels.length > 31 ? 0 : 2.5,
          pointHoverRadius: 5,
        },
        ds
      );
    });

    const options = baseOptions({
      scales: {
        x: {
          grid: { display: false },
          ticks: {
            color: PALETTE.tick,
            maxRotation: 0,
            autoSkip: true,
            maxTicksLimit: 10,
          },
          border: { display: false },
        },
        y: {
          beginAtZero: true,
          grid: { color: PALETTE.grid },
          ticks: { color: PALETTE.tick, precision: 0 },
          border: { display: false },
        },
      },
    });
    if (opts.showLegend === false) {
      options.plugins.legend.display = false;
    }

    return new Chart(document.getElementById(canvasId), {
      type: "line",
      data: { labels: labels, datasets: styledDatasets },
      options: options,
    });
  }

  function dailyTraffic(canvasId, daily, opts) {
    opts = opts || {};
    if (!daily || !daily.labels || daily.labels.length === 0) {
      showEmpty(canvasId, opts.emptyText);
      return null;
    }
    const anyData =
      hasNonZero(daily.entries) || hasNonZero(daily.exits);
    if (!anyData) {
      showEmpty(canvasId, opts.emptyText);
      return null;
    }

    const datasets = [
      {
        label: "Entries",
        data: daily.entries,
        borderColor: PALETTE.primary,
        backgroundColor: PALETTE.primary,
      },
      {
        label: "Exits",
        data: daily.exits,
        borderColor: PALETTE.secondary,
        backgroundColor: PALETTE.secondary,
      },
    ];
    if (daily.avg_7d) {
      datasets.push({
        label: "7-day avg (total)",
        data: daily.avg_7d,
        borderColor: PALETTE.accent,
        backgroundColor: PALETTE.accent,
        borderDash: [5, 4],
        borderWidth: 2,
        pointRadius: 0,
        pointHoverRadius: 4,
      });
    }
    return line(canvasId, daily.labels, datasets, opts);
  }

  return {
    PALETTE: PALETTE,
    bar: bar,
    line: line,
    dailyTraffic: dailyTraffic,
    showEmpty: showEmpty,
  };
})();
