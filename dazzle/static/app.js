(() => {
  const state = {
    snapshot: null,
    activeTab: 0,
    tableState: {}, // panelId -> { query, sortCol, sortDir }
    todoFilter: {}, // panelId -> 'all' | 'open' | 'done'
    resizeObservers: [],
    ws: null,
    fetchTimer: null,
  };

  const els = {
    title: document.getElementById("app-title"),
    tabBar: document.getElementById("tab-bar"),
    grid: document.getElementById("grid-container"),
    banner: document.getElementById("config-banner"),
    conn: document.getElementById("conn-indicator"),
    refreshAll: document.getElementById("refresh-all-btn"),
  };

  function escapeHtml(text) {
    const div = document.createElement("div");
    div.textContent = text == null ? "" : String(text);
    return div.innerHTML;
  }

  function formatRelativeTime(isoString) {
    if (!isoString) return "never";
    const diffSec = Math.max(0, Math.round((Date.now() - Date.parse(isoString)) / 1000));
    if (diffSec < 10) return "just now";
    if (diffSec < 60) return `${diffSec}s ago`;
    if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
    if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
    return `${Math.floor(diffSec / 86400)}d ago`;
  }

  function statusClassForFrontmatter(statusValue) {
    const s = String(statusValue || "").toLowerCase();
    if (["on track", "on-track", "green", "ok", "healthy", "done", "complete"].includes(s)) {
      return "status-green";
    }
    if (["at risk", "at-risk", "amber", "yellow", "warn", "warning", "watch"].includes(s)) {
      return "status-amber";
    }
    if (["blocked", "red", "critical", "alert", "delayed", "off-track"].includes(s)) {
      return "status-red";
    }
    return "";
  }

  async function loadDashboard() {
    try {
      const resp = await fetch("/api/dashboard");
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      state.snapshot = await resp.json();
      render();
    } catch (err) {
      console.error("Failed to fetch dashboard:", err);
    }
  }

  function scheduleLoad() {
    clearTimeout(state.fetchTimer);
    state.fetchTimer = setTimeout(loadDashboard, 120);
  }

  function connectWebSocket() {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${location.host}/ws`);
    state.ws = ws;

    ws.onopen = () => {
      els.conn.classList.remove("offline");
      els.conn.querySelector(".conn-label").textContent = "Live";
    };

    ws.onmessage = () => {
      scheduleLoad();
    };

    ws.onclose = () => {
      els.conn.classList.add("offline");
      els.conn.querySelector(".conn-label").textContent = "Reconnecting";
      setTimeout(connectWebSocket, 2000);
    };
  }

  function clearResizeObservers() {
    state.resizeObservers.forEach((obs) => obs.disconnect());
    state.resizeObservers = [];
  }

  function render() {
    const snap = state.snapshot;
    if (!snap) return;

    document.title = snap.title || "Dazzle";
    els.title.textContent = snap.title || "Dazzle";

    if (snap.config_error) {
      els.banner.textContent = `Config error (showing last valid config): ${snap.config_error}`;
      els.banner.classList.remove("hidden");
    } else {
      els.banner.classList.add("hidden");
    }

    const tabs = snap.tabs || [];
    if (state.activeTab >= tabs.length) {
      state.activeTab = 0;
    }

    renderTabs(tabs);
    renderActiveTab(tabs[state.activeTab]);
  }

  function renderTabs(tabs) {
    els.tabBar.innerHTML = "";
    tabs.forEach((tab, idx) => {
      const btn = document.createElement("button");
      btn.className = `tab-btn${idx === state.activeTab ? " active" : ""}`;
      btn.textContent = tab.name;

      const hasAlert = tab.panels.some((p) => p.alert_level === "alert" || p.status === "error");
      const hasWarn = tab.panels.some((p) => p.alert_level === "warn" || p.status === "stale");
      if (hasAlert || hasWarn) {
        const dot = document.createElement("span");
        dot.className = `tab-dot ${hasAlert ? "alert" : "warn"}`;
        btn.appendChild(dot);
      }

      btn.addEventListener("click", () => {
        state.activeTab = idx;
        render();
      });
      els.tabBar.appendChild(btn);
    });
  }

  function renderActiveTab(tab) {
    clearResizeObservers();
    els.grid.innerHTML = "";
    if (!tab) {
      els.grid.innerHTML = `<div class="empty-state">No tabs configured in dashboard.yaml.</div>`;
      return;
    }

    const rows = tab.grid?.rows || 2;
    const cols = tab.grid?.cols || 2;
    els.grid.style.gridTemplateColumns = `repeat(${cols}, minmax(0, 1fr))`;
    els.grid.style.gridTemplateRows = `repeat(${rows}, minmax(0, 1fr))`;

    tab.panels.forEach((panel) => {
      const card = document.createElement("section");
      card.className = "panel";
      if (panel.alert_level === "warn") card.classList.add("alert-warn");
      if (panel.alert_level === "alert") card.classList.add("alert-alert");
      if (panel.col_span > 1) card.style.gridColumn = `span ${panel.col_span}`;
      if (panel.row_span > 1) card.style.gridRow = `span ${panel.row_span}`;

      card.appendChild(buildPanelHeader(panel));

      const body = document.createElement("div");
      body.className = `panel-body${panel.visual_type === "chart" ? " chart-body" : ""}`;
      card.appendChild(body);

      els.grid.appendChild(card);
      renderPanelBody(panel, body);
    });
  }

  function buildPanelHeader(panel) {
    const header = document.createElement("div");
    header.className = "panel-header";

    const title = document.createElement("div");
    title.className = "panel-title";
    title.textContent = panel.title;
    header.appendChild(title);

    const meta = document.createElement("div");
    meta.className = "panel-meta";

    if (panel.alert_level === "warn") {
      const b = document.createElement("span");
      b.className = "badge badge-warn";
      b.textContent = "Warn";
      meta.appendChild(b);
    } else if (panel.alert_level === "alert") {
      const b = document.createElement("span");
      b.className = "badge badge-alert";
      b.textContent = "Alert";
      meta.appendChild(b);
    }

    if (panel.status === "stale") {
      const b = document.createElement("span");
      b.className = "badge badge-stale";
      b.textContent = "Stale / Cached";
      if (panel.error) b.title = panel.error;
      meta.appendChild(b);
    } else if (panel.status === "error") {
      const b = document.createElement("span");
      b.className = "badge badge-error";
      b.textContent = "Error";
      if (panel.error) b.title = panel.error;
      meta.appendChild(b);
    }

    if (panel.last_updated) {
      const ts = document.createElement("span");
      ts.className = "timestamp";
      ts.dataset.iso = panel.last_updated;
      ts.textContent = formatRelativeTime(panel.last_updated);
      ts.title = new Date(panel.last_updated).toLocaleString();
      meta.appendChild(ts);
    }

    if (panel.source) {
      const btn = document.createElement("button");
      btn.className = "panel-refresh";
      btn.title = "Refresh this source";
      btn.textContent = "↻";
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        await fetch(`/api/sources/${encodeURIComponent(panel.source)}/refresh`, { method: "POST" });
        btn.disabled = false;
      });
      meta.appendChild(btn);
    }

    header.appendChild(meta);
    return header;
  }

  function renderPanelBody(panel, body) {
    if (panel.status === "error" && !panel.data && !panel.figure && !panel.kpi) {
      body.innerHTML = `<div class="error-box">${escapeHtml(panel.error || "Unknown error")}</div>`;
      return;
    }

    switch (panel.visual_type) {
      case "chart":
        renderChart(panel, body);
        break;
      case "kpi":
        renderKpi(panel, body);
        break;
      case "table":
        renderTable(panel, body);
        break;
      case "checklist":
        renderChecklist(panel, body);
        break;
      case "markdown_card":
        renderMarkdownCard(panel, body);
        break;
      case "html":
        renderHtmlPanel(panel, body);
        break;
      default:
        body.innerHTML = `<div class="empty-state">Unsupported visual type: ${escapeHtml(panel.visual_type)}</div>`;
    }
  }

  function renderChart(panel, body) {
    if (!panel.figure) {
      body.innerHTML = `<div class="empty-state">Waiting for chart data…</div>`;
      return;
    }
    const host = document.createElement("div");
    host.className = "chart-host";
    body.appendChild(host);

    const plotConfig = {
      responsive: true,
      displayModeBar: "hover",
      displaylogo: false,
      modeBarButtonsToRemove: ["lasso2d", "select2d"],
    };

    const draw = () => {
      if (window.Plotly) {
        window.Plotly.react(host, panel.figure.data || [], panel.figure.layout || {}, plotConfig);
      }
    };
    draw();

    const ro = new ResizeObserver(() => {
      if (window.Plotly && host.clientWidth > 0 && host.clientHeight > 0) {
        window.Plotly.Plots.resize(host);
      }
    });
    ro.observe(host);
    state.resizeObservers.push(ro);
  }

  function renderKpi(panel, body) {
    const kpi = panel.kpi;
    if (!kpi) {
      body.innerHTML = `<div class="empty-state">Waiting for metric…</div>`;
      return;
    }

    let formatted = "—";
    if (kpi.value !== null && kpi.value !== undefined) {
      if (typeof kpi.value === "number" && kpi.decimals != null) {
        formatted = kpi.value.toFixed(kpi.decimals);
      } else if (typeof kpi.value === "number") {
        formatted = kpi.value.toLocaleString();
      } else {
        formatted = String(kpi.value);
      }
      formatted = `${kpi.prefix || ""}${formatted}${kpi.suffix || ""}`;
    }

    let deltaHtml = "";
    if (kpi.delta !== null && kpi.delta !== undefined) {
      const num = Number(kpi.delta);
      const cls = num > 0 ? "up" : num < 0 ? "down" : "flat";
      const sign = num > 0 ? "+" : "";
      deltaHtml = `<span class="kpi-delta ${cls}">${sign}${num}</span>`;
    }

    let sparkHtml = "";
    if (Array.isArray(kpi.sparkline) && kpi.sparkline.length >= 2) {
      const pts = kpi.sparkline;
      const min = Math.min(...pts);
      const max = Math.max(...pts);
      const span = max - min || 1;
      const w = 240;
      const h = 40;
      const coords = pts
        .map((v, i) => {
          const x = (i / (pts.length - 1)) * w;
          const y = h - 4 - ((v - min) / span) * (h - 8);
          return `${x.toFixed(1)},${y.toFixed(1)}`;
        })
        .join(" ");
      sparkHtml = `
        <svg class="kpi-sparkline" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">
          <polyline fill="none" stroke="#38bdf8" stroke-width="2" points="${coords}" />
        </svg>`;
    }

    const valClass = panel.alert_level !== "normal" ? panel.alert_level : "";
    body.innerHTML = `
      <div class="kpi-wrap">
        <div class="kpi-label">${escapeHtml(kpi.label || panel.title)}</div>
        <div class="kpi-value-row">
          <div class="kpi-value ${valClass}">${escapeHtml(formatted)}</div>
          ${deltaHtml}
        </div>
        ${sparkHtml}
      </div>
    `;
  }

  function renderTable(panel, body) {
    const tbl = panel.data;
    if (!tbl || !tbl.rows) {
      body.innerHTML = `<div class="empty-state">Waiting for table data…</div>`;
      return;
    }

    const tState = (state.tableState[panel.id] ||= { query: "", sortCol: null, sortDir: 1 });
    const columns = tbl.columns || [];

    const toolbar = document.createElement("div");
    toolbar.className = "table-toolbar";

    const input = document.createElement("input");
    input.className = "table-search";
    input.placeholder = "Filter rows…";
    input.value = tState.query;
    toolbar.appendChild(input);

    const countEl = document.createElement("span");
    countEl.className = "table-count";
    toolbar.appendChild(countEl);
    body.appendChild(toolbar);

    const table = document.createElement("table");
    table.className = "data-table";
    body.appendChild(table);

    function drawTable() {
      const q = tState.query.trim().toLowerCase();
      let rows = tbl.rows.filter((row) =>
        !q ? true : columns.some((c) => String(row[c] ?? "").toLowerCase().includes(q))
      );

      if (tState.sortCol) {
        const col = tState.sortCol;
        const dir = tState.sortDir;
        rows = [...rows].sort((a, b) => {
          const av = a[col];
          const bv = b[col];
          if (typeof av === "number" && typeof bv === "number") return (av - bv) * dir;
          return String(av ?? "").localeCompare(String(bv ?? "")) * dir;
        });
      }

      countEl.textContent = `${rows.length} row${rows.length === 1 ? "" : "s"}`;
      table.innerHTML = "";

      const thead = document.createElement("thead");
      const tr = document.createElement("tr");
      columns.forEach((col) => {
        const th = document.createElement("th");
        const arrow = tState.sortCol === col ? (tState.sortDir === 1 ? " ▲" : " ▼") : "";
        th.textContent = col + arrow;
        th.addEventListener("click", () => {
          if (tState.sortCol === col) {
            tState.sortDir *= -1;
          } else {
            tState.sortCol = col;
            tState.sortDir = 1;
          }
          drawTable();
        });
        tr.appendChild(th);
      });
      thead.appendChild(tr);
      table.appendChild(thead);

      const tbody = document.createElement("tbody");
      rows.forEach((row) => {
        const rtr = document.createElement("tr");
        columns.forEach((col) => {
          const td = document.createElement("td");
          const val = row[col];
          if (typeof val === "string" && /^https?:\/\//i.test(val.trim())) {
            const a = document.createElement("a");
            a.href = val.trim();
            a.target = "_blank";
            a.rel = "noopener noreferrer";
            a.textContent = "Open ↗";
            td.appendChild(a);
          } else {
            td.textContent = val == null ? "" : String(val);
          }
          rtr.appendChild(td);
        });
        tbody.appendChild(rtr);
      });
      table.appendChild(tbody);
    }

    input.addEventListener("input", () => {
      tState.query = input.value;
      drawTable();
    });
    drawTable();
  }

  async function sendSourceAction(sourceId, action, payload) {
    const resp = await fetch(`/api/sources/${encodeURIComponent(sourceId)}/actions`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action, payload }),
    });
    if (!resp.ok) {
      const err = await resp.text();
      console.error("Action failed:", err);
    }
  }

  function renderChecklist(panel, body) {
    const payload = panel.data;
    if (!payload) {
      body.innerHTML = `<div class="empty-state">Waiting for tasks…</div>`;
      return;
    }

    const items = payload.items || [];
    const editable = Boolean(payload.meta?.editable);
    const activeFilter = state.todoFilter[panel.id] || "all";

    if (editable) {
      const controls = document.createElement("form");
      controls.className = "todo-controls";
      const input = document.createElement("input");
      input.className = "todo-input";
      input.placeholder = "Add task… (supports #tag and @YYYY-MM-DD)";
      const addBtn = document.createElement("button");
      addBtn.className = "todo-add-btn";
      addBtn.type = "submit";
      addBtn.textContent = "+ Add";
      controls.append(input, addBtn);

      controls.addEventListener("submit", async (e) => {
        e.preventDefault();
        const text = input.value.trim();
        if (!text) return;
        input.value = "";
        await sendSourceAction(panel.source, "add", { text });
      });
      body.appendChild(controls);
    }

    const filters = document.createElement("div");
    filters.className = "todo-filters";
    ["all", "open", "done"].forEach((mode) => {
      const pill = document.createElement("button");
      pill.className = `filter-pill${activeFilter === mode ? " active" : ""}`;
      const label =
        mode === "all"
          ? `All (${items.length})`
          : mode === "open"
          ? `Open (${items.filter((i) => !i.done).length})`
          : `Done (${items.filter((i) => i.done).length})`;
      pill.textContent = label;
      pill.addEventListener("click", () => {
        state.todoFilter[panel.id] = mode;
        render();
      });
      filters.appendChild(pill);
    });
    body.appendChild(filters);

    const visible = items.filter((item) => {
      if (activeFilter === "open") return !item.done;
      if (activeFilter === "done") return item.done;
      return true;
    });

    if (!visible.length) {
      const empty = document.createElement("div");
      empty.className = "empty-state";
      empty.textContent = "No tasks match this filter.";
      body.appendChild(empty);
      return;
    }

    let lastSection = null;
    visible.forEach((item) => {
      if (item.section && item.section !== lastSection) {
        const sec = document.createElement("div");
        sec.className = "todo-section";
        sec.textContent = item.section;
        body.appendChild(sec);
        lastSection = item.section;
      }

      const row = document.createElement("div");
      row.className = `todo-item${item.done ? " done" : ""}`;

      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = Boolean(item.done);
      cb.disabled = !editable;
      cb.addEventListener("change", () => {
        sendSourceAction(panel.source, "toggle", { line_no: item.line_no });
      });
      row.appendChild(cb);

      const textSpan = document.createElement("span");
      textSpan.className = "todo-text";
      textSpan.textContent = item.text;
      if (Array.isArray(item.tags)) {
        item.tags.forEach((tag) => {
          const tg = document.createElement("span");
          tg.className = "todo-tag";
          tg.textContent = `#${tag}`;
          textSpan.appendChild(tg);
        });
      }
      if (item.due) {
        const due = document.createElement("span");
        due.className = "todo-due";
        due.textContent = item.due;
        textSpan.appendChild(due);
      }
      row.appendChild(textSpan);

      if (editable) {
        const del = document.createElement("button");
        del.className = "todo-delete";
        del.title = "Delete task";
        del.textContent = "✕";
        del.addEventListener("click", () => {
          sendSourceAction(panel.source, "delete", { line_no: item.line_no });
        });
        row.appendChild(del);
      }

      body.appendChild(row);
    });
  }

  function renderMarkdownCard(panel, body) {
    const payload = panel.data;
    const docs = payload?.documents || [];
    const collapsible = payload?.collapsible !== false;

    if (!docs.length) {
      body.innerHTML = `<div class="empty-state">No markdown documents found.</div>`;
      return;
    }

    docs.forEach((doc) => {
      const card = document.createElement("article");
      card.className = "md-doc";

      const header = document.createElement("div");
      header.className = "md-doc-header";

      const title = document.createElement("div");
      title.className = "md-doc-title";
      title.textContent = doc.name || "Document";
      header.appendChild(title);

      const fm = doc.frontmatter || {};
      const pills = document.createElement("div");
      pills.className = "md-pills";
      if (fm.status) {
        const p = document.createElement("span");
        p.className = `md-pill ${statusClassForFrontmatter(fm.status)}`;
        p.textContent = String(fm.status);
        pills.appendChild(p);
      }
      ["owner", "priority", "updated"].forEach((key) => {
        if (fm[key]) {
          const p = document.createElement("span");
          p.className = "md-pill";
          p.textContent = `${key}: ${fm[key]}`;
          pills.appendChild(p);
        }
      });
      if (pills.childElementCount > 0) header.appendChild(pills);
      card.appendChild(header);

      const sections = doc.sections || [];
      if (collapsible && sections.some((s) => s.title)) {
        sections.forEach((sec, idx) => {
          if (!sec.title) {
            const intro = document.createElement("div");
            intro.className = "md-content";
            intro.innerHTML = sec.html || "";
            card.appendChild(intro);
          } else {
            const details = document.createElement("details");
            details.className = "md-section";
            if (idx <= 1) details.open = true;
            const summary = document.createElement("summary");
            summary.textContent = sec.title;
            const content = document.createElement("div");
            content.className = "md-content";
            content.innerHTML = sec.html || "";
            details.append(summary, content);
            card.appendChild(details);
          }
        });
      } else {
        const content = document.createElement("div");
        content.className = "md-content";
        content.innerHTML = doc.html || "";
        card.appendChild(content);
      }

      body.appendChild(card);
    });
  }

  function renderHtmlPanel(panel, body) {
    const data = panel.data || {};
    if (data.iframe_url) {
      const iframe = document.createElement("iframe");
      iframe.className = "html-iframe";
      iframe.src = data.iframe_url;
      iframe.setAttribute("sandbox", "allow-scripts allow-same-origin allow-forms");
      body.appendChild(iframe);
      return;
    }
    body.innerHTML = data.html || `<div class="empty-state">Empty HTML panel.</div>`;
  }

  els.refreshAll.addEventListener("click", async () => {
    els.refreshAll.disabled = true;
    await fetch("/api/refresh", { method: "POST" });
    els.refreshAll.disabled = false;
  });

  // Update relative timestamps every 15s without re-fetching data.
  setInterval(() => {
    document.querySelectorAll(".timestamp").forEach((el) => {
      if (el.dataset.iso) {
        el.textContent = formatRelativeTime(el.dataset.iso);
      }
    });
  }, 15000);

  loadDashboard();
  connectWebSocket();
})();
