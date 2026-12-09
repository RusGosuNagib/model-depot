(() => {
  "use strict";

  const app = document.getElementById("app");
  const engineBadge = document.getElementById("engine-badge");
  const clock = document.getElementById("clock");
  const SIMPLE_TS = new Intl.DateTimeFormat(undefined, {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
  const DT = new Intl.DateTimeFormat(undefined, {
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
  const NUM = new Intl.NumberFormat();
  const COLORS = ["#58a6ff", "#3fb950", "#d29922", "#f85149", "#bc8cff", "#39c5cf", "#ffa657", "#8b949e"];

  let refreshTimer = null;
  let logsTimer = null;
  let chartRange = new URLSearchParams(location.search).get("range") || "1h";
  let modelFilter = "";

  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [key, value] of Object.entries(attrs)) {
        if (value === null || value === undefined || value === false) continue;
        if (key === "class") node.className = value;
        else if (key === "text") node.textContent = value;
        else if (key.startsWith("on") && typeof value === "function") {
          node.addEventListener(key.slice(2), value);
        } else if (value === true) node.setAttribute(key, "");
        else node.setAttribute(key, String(value));
      }
    }
    append(node, children);
    return node;
  }

  function append(node, children) {
    for (const child of children.flat(Infinity)) {
      if (child === null || child === undefined || child === false) continue;
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
  }

  function clearTimers() {
    if (refreshTimer) clearInterval(refreshTimer);
    if (logsTimer) clearInterval(logsTimer);
    refreshTimer = null;
    logsTimer = null;
  }

  function resetRefreshTimer() {
    if (refreshTimer) clearInterval(refreshTimer);
    refreshTimer = null;
  }

  async function api(path) {
    const response = await fetch(path, { headers: { Accept: "application/json" }, cache: "no-store" });
    let body = null;
    let parseFailed = false;
    try {
      body = await response.json();
    } catch (_) {
      parseFailed = true;
    }
    if (!response.ok) {
      const code = body && (body.code || body.error);
      throw new Error(code ? `${path}: ${code}` : `${path}: HTTP ${response.status}`);
    }
    if (parseFailed) {
      throw new Error(`${path}: invalid JSON response`);
    }
    return body;
  }

  async function postJSON(path, body, method = "POST") {
    const response = await fetch(path, {
      method,
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(body || {}),
    });
    let data = null;
    try {
      data = await response.json();
    } catch (_) {
      data = null;
    }
    if (!response.ok) {
      const code = data && (data.code || data.error);
      throw new Error(code ? `${path}: ${code}` : `${path}: HTTP ${response.status}`);
    }
    return data;
  }

  function fmtInt(value) {
    const number = Number(value);
    return Number.isFinite(number) ? NUM.format(Math.round(number)) : "—";
  }

  function fmtBytes(value) {
    const number = Number(value);
    if (!Number.isFinite(number) || number <= 0) return "0 B";
    const units = ["B", "KiB", "MiB", "GiB", "TiB"];
    let index = 0;
    let scaled = number;
    while (scaled >= 1024 && index < units.length - 1) {
      scaled /= 1024;
      index += 1;
    }
    return `${scaled.toFixed(index >= 3 ? 1 : 0)} ${units[index]}`;
  }

  function fmtMs(value) {
    const number = Number(value);
    if (!Number.isFinite(number)) return "—";
    if (number >= 1000) return `${(number / 1000).toFixed(1)} s`;
    return `${number.toFixed(0)} ms`;
  }

  function fmtRate(value) {
    const number = Number(value);
    if (!Number.isFinite(number)) return "—";
    return number >= 10 ? number.toFixed(0) : number.toFixed(2);
  }

  function fmtTime(value) {
    if (!value) return "—";
    const date = typeof value === "number" ? new Date(value * 1000) : new Date(value);
    return Number.isNaN(date.getTime()) ? String(value) : DT.format(date);
  }

  function fmtClock(value) {
    if (!value) return "—";
    const date = typeof value === "number" ? new Date(value * 1000) : new Date(value);
    return Number.isNaN(date.getTime()) ? String(value) : SIMPLE_TS.format(date);
  }

  function formatValue(value, unit) {
    const number = Number(value);
    if (!Number.isFinite(number)) return "—";
    switch (unit) {
      case "bytes":
        return fmtBytes(number);
      case "bytes_per_second":
        return `${fmtBytes(number)}/s`;
      case "percent":
        return `${number.toFixed(number < 10 ? 1 : 0)}%`;
      case "celsius":
        return `${number.toFixed(0)}°C`;
      case "ms":
        return fmtMs(number);
      case "per_second":
        return `${fmtRate(number)}/s`;
      default:
        return fmtRate(number);
    }
  }

  function stateClass(state) {
    switch (state) {
      case "hot":
      case "warm":
      case "ready":
        return "ok";
      case "loading":
      case "starting":
      case "unloading":
      case "stopping":
        return "warn";
      case "failed":
      case "unavailable":
        return "bad";
      case "cold":
      case "stopped":
        return "info";
      default:
        return "unknown";
    }
  }

  function verdictClass(verdict) {
    if (verdict === "fits" || verdict === "forced" || verdict === "streamed") return "ok";
    if (verdict === "too_big" || verdict === "error" || verdict === "unlaunchable") return "bad";
    return "unknown";
  }

  function badge(text, kind) {
    return el("span", { class: `badge ${kind || "unknown"}`, text: text === undefined || text === null ? "—" : String(text) });
  }

  function stateBadge(state) {
    const value = state || "cold";
    return badge(value, stateClass(value));
  }

  function card(label, value, hint) {
    return el(
      "div",
      { class: "card" },
      el("div", { class: "label", text: label }),
      el("div", { class: "value", text: value }),
      hint ? el("div", { class: "hint", text: hint }) : null,
    );
  }

  function panel(title, ...children) {
    return el("section", { class: "panel" }, title ? el("h2", { text: title }) : null, ...children);
  }

  function table(headers, rows, numeric) {
    const thead = el(
      "thead",
      null,
      el(
        "tr",
        null,
        headers.map((header, index) =>
          el("th", { class: numeric && numeric.includes(index) ? "num" : null, text: header }),
        ),
      ),
    );
    const tbody = el("tbody", null, rows.length ? rows : [
      el("tr", null, el("td", { colspan: headers.length, class: "muted", text: "Nothing to show." })),
    ]);
    return el("div", { class: "table-wrap" }, el("table", null, thead, tbody));
  }

  function errorBox(error) {
    return el("div", { class: "error", text: `Request failed: ${error && error.message ? error.message : error}` });
  }

  function updateEngine(ok) {
    if (!engineBadge) return;
    engineBadge.textContent = ok ? "engine ready" : "engine unreachable";
    engineBadge.className = `badge ${ok ? "ok" : "bad"}`;
  }

  function pageHead(title, subtitle) {
    return el(
      "div",
      { class: "page-head" },
      el("div", null, el("h1", { text: title }), subtitle ? el("div", { class: "muted small", text: subtitle }) : null),
    );
  }

  function loadedModels(models) {
    return (models || []).filter((model) => ["hot", "warm", "loading", "unloading"].includes(model.state));
  }

  function modelRows(models, compact) {
    const query = modelFilter.trim().toLowerCase();
    const filtered = (models || []).filter((model) => {
      if (!query) return true;
      return `${model.id} ${model.quant} ${model.device} ${model.verdict}`.toLowerCase().includes(query);
    });
    const rows = filtered.map((model) => {
      const context = model.ctx_max
        ? `${model.context} (${model.ctx_min}–${model.ctx_max})`
        : String(model.context ?? "—");
      if (compact) {
        return el(
          "tr",
          null,
          el("td", null, el("a", { href: "/models", text: model.id })),
          el("td", null, stateBadge(model.state)),
          el("td", null, badge(model.verdict, verdictClass(model.verdict))),
          el("td", { class: "num", text: fmtBytes(model.size_bytes) }),
          el("td", { text: model.device || "—" }),
          el("td", { class: "num", text: fmtInt(model.context) }),
        );
      }
      return el(
        "tr",
        null,
        el("td", { class: "mono", text: model.id }),
        el("td", null, stateBadge(model.state)),
        el("td", null, badge(model.verdict, verdictClass(model.verdict))),
        el("td", { class: "num", text: fmtBytes(model.size_bytes) }),
        el("td", { text: model.quant || "—" }),
        el("td", { text: model.device || "—" }),
        el("td", { class: "num", text: context }),
        el("td", { text: model.tools ? "yes" : "no" }),
        el("td", { class: "small", text: model.last_error || model.reason_code || "—" }),
      );
    });
    const headers = compact
      ? ["Model", "State", "Verdict", "Size", "Device", "Context"]
      : ["Model", "State", "Verdict", "Size", "Quant", "Device", "Context", "Tools", "Last error"];
    return table(headers, rows, compact ? [3, 5] : [3, 6]);
  }

  function activityAggregateRows(aggregates) {
    return (aggregates || []).map((row) =>
      el(
        "tr",
        null,
        el("td", { class: "mono", text: row.model }),
        el("td", { text: row.task || "chat" }),
        el("td", null, badge(String(row.status), Number(row.status) >= 400 ? "bad" : "ok")),
        el("td", { class: "num", text: fmtInt(row.count) }),
        el("td", { class: "num", text: fmtInt(row.input_tokens) }),
        el("td", { class: "num", text: fmtInt(row.output_tokens) }),
        el("td", { class: "num", text: fmtInt(row.cache_tokens) }),
        el("td", { class: "num", text: fmtInt(row.reasoning_tokens) }),
        el("td", { class: "num", text: fmtMs(row.avg_duration_ms) }),
        el("td", { class: "num", text: fmtRate(row.avg_tokens_per_second) }),
      ),
    );
  }

  function recentRows(rows) {
    return (rows || []).map((row) =>
      el(
        "tr",
        null,
        el("td", { class: "small", text: fmtTime(row.ts) }),
        el("td", { class: "mono", text: row.model || "—" }),
        el("td", { text: row.task || "chat" }),
        el("td", null, badge(String(row.status), Number(row.status) >= 400 ? "bad" : "ok")),
        el("td", { class: "num", text: fmtInt(row.input_tokens) }),
        el("td", { class: "num", text: fmtInt(row.output_tokens) }),
        el("td", { class: "num", text: fmtMs(row.duration_ms) }),
        el("td", { class: "num", text: fmtRate(row.tokens_per_second) }),
        el("td", { class: "small", text: row.error || "—" }),
      ),
    );
  }

  async function renderOverview() {
    resetRefreshTimer();
    try {
      const [overview, activity] = await Promise.all([api("/api/overview"), api("/api/activity?limit=10")]);
      updateEngine(overview.engine_reachable);
      const totals = activity.totals || {};
      const loaded = loadedModels(overview.models);
      const resources = overview.resources || {};
      const accelerator = resources.accelerator || {};
      const cards = el(
        "div",
        { class: "cards" },
        card("Loaded models", `${overview.counts.loaded} / ${overview.counts.runnable}`, `${overview.counts.total} discovered`),
        card("Requests", fmtInt(totals.requests), "recorded by Activity"),
        card("Output tokens", fmtInt(totals.output_tokens), `${fmtInt(totals.input_tokens)} input`),
        card("Decode speed", fmtRate(totals.avg_tokens_per_second), "average tok/s"),
        card("Accelerator", accelerator.name || "CPU only", accelerator.memory_total_bytes ? fmtBytes(accelerator.memory_total_bytes) : fmtBytes(resources.system_memory_total_bytes)),
      );
      const stateText = loaded.length
        ? loaded.map((model) => `${model.id} (${model.state})`).join(", ")
        : "nothing loaded right now";
      app.replaceChildren(
        pageHead("Overview", `Updated ${fmtTime(overview.generated_at)}`),
        cards,
        panel("Currently loaded", el("p", { class: null, text: stateText })),
        panel("Models", modelRows(overview.models, true)),
        panel("Latest requests", table(
          ["Time", "Model", "Task", "Status", "Input", "Output", "Duration", "Tok/s", "Error"],
          recentRows(activity.recent),
          [4, 5, 6, 7],
        )),
      );
      refreshTimer = setInterval(renderOverview, 10000);
    } catch (error) {
      app.replaceChildren(pageHead("Overview"), errorBox(error));
    }
  }

  async function renderModels() {
    try {
      const data = await api("/api/models");
      updateEngine(data.engine_reachable ?? true);
      const filter = el("input", {
        type: "search",
        placeholder: "Filter models…",
        value: modelFilter,
        oninput: (event) => {
          modelFilter = event.target.value;
          tableHost.replaceChildren(modelRows(models, false));
        },
      });
      const models = data.models || [];
      const tableHost = el("div", null, modelRows(models, false));
      app.replaceChildren(
        pageHead("Models", `${models.length} discovered`),
        panel(
          "Inventory",
          el("div", { class: "toolbar" }, filter, el("span", { class: "muted small", text: "State is observed from llama-swap. Preflight: GET /preflight/<model> on this origin." })),
          tableHost,
        ),
      );
    } catch (error) {
      app.replaceChildren(pageHead("Models"), errorBox(error));
    }
  }

  async function renderActivity() {
    resetRefreshTimer();
    try {
      const data = await api("/api/activity?limit=100");
      updateEngine(data.engine_reachable);
      const totals = data.totals || {};
      app.replaceChildren(
        pageHead("Activity", `Updated ${fmtTime(data.generated_at)}`),
        el(
          "div",
          { class: "cards" },
          card("Requests", fmtInt(totals.requests)),
          card("Input tokens", fmtInt(totals.input_tokens)),
          card("Output tokens", fmtInt(totals.output_tokens)),
          card("Reasoning tokens", fmtInt(totals.reasoning_tokens)),
          card("Avg decode", fmtRate(totals.avg_tokens_per_second), "tok/s"),
        ),
        panel("By model", table(
          ["Model", "Task", "Status", "Requests", "Input", "Output", "Cache", "Reasoning", "Avg duration", "Tok/s"],
          activityAggregateRows(data.aggregates),
          [3, 4, 5, 6, 7, 8, 9],
        )),
        panel("Recent requests", table(
          ["Time", "Model", "Task", "Status", "Input", "Output", "Duration", "Tok/s", "Error"],
          recentRows(data.recent),
          [4, 5, 6, 7],
        )),
      );
      refreshTimer = setInterval(renderActivity, 15000);
    } catch (error) {
      app.replaceChildren(pageHead("Activity"), errorBox(error));
    }
  }

  function chart(host, panelData) {
    const series = (panelData.series || []).filter((item) => item.points && item.points.length);
    if (!series.length) {
      host.replaceChildren(
        el("div", { class: "empty", text: panelData.hint || "No data in this range." }),
      );
      return;
    }
    const NS = "http://www.w3.org/2000/svg";
    const width = 900;
    const height = 250;
    const pad = { left: 70, right: 44, top: 12, bottom: 30 };
    let xMin = Infinity;
    let xMax = -Infinity;
    let yMin = Infinity;
    let yMax = -Infinity;
    for (const item of series) {
      for (const point of item.points) {
        const x = Number(point[0]);
        const y = Number(point[1]);
        if (!Number.isFinite(x) || !Number.isFinite(y)) continue;
        if (x < xMin) xMin = x;
        if (x > xMax) xMax = x;
        if (y < yMin) yMin = y;
        if (y > yMax) yMax = y;
      }
    }
    if (!Number.isFinite(xMin) || !Number.isFinite(yMin)) {
      host.replaceChildren(
        el("div", { class: "empty", text: panelData.hint || "No data in this range." }),
      );
      return;
    }
    if (yMin > 0) yMin = 0;
    if (yMax === yMin) yMax = yMin + 1;
    if (xMax === xMin) xMax = xMin + 1;
    const sx = (x) => pad.left + ((x - xMin) / (xMax - xMin)) * (width - pad.left - pad.right);
    const sy = (y) => height - pad.bottom - ((y - yMin) / (yMax - yMin)) * (height - pad.top - pad.bottom);
    const svg = document.createElementNS(NS, "svg");
    svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", panelData.title);
    function node(tag, attrs) {
      const item = document.createElementNS(NS, tag);
      for (const [key, value] of Object.entries(attrs || {})) item.setAttribute(key, String(value));
      return item;
    }
    for (let index = 0; index <= 4; index += 1) {
      const value = yMin + ((yMax - yMin) * index) / 4;
      const y = sy(value);
      svg.append(node("line", { x1: pad.left, y1: y, x2: width - pad.right, y2: y, class: "grid" }));
      const label = node("text", { x: pad.left - 8, y: y + 4, "text-anchor": "end", class: "tick" });
      label.textContent = formatValue(value, panelData.unit);
      svg.append(label);
    }
    for (let index = 0; index <= 4; index += 1) {
      const value = xMin + ((xMax - xMin) * index) / 4;
      const x = sx(value);
      svg.append(node("line", { x1: x, y1: pad.top, x2: x, y2: height - pad.bottom, class: "grid" }));
      const label = node("text", { x, y: height - 8, "text-anchor": "middle", class: "tick" });
      label.textContent = fmtClock(value);
      svg.append(label);
    }
    svg.append(node("line", { x1: pad.left, y1: height - pad.bottom, x2: width - pad.right, y2: height - pad.bottom, class: "axis" }));
    svg.append(node("line", { x1: pad.left, y1: pad.top, x2: pad.left, y2: height - pad.bottom, class: "axis" }));
    series.forEach((item, index) => {
      const path = item.points
        .filter((point) => Number.isFinite(Number(point[0])) && Number.isFinite(Number(point[1])))
        .map((point, pointIndex) => `${pointIndex === 0 ? "M" : "L"}${sx(Number(point[0])).toFixed(1)},${sy(Number(point[1])).toFixed(1)}`)
        .join(" ");
      svg.append(node("path", { d: path, class: "series", stroke: COLORS[index % COLORS.length] }));
    });
    const legend = el("div", { class: "legend" });
    series.forEach((item, index) => {
      legend.append(el("span", null, el("i", { style: `background:${COLORS[index % COLORS.length]}` }), item.label || `series ${index + 1}`));
    });
    host.replaceChildren(svg, legend);
  }

  async function renderMetrics() {
    resetRefreshTimer();
    try {
      const [data, timeline] = await Promise.all([
        api(`/api/charts?range=${encodeURIComponent(chartRange)}`),
        api(`/api/state_timeline?range=${encodeURIComponent(chartRange)}`),
      ]);
      if (!data) throw new Error("/api/charts returned an empty response");
      updateEngine(data.engine_reachable);
      const buttons = ["15m", "1h", "6h", "24h"].map((range) =>
        el("button", {
          class: range === chartRange ? "active" : null,
          text: range,
          onclick: () => {
            chartRange = range;
            const url = new URL(location.href);
            url.searchParams.set("range", range);
            history.replaceState(null, "", url);
            clearTimers();
            renderMetrics();
          },
        }),
      );
      const header = pageHead("Metrics", data.enabled ? `Range ${data.range} · step ${data.step}s` : "Prometheus is unavailable");
      if (!data.enabled) {
        app.replaceChildren(
          header,
          el("div", { class: "empty", text: "Charts need the monitoring profile (Prometheus). Model state and Activity still work without it." }),
        );
        return;
      }
      const timelineHost = el("div");
      renderTimeline(timelineHost, timeline);
      const grid = el("div", { class: "grid-2" });
      for (const panelData of data.panels || []) {
        const host = el("div", { class: "chart" });
        chart(host, panelData);
        grid.append(panel("", el("h2", { text: panelData.title }), host));
      }
      app.replaceChildren(
        header,
        el("div", { class: "toolbar" }, el("span", { class: "muted small", text: "Range:" }), buttons),
        panel("Model state timeline", timelineHost),
        grid,
      );
      refreshTimer = setInterval(renderMetrics, 30000);
    } catch (error) {
      app.replaceChildren(pageHead("Metrics"), errorBox(error));
    }
  }

  function logLine(row) {
    const ts = el("span", { class: "log-ts", text: fmtTime(row.ts) });
    const service = el("span", { class: "log-service", text: row.service || row.container || "" });
    let level = "info";
    let text = row.line || "";
    try {
      const parsed = JSON.parse(text);
      if (parsed && typeof parsed === "object") {
        level = String(parsed.level || "info").toLowerCase();
        const parts = [];
        if (parsed.component) parts.push(parsed.component);
        if (parsed.op) parts.push(parsed.op);
        const rest = Object.entries(parsed)
          .filter(([key]) => !["ts", "level", "component", "op"].includes(key))
          .map(([key, value]) => `${key}=${value}`)
          .join(" ");
        text = `${parts.join("/")}${parts.length ? " " : ""}${rest}`.trim() || row.line;
      }
    } catch (_) {
      // Not JSON: show the raw line.
    }
    return el(
      "div",
      { class: "log-line" },
      ts,
      service,
      el("span", { class: `log-level ${level}`, text: level }),
      el("span", { class: "log-text", text }),
    );
  }

  async function loadLogs(service, limit, auto) {
    const host = document.getElementById("log-host");
    if (!host) return;
    try {
      const data = await api(`/api/logs?service=${encodeURIComponent(service)}&limit=${limit}`);
      updateEngine(data.engine_reachable);
      if (!data.enabled) {
        host.replaceChildren(el("div", { class: "empty", text: "Logs need the monitoring profile (Loki)." }));
        return;
      }
      if (!data.lines || !data.lines.length) {
        host.replaceChildren(el("div", { class: "empty", text: "No log lines in the last hour." }));
        return;
      }
      host.replaceChildren(el("div", { class: "log-lines" }, data.lines.map(logLine)));
      if (!auto) host.scrollTop = 0;
    } catch (error) {
      host.replaceChildren(errorBox(error));
    }
  }

  async function renderLogs() {
    const services = ["all", "control", "llama-swap", "prometheus", "grafana", "loki", "alloy", "cadvisor"];
    const select = el(
      "select",
      { onchange: () => { clearTimers(); loadLogs(select.value, limit.value, false); } },
      services.map((service) => el("option", { value: service, text: service })),
    );
    const limit = el("select", { onchange: () => loadLogs(select.value, limit.value, false) },
      [50, 100, 200, 500].map((value) => el("option", { value, text: `${value} lines`, selected: value === 200 })),
    );
    const auto = el("input", { type: "checkbox", checked: true });
    const autoLabel = el("label", { class: "check" }, auto, "auto-refresh");
    const reload = el("button", { text: "Refresh", onclick: () => loadLogs(select.value, limit.value, false) });
    const host = el("div", { id: "log-host" });
    app.replaceChildren(
      pageHead("Logs", "Container logs from Loki; last hour."),
      panel("", el("div", { class: "toolbar" }, select, limit, reload, autoLabel), host),
    );
    await loadLogs(select.value, limit.value, false);
    logsTimer = setInterval(() => {
      if (auto.checked) loadLogs(select.value, limit.value, true);
    }, 5000);
  }

  async function renderDiagnostics() {
    try {
      const data = await api("/api/diagnostics");
      updateEngine(data.engine_reachable);
      const readiness = data.readiness || {};
      const checks = readiness.checks || {};
      const resources = data.resources || {};
      const accelerator = resources.accelerator || {};
      const capture = data.capture || {};
      const checkRows = Object.entries(checks).map(([name, check]) =>
        el(
          "tr",
          null,
          el("td", { text: name }),
          el("td", null, badge(check.ok ? "ok" : "failed", check.ok ? "ok" : "bad")),
          el("td", { class: "small", text: check.error || (check.models !== undefined ? `${check.models} models` : "—") }),
        ),
      );
      const endpointRows = (data.endpoints || []).map((endpoint) =>
        el(
          "tr",
          null,
          el(
            "td",
            null,
            endpoint.path.includes("<")
              ? el("span", { class: "mono", text: endpoint.path })
              : el("a", { href: endpoint.path, text: endpoint.path }),
          ),
          el("td", { text: endpoint.label }),
        ),
      );
      app.replaceChildren(
        pageHead("Diagnostics", `Updated ${fmtTime(data.generated_at)}`),
        el(
          "div",
          { class: "cards" },
          card("Readiness", readiness.code || "unknown", readiness.ok ? "all checks passed" : "see checks below"),
          card("Engine", data.engine_reachable ? "reachable" : "unreachable"),
          card("Platform", resources.platform || "—"),
          card("Memory", fmtBytes(resources.system_memory_total_bytes), `${fmtBytes(resources.system_memory_budget_bytes)} budget`),
          card("Captures", capture.enabled ? `on (${capture.buffer_mb} MB)` : "off", capture.enabled ? `retained ${capture.retention_hours} h` : "prompt text is not stored"),
        ),
        panel("Readiness checks", table(["Check", "Result", "Detail"], checkRows)),
        panel(
          "Resources",
          el(
            "dl",
            { class: "kv" },
            el("dt", { text: "Platform" }),
            el("dd", { text: resources.platform || "—" }),
            el("dt", { text: "Memory model" }),
            el("dd", { text: resources.memory_model || "—" }),
            el("dt", { text: "System memory" }),
            el("dd", { text: fmtBytes(resources.system_memory_total_bytes) }),
            el("dt", { text: "System budget" }),
            el("dd", { text: fmtBytes(resources.system_memory_budget_bytes) }),
            el("dt", { text: "Accelerator" }),
            el("dd", { text: accelerator.name || "none" }),
            el("dt", { text: "Accelerator memory" }),
            el("dd", { text: fmtBytes(accelerator.memory_total_bytes) }),
            el("dt", { text: "Models disk free" }),
            el("dd", { text: data.disk ? `${fmtBytes(data.disk.free_bytes)} of ${fmtBytes(data.disk.total_bytes)}` : "—" }),
          ),
        ),
        panel("Same-origin endpoints", table(["Path", "Purpose"], endpointRows)),
        panel(
          "Monitoring",
          el(
            "p",
            { class: "muted small" },
            `Charts query ${data.monitoring && data.monitoring.prometheus_url || "Prometheus"}; logs query ${data.monitoring && data.monitoring.loki_url || "Loki"}. `,
            "Start the monitoring profile if either section says it is unavailable.",
          ),
        ),
      );
    } catch (error) {
      app.replaceChildren(pageHead("Diagnostics"), errorBox(error));
    }
  }

  function renderTimeline(host, data) {
    if (!data || !data.enabled) {
      host.replaceChildren(el("div", { class: "empty", text: "State history needs Prometheus." }));
      return;
    }
    const models = data.models || [];
    if (!models.length) {
      host.replaceChildren(el("div", { class: "empty", text: "No state history in this range." }));
      return;
    }
    let start = Infinity;
    let end = -Infinity;
    const states = new Set();
    for (const model of models) {
      for (const segment of model.segments || []) {
        if (segment.start < start) start = segment.start;
        if (segment.end > end) end = segment.end;
        states.add(segment.state);
      }
    }
    if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) {
      host.replaceChildren(el("div", { class: "empty", text: "No state history in this range." }));
      return;
    }
    const span = end - start;
    const rows = models.map((model) => {
      const track = el("div", { class: "timeline-track" });
      for (const segment of model.segments || []) {
        const left = ((segment.start - start) / span) * 100;
        const width = Math.max(0.15, ((segment.end - segment.start) / span) * 100);
        track.append(
          el("span", {
            class: `timeline-seg state-${segment.state}`,
            style: `left:${left.toFixed(3)}%;width:${width.toFixed(3)}%`,
            title: `${segment.state}: ${fmtTime(segment.start)} – ${fmtTime(segment.end)}`,
          }),
        );
      }
      return el(
        "div",
        { class: "timeline-row" },
        el("span", { class: "timeline-model mono", text: model.model }),
        track,
      );
    });
    const axis = el(
      "div",
      { class: "timeline-axis" },
      el("span", { text: fmtTime(start) }),
      el("span", { text: fmtTime(start + span / 2) }),
      el("span", { text: fmtTime(end) }),
    );
    const legend = el("div", { class: "timeline-legend" });
    for (const state of Array.from(states).sort()) {
      legend.append(el("span", null, el("i", { class: `state-${state}` }), state));
    }
    host.replaceChildren(el("div", { class: "timeline" }, rows, axis), legend);
  }

  async function renderEngine() {
    try {
      const [data, models, logs] = await Promise.all([
        api("/api/engine"),
        api("/api/models"),
        api("/api/engine/logs?limit=300"),
      ]);
      updateEngine(data.engine_reachable);
      if (!data.enabled) {
        app.replaceChildren(
          pageHead("Engine", "llama-swap is not reachable"),
          el("div", { class: "empty", text: data.error || "The engine is unavailable." }),
        );
        return;
      }
      const running = new Map((data.running || []).map((item) => [item.model, item]));
      const inventory = (models.models || []).filter((model) => model.verdict !== "too_big" && model.verdict !== "error" && model.verdict !== "unlaunchable");
      const profileState = data.profiles || {};
      const profiles = profileState.profiles || [];
      const active = profileState.active || null;

      async function act(path, body, message, method) {
        if (message && !window.confirm(message)) return;
        try {
          await postJSON(path, body, method || "POST");
        } catch (error) {
          window.alert(error.message || String(error));
        }
        await renderEngine();
      }

      const runningRows = inventory.map((model) => {
        const info = running.get(model.id);
        const state = info ? info.state : model.state;
        return el(
          "tr",
          null,
          el("td", { class: "mono", text: model.id }),
          el("td", null, stateBadge(state)),
          el("td", { class: "num", text: info && info.ttl ? `${info.ttl}s` : "—" }),
          el("td", { class: "small", text: info && info.proxy ? info.proxy : "—" }),
          el("td", { class: "small mono", text: info && info.cmd ? info.cmd : "—" }),
          el(
            "td",
            null,
            info
              ? el("button", {
                  text: "Unload",
                  onclick: () => act("/api/engine/unload", { model: model.id }, `Unload ${model.id}?`),
                })
              : el("button", {
                  text: "Load",
                  onclick: () => act("/api/engine/load", { model: model.id }),
                }),
          ),
        );
      });
      const profileRows = profiles.map((profile) =>
        el(
          "tr",
          null,
          el("td", { class: "mono", text: profile.id }),
          el("td", null, active === profile.id ? badge("active", "ok") : badge("inactive", "info")),
          el("td", { class: "small", text: profile.description || "—" }),
          el("td", { class: "small mono", text: JSON.stringify(profile.pins || {}) }),
          el(
            "td",
            null,
            el("button", {
              text: active === profile.id ? "Deactivate" : "Activate",
              onclick: () =>
                act(
                  "/api/engine/profile",
                  { name: active === profile.id ? null : profile.id },
                  null,
                  "PUT",
                ),
            }),
          ),
        ),
      );
      const version = data.version || {};
      const hardware = data.hardware || {};
      const logText = logs.enabled ? (logs.lines || []).join("\n") : (logs.message || "Engine logs are unavailable.");
      app.replaceChildren(
        pageHead("Engine", "llama-swap controls and live state"),
        el(
          "div",
          { class: "cards" },
          card("Engine", "reachable", version.version ? `version ${version.version}` : "version unknown"),
          card("Inference", data.paused ? "paused" : "running", data.paused ? "requests are rejected" : "requests are accepted"),
          card("Active profile", active || "none", `${profiles.length} configured`),
          card("Running", `${running.size}`, "processes currently started"),
        ),
        panel(
          "Models",
          el(
            "div",
            { class: "toolbar" },
            el("button", {
              text: data.paused ? "Resume inference" : "Pause inference",
              onclick: () =>
                act(
                  data.paused ? "/api/engine/resume" : "/api/engine/pause",
                  {},
                  data.paused ? null : "Pause inference and unload every model?",
                ),
            }),
            el("button", {
              text: "Unload all",
              onclick: () => act("/api/engine/unload_all", {}, "Unload every running model?"),
            }),
            el("button", { text: "Refresh", onclick: () => renderEngine() }),
          ),
          table(
            ["Model", "State", "TTL", "Proxy", "Command", "Action"],
            runningRows,
            [2],
          ),
        ),
        panel("Profiles", table(["Profile", "State", "Description", "Pins", "Action"], profileRows)),
        panel(
          "Hardware snapshot",
          el("pre", { class: "log-lines", text: Object.keys(hardware).length ? JSON.stringify(hardware, null, 2) : "The engine did not report hardware." }),
        ),
        panel("Engine logs", el("pre", { class: "log-lines", text: logText })),
      );
    } catch (error) {
      app.replaceChildren(pageHead("Engine"), errorBox(error));
    }
  }

  const exploreQueries = {
    prom: 'up{job="llama-swap"}',
    loki: '{job="docker"}',
  };
  const exploreResults = { prom: null, loki: null };
  const exploreErrors = { prom: "", loki: "" };
  let exploreMode = new URLSearchParams(location.search).get("tab") === "loki" ? "loki" : "prom";

  function exploreOutput(host) {
    host.replaceChildren();
    if (exploreErrors[exploreMode]) {
      host.append(el("div", { class: "error", text: exploreErrors[exploreMode] }));
      return;
    }
    const data = exploreResults[exploreMode];
    if (!data) {
      host.append(el("div", { class: "empty", text: "Run a query to see the result." }));
      return;
    }
    if (exploreMode === "prom") {
      if (data.series && data.series.length) {
        const chartHost = el("div", { class: "chart" });
        chart(chartHost, { title: "Prometheus query", unit: "", series: data.series });
        host.append(chartHost);
      } else if (data.rows && data.rows.length) {
        host.append(
          table(
            ["Labels", "Value"],
            data.rows.map((row) =>
              el(
                "tr",
                null,
                el("td", { class: "small mono", text: JSON.stringify(row.labels) }),
                el("td", { class: "num", text: fmtRate(row.value) }),
              ),
            ),
          ),
        );
      } else {
        host.append(el("div", { class: "empty", text: "Query returned no data." }));
      }
      return;
    }
    if (!data.lines || !data.lines.length) {
      host.append(el("div", { class: "empty", text: "Query returned no log lines." }));
      return;
    }
    host.append(el("div", { class: "log-lines" }, data.lines.map(logLine)));
  }

  async function executeExplore() {
    const textarea = document.getElementById("explore-query");
    const range = document.getElementById("explore-range");
    if (!textarea || !range) return;
    exploreQueries[exploreMode] = textarea.value;
    const output = document.getElementById("explore-output");
    exploreErrors[exploreMode] = "";
    exploreResults[exploreMode] = null;
    if (output) output.replaceChildren(el("p", { class: "muted", text: "Running…" }));
    try {
      const params = new URLSearchParams({ query: textarea.value, range: range.value });
      const path = exploreMode === "prom" ? "/api/explore/prom" : "/api/explore/loki";
      exploreResults[exploreMode] = await api(`${path}?${params.toString()}`);
      updateEngine(exploreResults[exploreMode].engine_reachable);
    } catch (error) {
      exploreErrors[exploreMode] = error.message || String(error);
    }
    if (output) exploreOutput(output);
  }

  function renderExplore() {
    const url = new URL(location.href);
    exploreMode = url.searchParams.get("tab") === "loki" ? "loki" : "prom";
    const tabs = el(
      "div",
      { class: "toolbar" },
      el("button", { class: exploreMode === "prom" ? "active" : null, text: "Prometheus", onclick: () => switchExplore("prom") }),
      el("button", { class: exploreMode === "loki" ? "active" : null, text: "Loki", onclick: () => switchExplore("loki") }),
    );
    function switchExplore(mode) {
      exploreMode = mode;
      const next = new URL(location.href);
      next.searchParams.set("tab", mode);
      history.replaceState(null, "", next);
      renderExplore();
    }
    const textarea = el("textarea", {
      id: "explore-query",
      class: "query-input",
      rows: "3",
      spellcheck: "false",
      oninput: (event) => {
        exploreQueries[exploreMode] = event.target.value;
      },
    });
    textarea.value = exploreQueries[exploreMode];
    const range = el(
      "select",
      { id: "explore-range" },
      ["15m", "1h", "6h", "24h"].map((value) => el("option", { value, text: value, selected: value === chartRange })),
    );
    const output = el("div", { id: "explore-output" });
    app.replaceChildren(
      pageHead("Explore", exploreMode === "prom" ? "Arbitrary PromQL against Prometheus" : "Arbitrary LogQL against Loki"),
      panel(
        "",
        tabs,
        textarea,
        el(
          "div",
          { class: "toolbar" },
          range,
          el("button", { text: "Run query", onclick: () => executeExplore() }),
          el("span", { class: "muted small", text: exploreMode === "prom" ? 'Example: rate(llm_requests_total[5m])' : 'Example: {job="docker"} |= "error"' }),
        ),
        output,
      ),
    );
    exploreOutput(output);
    if (!exploreResults[exploreMode] && !exploreErrors[exploreMode]) {
      executeExplore();
    }
  }

  const CHAT_STORAGE_KEY = "model-depot.chat.v1";

  function loadChatState() {
    const fallback = { messages: [], model: "", system: "", temperature: 0.7, maxTokens: 512 };
    try {
      const raw = localStorage.getItem(CHAT_STORAGE_KEY);
      if (!raw) return fallback;
      const data = JSON.parse(raw);
      return {
        messages: Array.isArray(data.messages)
          ? data.messages
              .filter(
                (message) =>
                  message &&
                  (message.role === "user" || message.role === "assistant") &&
                  typeof message.content === "string",
              )
              .slice(-100)
          : [],
        model: typeof data.model === "string" ? data.model : "",
        system: typeof data.system === "string" ? data.system : "",
        temperature: Number.isFinite(data.temperature) ? data.temperature : 0.7,
        maxTokens: Number.isFinite(data.maxTokens) ? data.maxTokens : 512,
      };
    } catch (_) {
      return fallback;
    }
  }

  const chatState = loadChatState();
  const chatMessages = chatState.messages;
  let chatModel = chatState.model;
  let chatBusy = false;
  let lastChatSave = 0;

  function saveChat() {
    const modelSelect = document.getElementById("chat-model");
    const systemInput = document.getElementById("chat-system");
    const temperatureInput = document.getElementById("chat-temperature");
    const maxTokensInput = document.getElementById("chat-max-tokens");
    if (modelSelect) chatState.model = modelSelect.value;
    if (systemInput) chatState.system = systemInput.value;
    if (temperatureInput) chatState.temperature = Number(temperatureInput.value) || 0.7;
    if (maxTokensInput) chatState.maxTokens = Number(maxTokensInput.value) || 512;
    chatState.messages = chatMessages.slice(-100);
    try {
      localStorage.setItem(CHAT_STORAGE_KEY, JSON.stringify(chatState));
    } catch (_) {
      // Storage can be unavailable in private mode; the chat still works in memory.
    }
  }

  function scheduleChatSave() {
    const now = Date.now();
    if (now - lastChatSave > 400) {
      lastChatSave = now;
      saveChat();
    }
  }

  window.addEventListener("pagehide", saveChat);
  window.addEventListener("beforeunload", saveChat);

  function chatBubble(message) {
    return el("div", { class: `msg ${message.role}` }, message.content || "…");
  }

  function renderChatLog() {
    const log = document.getElementById("chat-log");
    if (!log) return;
    log.replaceChildren(...chatMessages.map(chatBubble));
    log.scrollTop = log.scrollHeight;
  }

  async function sendChat() {
    if (chatBusy) return;
    const input = document.getElementById("chat-input");
    const modelSelect = document.getElementById("chat-model");
    const systemInput = document.getElementById("chat-system");
    if (!input || !modelSelect) return;
    const text = input.value.trim();
    if (!text) return;
    chatModel = modelSelect.value;
    if (!chatModel) {
      window.alert("No runnable model is available.");
      return;
    }
    chatBusy = true;
    input.value = "";
    const system = systemInput ? systemInput.value.trim() : "";
    const temperature = Number(document.getElementById("chat-temperature")?.value || 0.7);
    const maxTokens = Number(document.getElementById("chat-max-tokens")?.value || 512);
    chatState.model = chatModel;
    chatState.system = system;
    chatState.temperature = temperature;
    chatState.maxTokens = maxTokens;
    chatMessages.push({ role: "user", content: text });
    const requestMessages = (system ? [{ role: "system", content: system }] : []).concat(
      chatMessages.map((message) => ({ role: message.role, content: message.content })),
    );
    const assistant = { role: "assistant", content: "" };
    chatMessages.push(assistant);
    renderChatLog();
    saveChat();
    try {
      const response = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
        body: JSON.stringify({
          model: chatModel,
          messages: requestMessages,
          temperature,
          max_tokens: maxTokens,
          stream: true,
        }),
      });
      if (!response.ok) {
        let detail = `HTTP ${response.status}`;
        try {
          const payload = await response.json();
          detail = payload.error || payload.code || detail;
        } catch (_) {
          // Keep the status code.
        }
        throw new Error(detail);
      }
      if (!response.body) throw new Error("streaming is not supported by this browser");
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let failed = false;
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split(/\r?\n/);
        buffer = lines.pop() || "";
        for (const line of lines) {
          if (!line.startsWith("data:")) continue;
          const chunk = line.slice(5).trim();
          if (!chunk) continue;
          if (chunk === "[DONE]") continue;
          let payload;
          try {
            payload = JSON.parse(chunk);
          } catch (_) {
            continue;
          }
          if (payload.error) {
            assistant.content += `\n[error] ${payload.error.message || payload.error}`;
            failed = true;
            continue;
          }
          const delta = payload.choices && payload.choices[0] && payload.choices[0].delta;
          if (delta && delta.content) {
            assistant.content += delta.content;
            renderChatLog();
            scheduleChatSave();
          }
        }
      }
      if (!assistant.content) assistant.content = failed ? "[empty response]" : "(empty response)";
    } catch (error) {
      assistant.content = `[error] ${error.message || error}`;
    } finally {
      chatBusy = false;
      renderChatLog();
      saveChat();
    }
  }

  async function renderPlayground() {
    try {
      const data = await api("/api/models");
      updateEngine(data.engine_reachable);
      const models = (data.models || []).filter((model) => model.verdict !== "too_big" && model.verdict !== "error" && model.verdict !== "unlaunchable");
      if (!models.length) {
        app.replaceChildren(
          pageHead("Playground", "Text chat through llama-swap"),
          el("div", { class: "empty", text: "No runnable model is available." }),
        );
        return;
      }
      if (!chatModel || !models.some((model) => model.id === chatModel)) {
        const loaded = models.find((model) => ["hot", "warm", "loading"].includes(model.state));
        chatModel = (loaded || models[0]).id;
      }
      const modelSelect = el(
        "select",
        {
          id: "chat-model",
          onchange: () => {
            chatModel = modelSelect.value;
            chatState.model = chatModel;
            saveChat();
          },
        },
        models.map((model) =>
          el("option", {
            value: model.id,
            text: `${model.id} (${model.state})`,
            selected: model.id === chatModel,
          }),
        ),
      );
      const systemInput = el("textarea", {
        id: "chat-system",
        rows: "4",
        placeholder: "Optional",
        oninput: () => {
          chatState.system = systemInput.value;
          scheduleChatSave();
        },
      });
      systemInput.value = chatState.system;
      const temperatureInput = el("input", {
        id: "chat-temperature",
        type: "number",
        min: "0",
        max: "2",
        step: "0.1",
        value: String(chatState.temperature),
        oninput: () => {
          chatState.temperature = Number(temperatureInput.value) || 0.7;
          scheduleChatSave();
        },
      });
      const maxTokensInput = el("input", {
        id: "chat-max-tokens",
        type: "number",
        min: "1",
        max: "32768",
        step: "1",
        value: String(chatState.maxTokens),
        oninput: () => {
          chatState.maxTokens = Number(maxTokensInput.value) || 512;
          scheduleChatSave();
        },
      });
      const settings = el(
        "aside",
        { class: "panel playground-settings" },
        el("h2", { text: "Request" }),
        el("label", { class: "field" }, el("span", { text: "Model" }), modelSelect),
        el("label", { class: "field" }, el("span", { text: "System prompt" }), systemInput),
        el("label", { class: "field" }, el("span", { text: "Temperature" }), temperatureInput),
        el("label", { class: "field" }, el("span", { text: "Max tokens" }), maxTokensInput),
        el("button", {
          text: "New chat",
          onclick: () => {
            chatMessages.length = 0;
            renderChatLog();
            saveChat();
          },
        }),
        el("p", {
          class: "muted small",
          text: "Text chat only. History is stored in this browser. The request is proxied to llama-swap with the server API key; do not expose this port to the internet.",
        }),
      );
      const chatLog = el("div", { id: "chat-log", class: "chat-log" });
      const input = el("textarea", {
        id: "chat-input",
        rows: "3",
        placeholder: "Message the model…",
        onkeydown: (event) => {
          if (event.key === "Enter" && !event.shiftKey) {
            event.preventDefault();
            sendChat();
          }
        },
      });
      app.replaceChildren(
        pageHead("Playground", "Text chat through llama-swap"),
        el(
          "div",
          { class: "playground" },
          settings,
          el(
            "section",
            { class: "panel playground-chat" },
            chatLog,
            el("div", { class: "composer" }, input, el("button", { class: "send", text: "Send", onclick: () => sendChat() })),
          ),
        ),
      );
      renderChatLog();
    } catch (error) {
      app.replaceChildren(pageHead("Playground"), errorBox(error));
    }
  }

  function route() {
    clearTimers();
    modelFilter = "";
    const path = location.pathname.replace(/\/+$/, "") || "/";
    const sections = {
      "/": ["overview", renderOverview],
      "/models": ["models", renderModels],
      "/activity": ["activity", renderActivity],
      "/engine": ["engine", renderEngine],
      "/graphs": ["metrics", renderMetrics],
      "/explore": ["explore", renderExplore],
      "/logs": ["logs", renderLogs],
      "/playground": ["playground", renderPlayground],
      "/diagnostics": ["diagnostics", renderDiagnostics],
    };
    const entry = sections[path];
    const section = entry ? entry[0] : "overview";
    for (const link of document.querySelectorAll(".nav a")) {
      link.classList.toggle("active", link.dataset.section === section);
    }
    const render = entry ? entry[1] : renderOverview;
    app.replaceChildren(el("p", { class: "muted", text: "Loading…" }));
    Promise.resolve(render()).catch((error) => app.replaceChildren(errorBox(error)));
  }

  function tickClock() {
    if (clock) clock.textContent = SIMPLE_TS.format(new Date());
  }

  tickClock();
  setInterval(tickClock, 1000);
  route();
})();
