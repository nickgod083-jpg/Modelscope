/*
 * ModelScope 2.0 — Reusable Multi-Chart Interactive Engine
 * Supports 13 visualization types using Chart.js v4 + native HTML/CSS Heatmap:
 *   line, area, bar, horizontalBar, groupedBar, stackedBar,
 *   scatter, bubble, radar, pie, donut, heatmap, timeline
 *
 * Strictly zero fabrication: missing values remain null/N/A and are never coerced to 0.
 * Respects prefers-reduced-motion and dark/light theme switching.
 */
(function () {
  const TYPE_LABELS = {
    line: "Line",
    area: "Area",
    bar: "Bar",
    horizontalBar: "Horizontal Bar",
    groupedBar: "Grouped Bar",
    stackedBar: "Stacked Bar",
    scatter: "Scatter",
    bubble: "Bubble",
    radar: "Radar",
    pie: "Pie",
    donut: "Donut",
    heatmap: "Heatmap",
    timeline: "Timeline",
  };

  const PALETTE_DARK = ["#FF3A26", "#FFFFFF", "#10B981", "#FF8A7A", "#A3A3A3", "#F59E0B", "#E5E5E5", "#991B1B"];
  const PALETTE_LIGHT = ["#E02814", "#171717", "#059669", "#FF6B5A", "#525252", "#D97706", "#404040", "#991B1B"];

  function palette() {
    const isLight = (document.documentElement.getAttribute("data-theme") || "dark") === "light";
    return isLight ? PALETTE_LIGHT : PALETTE_DARK;
  }

  function prefersReducedMotion() {
    return window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  }

  function alphaHex(hex, a) {
    if (!hex.startsWith("#") || hex.length !== 7) return hex;
    const r = parseInt(hex.slice(1, 3), 16);
    const g = parseInt(hex.slice(3, 5), 16);
    const b = parseInt(hex.slice(5, 7), 16);
    return `rgba(${r},${g},${b},${a})`;
  }

  function renderHeatmap(container, labels, datasets, unit) {
    const allVals = [];
    datasets.forEach((ds) => (ds.data || []).forEach((v) => {
      if (v !== null && v !== undefined && !Number.isNaN(Number(v))) allVals.push(Number(v));
    }));
    const minV = allVals.length ? Math.min(...allVals) : 0;
    const maxV = allVals.length ? Math.max(...allVals) : 1;
    const span = Math.max(0.0001, maxV - minV);
    const isLight = (document.documentElement.getAttribute("data-theme") || "dark") === "light";

    const esc = window.ModelScope.escapeHtml;
    let html = `<div class="heatmap-wrap"><table class="heatmap-table"><thead><tr><th>Series</th>`;
    labels.forEach((l) => { html += `<th>${esc(String(l).slice(0, 14))}</th>`; });
    html += `</tr></thead><tbody>`;
    datasets.forEach((ds) => {
      html += `<tr><td class="hm-row-label">${esc(ds.label)}</td>`;
      labels.forEach((lbl, idx) => {
        const raw = ds.data ? ds.data[idx] : null;
        if (raw === null || raw === undefined || Number.isNaN(Number(raw))) {
          html += `<td class="hm-cell hm-na" title="${esc(ds.label)} · ${esc(lbl)}: N/A">N/A</td>`;
        } else {
          const n = Number(raw);
          const norm = Math.max(0, Math.min(1, (n - minV) / span));
          const bg = isLight
            ? `rgba(224, 40, 20, ${(0.08 + norm * 0.68).toFixed(2)})`
            : `rgba(255, 58, 38, ${(0.08 + norm * 0.64).toFixed(2)})`;
          const textColor = norm > 0.58 ? "#ffffff" : "var(--text-primary)";
          const formatted = Number.isInteger(n) ? String(n) : n.toFixed(2);
          html += `<td class="hm-cell tabular" style="background:${bg};color:${textColor}" title="${esc(ds.label)} · ${esc(lbl)}: ${esc(formatted)}${esc(unit ? " " + unit : "")}">${esc(formatted)}</td>`;
        }
      });
      html += `</tr>`;
    });
    html += `</tbody></table></div>`;
    container.innerHTML = html;
  }

  function createInteractiveChart(config) {
    const {
      mountId,
      types = ["bar", "horizontalBar", "line"],
      defaultType = types[0],
      filename = "modelscope-chart",
      source = "ModelScope",
      unit = "",
      updated = "N/A",
      getData, // () => { labels, datasets, scatterDatasets?, bubbleDatasets?, radarLabels?, radarDatasets?, xTitle?, yTitle?, csvHeaders?, csvRows? }
    } = config;

    const card = document.getElementById(mountId);
    if (!card) return null;

    let currentType = defaultType;
    let instance = null;

    const esc = window.ModelScope.escapeHtml;
    const toolbar = card.querySelector(".chart-toolbar") || (() => {
      const tb = document.createElement("div");
      tb.className = "chart-toolbar";
      const wrap = card.querySelector(".chart-wrap");
      if (wrap) card.insertBefore(tb, wrap);
      else card.appendChild(tb);
      return tb;
    })();

    toolbar.innerHTML = `
      <select class="chart-type-select" aria-label="Select chart type">
        ${types.map((t) => `<option value="${t}" ${t === currentType ? "selected" : ""}>${TYPE_LABELS[t] || t}</option>`).join("")}
      </select>
      <div class="flex gap-2">
        <button type="button" class="btn btn-ghost btn-sm ct-btn-reset" title="Reset chart type">↺</button>
        <button type="button" class="btn btn-ghost btn-sm ct-btn-csv" title="Export chart data as CSV">CSV</button>
        <button type="button" class="btn btn-ghost btn-sm ct-btn-png" title="Download chart image">PNG</button>
      </div>`;

    const sel = toolbar.querySelector(".chart-type-select");
    const pngBtn = toolbar.querySelector(".ct-btn-png");
    const wrap = card.querySelector(".chart-wrap");

    function ensureCanvas() {
      let c = wrap.querySelector("canvas");
      if (!c) {
        wrap.innerHTML = "<canvas></canvas>";
        c = wrap.querySelector("canvas");
      }
      return c;
    }

    function render() {
      if (instance) {
        instance.destroy();
        instance = null;
      }
      const d = getData();
      if (!d || (!d.labels?.length && !d.scatterDatasets?.length && !d.bubbleDatasets?.length)) {
        wrap.innerHTML = `<div class="empty-state" style="padding:24px">No data available for current selection.</div>`;
        pngBtn.disabled = true;
        return;
      }

      const pal = palette();
      const cc = window.ModelScope.getChartColors();
      const anim = prefersReducedMotion() ? false : { duration: 420, easing: "easeOutQuart" };

      if (currentType === "heatmap") {
        pngBtn.disabled = true;
        renderHeatmap(wrap, d.labels, d.datasets, unit);
        return;
      }

      pngBtn.disabled = !window.Chart;
      if (!window.Chart) {
        const firstDs = (d.datasets && d.datasets[0]) || { data: [] };
        window.ModelScope.drawSimpleBarFallback(wrap, d.labels || [], firstDs.data || [], unit);
        return;
      }

      const canvas = ensureCanvas();
      let chartType = "bar";
      let dataObj = { labels: d.labels, datasets: [] };
      const options = {
        responsive: true,
        maintainAspectRatio: false,
        animation: anim,
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: {
            display: (d.datasets?.length || 0) > 1 || currentType === "pie" || currentType === "donut" || currentType === "scatter" || currentType === "bubble" || currentType === "radar",
            labels: { color: cc.tick, font: { size: 11 }, boxWidth: 12, usePointStyle: true },
          },
          tooltip: {
            backgroundColor: "rgba(0, 0, 0, 0.94)",
            titleColor: "#ffffff",
            bodyColor: "#d4d4d4",
            borderColor: "rgba(255, 58, 38, 0.55)",
            borderWidth: 1,
            padding: 10,
            cornerRadius: 8,
            callbacks: {
              afterBody: () => [`Source: ${source}${updated && updated !== "N/A" ? " · " + updated : ""}`],
            },
          },
        },
        scales: {
          x: {
            ticks: { color: cc.tick, font: { size: 10 }, maxRotation: 40 },
            grid: { color: cc.grid },
            title: d.xTitle ? { display: true, text: d.xTitle, color: cc.tick } : undefined,
          },
          y: {
            ticks: { color: cc.tick, font: { size: 10 } },
            grid: { color: cc.grid },
            title: d.yTitle || unit ? { display: true, text: d.yTitle || unit, color: cc.tick } : undefined,
          },
        },
      };

      if (currentType === "line" || currentType === "area" || currentType === "timeline") {
        chartType = "line";
        dataObj.datasets = (d.datasets || []).map((ds, i) => {
          const color = ds.color || pal[i % pal.length];
          return {
            label: ds.label,
            data: ds.data,
            borderColor: color,
            backgroundColor: alphaHex(color, currentType === "area" ? 0.22 : 0.08),
            fill: currentType === "area",
            tension: currentType === "timeline" ? 0.15 : 0.32,
            borderWidth: 2,
            pointRadius: currentType === "timeline" ? 4 : 3,
            pointHoverRadius: 6,
            spanGaps: false,
          };
        });
      } else if (currentType === "horizontalBar") {
        chartType = "bar";
        options.indexAxis = "y";
        options.interaction = { mode: "nearest", axis: "y", intersect: false };
        dataObj.datasets = (d.datasets || []).map((ds, i) => ({
          label: ds.label,
          data: ds.data,
          backgroundColor: ds.colors || ds.color || pal[i % pal.length],
          borderRadius: 4,
        }));
      } else if (currentType === "stackedBar") {
        chartType = "bar";
        options.scales.x.stacked = true;
        options.scales.y.stacked = true;
        dataObj.datasets = (d.datasets || []).map((ds, i) => ({
          label: ds.label,
          data: ds.data,
          backgroundColor: ds.color || pal[i % pal.length],
          borderRadius: 2,
        }));
      } else if (currentType === "bar" || currentType === "groupedBar") {
        chartType = "bar";
        dataObj.datasets = (d.datasets || []).map((ds, i) => ({
          label: ds.label,
          data: ds.data,
          backgroundColor: ds.colors || ds.color || pal[i % pal.length],
          borderRadius: 4,
        }));
      } else if (currentType === "pie" || currentType === "donut") {
        chartType = currentType === "donut" ? "doughnut" : "pie";
        delete options.scales;
        options.interaction = { mode: "nearest", intersect: true };
        options.plugins.legend.position = "bottom";
        const ds0 = (d.datasets && d.datasets[0]) || { label: "", data: [] };
        dataObj.datasets = [{
          label: ds0.label,
          data: ds0.data,
          backgroundColor: d.labels.map((_, i) => pal[i % pal.length]),
          borderColor: cc.border,
          borderWidth: 2,
        }];
      } else if (currentType === "radar") {
        chartType = "radar";
        delete options.scales;
        options.interaction = { mode: "index", intersect: false };
        options.scales = {
          r: {
            angleLines: { color: cc.grid },
            grid: { color: cc.grid },
            pointLabels: { color: cc.tick, font: { size: 11 } },
            ticks: { color: cc.tick, backdropColor: "transparent", font: { size: 9 } },
          },
        };
        dataObj.labels = d.radarLabels || d.labels;
        dataObj.datasets = (d.radarDatasets || d.datasets || []).map((ds, i) => {
          const color = ds.color || pal[i % pal.length];
          return {
            label: ds.label,
            data: ds.data,
            borderColor: color,
            backgroundColor: alphaHex(color, 0.16),
            borderWidth: 2,
            pointRadius: 3,
            spanGaps: false,
          };
        });
      } else if (currentType === "scatter") {
        chartType = "scatter";
        options.interaction = { mode: "nearest", intersect: true };
        options.plugins.tooltip.callbacks.label = (ctx) => {
          const raw = ctx.raw || {};
          return `${raw.lbl || ctx.dataset.label}: x=${raw.x}, y=${raw.y}`;
        };
        dataObj = {
          datasets: (d.scatterDatasets || []).map((ds, i) => ({
            label: ds.label,
            data: ds.data,
            backgroundColor: alphaHex(ds.color || pal[i % pal.length], 0.8),
            pointRadius: 5,
            pointHoverRadius: 8,
          })),
        };
      } else if (currentType === "bubble") {
        chartType = "bubble";
        options.interaction = { mode: "nearest", intersect: true };
        options.plugins.tooltip.callbacks.label = (ctx) => {
          const raw = ctx.raw || {};
          return `${raw.lbl || ctx.dataset.label}: x=${raw.x}, y=${raw.y}${raw.note ? " (" + raw.note + ")" : ""}`;
        };
        dataObj = {
          datasets: (d.bubbleDatasets || d.scatterDatasets || []).map((ds, i) => ({
            label: ds.label,
            data: (ds.data || []).map((pt) => ({ ...pt, r: pt.r || 6 })),
            backgroundColor: alphaHex(ds.color || pal[i % pal.length], 0.55),
            borderColor: ds.color || pal[i % pal.length],
            borderWidth: 1.5,
          })),
        };
      }

      instance = new Chart(canvas, { type: chartType, data: dataObj, options });
    }

    sel.addEventListener("change", () => {
      currentType = sel.value;
      render();
    });
    toolbar.querySelector(".ct-btn-reset").addEventListener("click", () => {
      currentType = defaultType;
      sel.value = defaultType;
      render();
    });
    toolbar.querySelector(".ct-btn-csv").addEventListener("click", () => {
      const d = getData();
      if (!d) return;
      if (d.csvHeaders && d.csvRows) {
        window.ModelScope.exportCsv(`${filename}.csv`, d.csvHeaders, d.csvRows);
        return;
      }
      if (d.labels && d.datasets?.length) {
        const headers = ["Label", ...d.datasets.map((ds) => ds.label)];
        const rows = d.labels.map((lbl, idx) => [lbl, ...d.datasets.map((ds) => ds.data[idx] ?? "N/A")]);
        window.ModelScope.exportCsv(`${filename}.csv`, headers, rows);
      } else if (d.scatterDatasets?.length) {
        const headers = ["Series", "Label", "X", "Y"];
        const rows = [];
        d.scatterDatasets.forEach((ds) => ds.data.forEach((pt) => rows.push([ds.label, pt.lbl || "", pt.x, pt.y])));
        window.ModelScope.exportCsv(`${filename}.csv`, headers, rows);
      }
    });
    pngBtn.addEventListener("click", () => {
      const canvas = wrap.querySelector("canvas");
      if (!canvas) return;
      const a = document.createElement("a");
      a.download = `${filename}-${currentType}.png`;
      a.href = canvas.toDataURL("image/png");
      a.click();
    });

    window.addEventListener("ms:theme-changed", render);
    render();
    return {
      refresh: render,
      setType: (t) => {
        if (types.includes(t)) { currentType = t; sel.value = t; render(); }
      },
      getType: () => currentType,
    };
  }

  window.ModelScopeCharts = { createInteractiveChart, TYPE_LABELS };
})();
