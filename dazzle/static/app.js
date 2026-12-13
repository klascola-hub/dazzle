(() => {
  const state = {
    snapshot: null,
    activeTab: 0,
    tableState: {}, // panelId -> { query, sortCol, sortDir }
    todoFilter: {}, // panelId -> 'all' | 'open' | 'done'
    todoSort: {}, // panelId -> { col: null | 'tag' | 'due', dir: 1 | -1 }
    agentState: {}, // panelId -> { selectedId, view, statusData, sessionDetail, externalItem }
    agentHooks: {}, // panelId -> { onEvent, onSessionsUpdated }
    panelTimers: [], // Interval IDs cleared whenever the active tab re-renders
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
    editBtn: document.getElementById("edit-mode-btn"),
    editBar: document.getElementById("edit-bar"),
    refreshAll: document.getElementById("refresh-all-btn"),
    logoutBtn: document.getElementById("logout-btn"),
  };

  /** Escape untrusted text before inserting into HTML template strings. */
  function escapeHtml(text) {
    const div = document.createElement("div");
    div.textContent = text == null ? "" : String(text);
    return div.innerHTML;
  }

  /** Format an ISO-8601 timestamp into a concise relative string (e.g. "3m ago"). */
  function formatRelativeTime(isoString) {
    if (!isoString) return "never";
    const diffSec = Math.max(0, Math.round((Date.now() - Date.parse(isoString)) / 1000));
    if (diffSec < 10) return "just now";
    if (diffSec < 60) return `${diffSec}s ago`;
    if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
    if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
    return `${Math.floor(diffSec / 86400)}d ago`;
  }

  /** Map Markdown frontmatter status words (e.g. "On Track", "At Risk") to badge CSS classes. */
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

  /** Fetch the full rendered dashboard snapshot from the backend and re-render. */
  async function loadDashboard() {
    try {
      const resp = await fetch("/api/dashboard");
      if (resp.status === 401) {
        location.href = "/login";
        return;
      }
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      state.snapshot = await resp.json();
      render();
    } catch (err) {
      console.error("Failed to fetch dashboard:", err);
    }
  }

  /** Debounce rapid WebSocket refresh signals into a single /api/dashboard fetch. */
  function scheduleLoad() {
    clearTimeout(state.fetchTimer);
    state.fetchTimer = setTimeout(loadDashboard, 120);
  }

  /** Open the live WebSocket channel and auto-reconnect on disconnect. */
  function connectWebSocket() {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${location.host}/ws`);
    state.ws = ws;

    ws.onopen = () => {
      els.conn.classList.remove("offline");
      els.conn.querySelector(".conn-label").textContent = "Live";
    };

    ws.onmessage = (evt) => {
      try {
        const msg = JSON.parse(evt.data);
        if (msg.type === "agent_event") {
          Object.values(state.agentHooks).forEach((h) => h.onEvent?.(msg.session_id, msg.event));
          return;
        }
        if (msg.type === "agent_sessions_updated") {
          Object.values(state.agentHooks).forEach((h) => h.onSessionsUpdated?.());
          return;
        }
      } catch (_err) {
        // Fallback to full dashboard refresh
      }
      scheduleLoad();
    };

    ws.onclose = () => {
      els.conn.classList.add("offline");
      els.conn.querySelector(".conn-label").textContent = "Reconnecting";
      setTimeout(connectWebSocket, 2000);
    };
  }

  /** Disconnect all Plotly ResizeObservers and per-tab polling timers before re-rendering. */
  function clearResizeObservers() {
    state.resizeObservers.forEach((obs) => obs.disconnect());
    state.resizeObservers = [];
    state.panelTimers.forEach((id) => clearInterval(id));
    state.panelTimers = [];
  }

  /** Render topbar metadata, tabs, edit toolbar, and the currently selected grid tab. */
  function render() {
    if (window.DazzleEditor?.isDragging?.()) {
      window.DazzleEditor.markPendingRender();
      return;
    }
    const snap = state.snapshot;
    if (!snap) return;

    document.title = snap.title || "Dazzle";
    els.title.textContent = snap.title || "Dazzle";
    if (els.logoutBtn) {
      els.logoutBtn.classList.toggle("hidden", !snap.auth_enabled);
    }

    if (snap.config_error) {
      els.banner.textContent = `Config error (showing last valid config): ${snap.config_error}`;
      els.banner.classList.remove("hidden");
    } else {
      els.banner.classList.add("hidden");
    }

    const tabs = snap.tabs || [];
    if (state.activeTab >= tabs.length) {
      state.activeTab = Math.max(0, tabs.length - 1);
    }

    renderTabs(tabs);
    window.DazzleEditor?.renderEditBar?.(els.editBar, snap, state.activeTab);
    renderActiveTab(tabs[state.activeTab]);
  }

  /** Render the tab bar with alert/warning indicator dots per tab. */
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

  /** Render all panels for the active tab into the viewport-locked CSS grid. */
  function renderActiveTab(tab) {
    clearResizeObservers();
    state.agentHooks = {};
    els.grid.innerHTML = "";
    if (!tab) {
      els.grid.innerHTML = `<div class="empty-state">No tabs configured in dashboard.yaml.</div>`;
      return;
    }

    const rows = tab.grid?.rows || 2;
    const cols = tab.grid?.cols || 2;
    els.grid.style.gridTemplateColumns = `repeat(${cols}, minmax(0, 1fr))`;
    els.grid.style.gridTemplateRows = `repeat(${rows}, minmax(0, 1fr))`;

    tab.panels.forEach((panel, panelIdx) => {
      const card = document.createElement("section");
      card.className = "panel";
      if (panel.alert_level === "warn") card.classList.add("alert-warn");
      if (panel.alert_level === "alert") card.classList.add("alert-alert");
      if (panel.col_span > 1) card.style.gridColumn = `span ${panel.col_span}`;
      if (panel.row_span > 1) card.style.gridRow = `span ${panel.row_span}`;

      const header = buildPanelHeader(panel);
      card.appendChild(header);

      const body = document.createElement("div");
      const extraBodyClass =
        panel.visual_type === "chart"
          ? " chart-body"
          : panel.visual_type === "agent" || panel.visual_type === "agent_monitor"
          ? " agent-body"
          : "";
      body.className = `panel-body${extraBodyClass}`;
      card.appendChild(body);

      window.DazzleEditor?.decoratePanel?.(
        card,
        header.querySelector(".panel-meta"),
        state.activeTab,
        panelIdx,
        panel,
        tab
      );

      els.grid.appendChild(card);
      renderPanelBody(panel, body);
    });

    window.DazzleEditor?.appendAddPanelSlot?.(els.grid, state.activeTab, tab);
  }

  /** Build a panel header containing its title, status/alert badges, timestamp, and refresh button. */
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

  /** Dispatch panel body rendering based on the configured visual type. */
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
      case "agent_monitor":
        renderAgentMonitor(panel, body);
        break;
      case "agent":
        if (panel.data?.read_only) {
          renderAgentMonitor(panel, body);
        } else {
          renderAgentPanel(panel, body);
        }
        break;
      default:
        body.innerHTML = `<div class="empty-state">Unsupported visual type: ${escapeHtml(panel.visual_type)}</div>`;
    }
  }

  /** Render an interactive Plotly figure and bind a ResizeObserver for responsive fitting. */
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

  /** Render a single KPI metric card with optional delta badge and inline SVG sparkline. */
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

  /** Render a searchable, sortable tabular panel with auto-linked HTTP(S) URLs. */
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

  /** Send a bidirectional mutation (add/toggle/edit/delete) to a writable data source. */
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

  /**
   * Remove inline due-date tokens (due:YYYY-MM-DD or @YYYY-MM-DD) from task text
   * so due dates only render once via the styled badge.
   *
   * @param {string} text - Raw or cached task text.
   * @returns {string} Cleaned task text without redundant inline due tokens.
   */
  function stripDueToken(text) {
    return String(text || "")
      .replace(/(?:^|\s)(?:due:|@)\d{4}-\d{2}-\d{2}\b/g, "")
      .replace(/\s{2,}/g, " ")
      .trim();
  }

  /**
   * Remove inline #tag tokens from task text so tags only render in the Tag column.
   *
   * @param {string} text - Raw or cached task text.
   * @returns {string} Cleaned task text without inline hashtags.
   */
  function stripTagTokens(text) {
    return String(text || "")
      .replace(/(?:^|\s)#[A-Za-z0-9_-]+/g, "")
      .replace(/\s{2,}/g, " ")
      .trim();
  }

  /**
   * Compare two checklist entries by tag or due date while always placing
   * entries missing that field at the bottom of their heading group.
   *
   * @param {{item: object, origIdx: number}} a - First task entry with original index.
   * @param {{item: object, origIdx: number}} b - Second task entry with original index.
   * @param {"tag"|"due"} col - Active sort column.
   * @param {1|-1} dir - Sort direction (1 = ascending, -1 = descending).
   * @returns {number} Standard comparator result.
   */
  function compareTodoEntries(a, b, col, dir) {
    const getSortKey = (entry) => {
      if (col === "due") {
        return entry.item.due ? String(entry.item.due) : "";
      }
      if (col === "tag") {
        const tags = Array.isArray(entry.item.tags) ? entry.item.tags : [];
        if (!tags.length) return "";
        return [...tags]
          .map((t) => String(t).toLowerCase())
          .sort()
          .join(" ");
      }
      return "";
    };
    const av = getSortKey(a);
    const bv = getSortKey(b);
    // Keep undated/untagged tasks below tasks that have a value regardless of sort direction.
    if (!av && !bv) return a.origIdx - b.origIdx;
    if (!av) return 1;
    if (!bv) return -1;
    const cmp = av.localeCompare(bv) * dir;
    return cmp !== 0 ? cmp : a.origIdx - b.origIdx;
  }

  /** Render a bidirectional checklist panel with Tag/Due columns and per-heading sorting. */
  function renderChecklist(panel, body) {
    const payload = panel.data;
    if (!payload) {
      body.innerHTML = `<div class="empty-state">Waiting for tasks…</div>`;
      return;
    }

    const items = payload.items || [];
    const editable = Boolean(payload.meta?.editable);
    const hiddenCompleted = Number(payload.meta?.hidden_completed || 0);
    const sortState = (state.todoSort[panel.id] ||= { col: null, dir: 1 });

    if (editable) {
      const controls = document.createElement("form");
      controls.className = "todo-controls";
      const input = document.createElement("input");
      input.className = "todo-input";
      input.placeholder = "Add task… (supports #tag and due:YYYY-MM-DD)";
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
    const filterButtons = [];
    ["all", "open", "done"].forEach((mode) => {
      const pill = document.createElement("button");
      pill.type = "button";
      const label =
        mode === "all"
          ? `All (${items.length})`
          : mode === "open"
          ? `Open (${items.filter((i) => !i.done).length})`
          : `Done (${items.filter((i) => i.done).length})`;
      pill.textContent = label;
      pill.addEventListener("click", () => {
        state.todoFilter[panel.id] = mode;
        drawChecklist();
      });
      filters.appendChild(pill);
      filterButtons.push({ mode, pill });
    });
    if (hiddenCompleted > 0) {
      const note = document.createElement("span");
      note.className = "todo-hidden-note";
      note.textContent = `${hiddenCompleted} older done hidden`;
      note.title =
        "Older completed tasks remain saved in the source file/list and are hidden by completed_retention_days.";
      filters.appendChild(note);
    }
    body.appendChild(filters);

    const listHost = document.createElement("div");
    listHost.className = "todo-list-host";
    body.appendChild(listHost);

    /** Toggle sort state for a checklist column (asc → desc → original file order). */
    function cycleTodoSort(col) {
      if (sortState.col !== col) {
        sortState.col = col;
        sortState.dir = 1;
      } else if (sortState.dir === 1) {
        sortState.dir = -1;
      } else {
        sortState.col = null;
        sortState.dir = 1;
      }
      drawChecklist();
    }

    /** Render the checklist table grouped by original Markdown headings with optional per-heading sort. */
    function drawChecklist() {
      const activeFilter = state.todoFilter[panel.id] || "all";
      filterButtons.forEach(({ mode, pill }) => {
        pill.className = `filter-pill${activeFilter === mode ? " active" : ""}`;
      });

      listHost.innerHTML = "";

      const visible = items.filter((item) => {
        if (activeFilter === "open") return !item.done;
        if (activeFilter === "done") return item.done;
        return true;
      });

      if (!visible.length) {
        const empty = document.createElement("div");
        empty.className = "empty-state";
        empty.textContent = "No tasks match this filter.";
        listHost.appendChild(empty);
        return;
      }

      // Preserve the exact heading order from the Markdown file and sort only within each heading.
      const groups = [];
      const groupMap = new Map();
      visible.forEach((item, idx) => {
        const secKey = item.section || "";
        if (!groupMap.has(secKey)) {
          const grp = { section: secKey, entries: [] };
          groupMap.set(secKey, grp);
          groups.push(grp);
        }
        groupMap.get(secKey).entries.push({ item, origIdx: idx });
      });

      if (sortState.col) {
        groups.forEach((grp) => {
          grp.entries.sort((a, b) => compareTodoEntries(a, b, sortState.col, sortState.dir));
        });
      }

      const table = document.createElement("table");
      table.className = "todo-table";
      const colSpan = editable ? 5 : 4;

      const thead = document.createElement("thead");
      const headerRow = document.createElement("tr");

      const thCheck = document.createElement("th");
      thCheck.className = "todo-col-check";
      headerRow.appendChild(thCheck);

      const thTask = document.createElement("th");
      thTask.className = "todo-col-task";
      thTask.textContent = "Task";
      headerRow.appendChild(thTask);

      /** Build a clickable, keyboard-accessible sortable column header cell. */
      function buildSortHeader(colKey, label, extraClass) {
        const th = document.createElement("th");
        const isActive = sortState.col === colKey;
        th.className = `${extraClass} todo-sortable${isActive ? " active" : ""}`;
        th.tabIndex = 0;
        th.setAttribute("role", "button");
        th.setAttribute(
          "aria-sort",
          isActive ? (sortState.dir === 1 ? "ascending" : "descending") : "none"
        );
        th.title = `Click to sort within each heading by ${label.toLowerCase()} (asc → desc → original order)`;

        const lbl = document.createElement("span");
        lbl.textContent = label;
        const indicator = document.createElement("span");
        indicator.className = "todo-sort-indicator";
        indicator.textContent = isActive ? (sortState.dir === 1 ? "▲" : "▼") : "⇅";
        th.append(lbl, indicator);

        th.addEventListener("click", () => cycleTodoSort(colKey));
        th.addEventListener("keydown", (e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            cycleTodoSort(colKey);
          }
        });
        return th;
      }

      headerRow.appendChild(buildSortHeader("tag", "Tag", "todo-col-tag"));
      headerRow.appendChild(buildSortHeader("due", "Due", "todo-col-due"));

      if (editable) {
        const thAct = document.createElement("th");
        thAct.className = "todo-col-action";
        headerRow.appendChild(thAct);
      }

      thead.appendChild(headerRow);
      table.appendChild(thead);

      const tbody = document.createElement("tbody");

      groups.forEach((grp, grpIdx) => {
        if (grp.section) {
          const secRow = document.createElement("tr");
          secRow.className = `todo-section-row${grpIdx === 0 ? " first" : ""}`;
          const secCell = document.createElement("td");
          secCell.colSpan = colSpan;
          secCell.textContent = grp.section;
          secRow.appendChild(secCell);
          tbody.appendChild(secRow);
        }

        grp.entries.forEach(({ item }) => {
          const row = document.createElement("tr");
          row.className = `todo-item${item.done ? " done" : ""}`;

          const tdCheck = document.createElement("td");
          tdCheck.className = "todo-col-check";
          const cb = document.createElement("input");
          cb.type = "checkbox";
          cb.checked = Boolean(item.done);
          cb.disabled = !editable;
          cb.addEventListener("change", () => {
            sendSourceAction(panel.source, "toggle", {
              id: item.id,
              line_no: item.line_no,
              done: cb.checked,
            });
          });
          tdCheck.appendChild(cb);
          row.appendChild(tdCheck);

          const tdTask = document.createElement("td");
          tdTask.className = "todo-col-task";
          const textSpan = document.createElement("span");
          textSpan.className = "todo-text";
          // Strip inline due/tag tokens so they only display in their dedicated columns.
          let displayText = item.text || "";
          if (item.due) displayText = stripDueToken(displayText);
          if (Array.isArray(item.tags) && item.tags.length) {
            displayText = stripTagTokens(displayText);
          }
          textSpan.textContent = displayText;
          tdTask.appendChild(textSpan);
          if (item.done && item.completed_at) {
            const doneBadge = document.createElement("span");
            doneBadge.className = "todo-done-date";
            doneBadge.textContent = `done:${item.completed_at}`;
            tdTask.appendChild(doneBadge);
          }
          row.appendChild(tdTask);

          const tdTag = document.createElement("td");
          tdTag.className = "todo-col-tag";
          if (Array.isArray(item.tags) && item.tags.length) {
            const tagWrap = document.createElement("div");
            tagWrap.className = "todo-tags";
            item.tags.forEach((tag) => {
              const tg = document.createElement("span");
              tg.className = "todo-tag";
              tg.textContent = `#${tag}`;
              tagWrap.appendChild(tg);
            });
            tdTag.appendChild(tagWrap);
          }
          row.appendChild(tdTag);

          const tdDue = document.createElement("td");
          tdDue.className = "todo-col-due";
          if (item.due) {
            const due = document.createElement("span");
            due.className = "todo-due";
            due.textContent = item.due;
            tdDue.appendChild(due);
          }
          row.appendChild(tdDue);

          if (editable) {
            const tdAct = document.createElement("td");
            tdAct.className = "todo-col-action";
            const del = document.createElement("button");
            del.type = "button";
            del.className = "todo-delete";
            del.title = "Delete task";
            del.textContent = "✕";
            del.addEventListener("click", () => {
              sendSourceAction(panel.source, "delete", {
                id: item.id,
                line_no: item.line_no,
              });
            });
            tdAct.appendChild(del);
            row.appendChild(tdAct);
          }

          tbody.appendChild(row);
        });
      });

      table.appendChild(tbody);
      listHost.appendChild(table);
    }

    drawChecklist();
  }

  /** Render Markdown documents with YAML frontmatter pills and collapsible ## sections. */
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

  /** Render raw HTML content or a sandboxed iframe panel. */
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

  /** Convert a single streamed AI agent event into a DOM node for the transcript log. */
  function buildAgentEventEl(ev) {
    const item = document.createElement("div");
    item.className = `agent-ev agent-ev-${ev.kind || "assistant"}`;

    if (ev.kind === "tool_call") {
      const details = document.createElement("details");
      details.className = "agent-tool";
      const summary = document.createElement("summary");
      summary.textContent = `Tool: ${ev.name || "tool"}`;
      const pre = document.createElement("pre");
      pre.textContent =
        typeof ev.args === "string" ? ev.args : JSON.stringify(ev.args ?? {}, null, 2);
      details.append(summary, pre);
      item.appendChild(details);
      return item;
    }

    if (ev.kind === "tool_result") {
      const details = document.createElement("details");
      details.className = "agent-tool agent-tool-result";
      const summary = document.createElement("summary");
      summary.textContent = `Result: ${ev.name || "tool"}`;
      const pre = document.createElement("pre");
      pre.textContent = ev.text || "";
      details.append(summary, pre);
      item.appendChild(details);
      return item;
    }

    if (ev.kind === "thought") {
      const details = document.createElement("details");
      details.className = "agent-thought";
      const summary = document.createElement("summary");
      summary.textContent = "Reasoning";
      const pre = document.createElement("pre");
      pre.textContent = ev.text || "";
      details.append(summary, pre);
      item.appendChild(details);
      return item;
    }

    const labelMap = {
      user: "You",
      assistant: "Agent",
      result: "Result",
      attention: "Attention Needed",
      error: "Error",
      system: "System",
    };
    const head = document.createElement("div");
    head.className = "agent-ev-head";
    head.textContent = labelMap[ev.kind] || ev.kind || "Agent";

    const content = document.createElement("div");
    content.className = "agent-ev-text";
    content.textContent = ev.text || "";
    item.append(head, content);
    return item;
  }

  /** Format a live streamed agent event into a single-line progress summary. */
  function summarizeAgentEvent(ev) {
    if (!ev) return "";
    if (ev.kind === "tool_call") return `Running tool: ${ev.name || "tool"}`;
    if (ev.kind === "tool_result") {
      const firstLine = String(ev.text || "").trim().split("\n")[0] || "";
      return firstLine ? `Tool ${ev.name || "tool"}: ${firstLine}` : `Finished tool: ${ev.name || "tool"}`;
    }
    return String(ev.text || "").trim().replace(/\s+/g, " ");
  }

  /** Locate the tab index hosting the full interactive AI Agent panel (for quick navigation). */
  function findInteractiveAgentTabIndex(preferredName) {
    const tabs = state.snapshot?.tabs || [];
    if (preferredName) {
      const byName = tabs.findIndex((t) => t.name.toLowerCase() === preferredName.toLowerCase());
      if (byName >= 0) return byName;
    }
    return tabs.findIndex((t) =>
      (t.panels || []).some((p) => p.visual_type === "agent" && !p.data?.read_only)
    );
  }

  /** Render a compact, read-only AI Agent progress monitor suited for 1x1 Overview frames. */
  function renderAgentMonitor(panel, body) {
    const cfg = panel.data || {};
    const mState = {
      statusData: null,
      liveSnippets: {}, // sessionId -> latest streamed event preview
    };

    const root = document.createElement("div");
    root.className = "agent-monitor";

    const bar = document.createElement("div");
    bar.className = "agent-monitor-bar";

    const statsWrap = document.createElement("div");
    statsWrap.className = "agent-monitor-stats";
    const statusPill = document.createElement("span");
    statusPill.className = "badge";
    const countText = document.createElement("span");
    countText.className = "agent-monitor-stat";
    statsWrap.append(statusPill, countText);

    const actions = document.createElement("div");
    actions.className = "agent-toolbar-actions";

    const targetTabIdx = findInteractiveAgentTabIndex(cfg.agent_tab);
    if (targetTabIdx >= 0 && targetTabIdx !== state.activeTab) {
      const openTabBtn = document.createElement("button");
      openTabBtn.className = "agent-btn agent-btn-primary";
      openTabBtn.textContent = "Open AI Tab →";
      openTabBtn.title = "Switch to the full interactive AI Agent tab";
      openTabBtn.addEventListener("click", () => {
        state.activeTab = targetTabIdx;
        render();
      });
      actions.appendChild(openTabBtn);
    }

    const syncBtn = document.createElement("button");
    syncBtn.className = "agent-btn";
    syncBtn.title = "Refresh agent status";
    syncBtn.textContent = "↻";
    syncBtn.addEventListener("click", () => fetchStatus());
    actions.appendChild(syncBtn);

    bar.append(statsWrap, actions);

    const listEl = document.createElement("div");
    listEl.className = "agent-monitor-list";

    root.append(bar, listEl);
    body.appendChild(root);

    /** Merge managed and external sessions into a prioritized, capped monitor list. */
    function draw() {
      const providers = mState.statusData?.providers || cfg.providers || {};
      const ready = Object.entries(providers)
        .filter(([, info]) => info.available)
        .map(([key]) => key);

      const managed = mState.statusData?.managed_sessions || [];
      const external =
        cfg.show_external_sessions === false ? [] : mState.statusData?.external_sessions || [];

      const runningCount =
        managed.filter((s) => s.status === "running").length +
        external.filter((s) => s.status === "running").length;
      const attentionCount = mState.statusData?.attention_count || 0;

      if (attentionCount > 0) {
        statusPill.className = "badge badge-warn";
        statusPill.textContent = `${attentionCount} Needs Input`;
      } else if (runningCount > 0) {
        statusPill.className = "badge badge-ok";
        statusPill.textContent = `${runningCount} Running`;
      } else if (ready.length > 0) {
        statusPill.className = "badge badge-ok";
        statusPill.textContent = `${ready.join(" · ")} Ready`;
      } else {
        statusPill.className = "badge badge-stale";
        statusPill.textContent = "Read-Only · No CLI";
      }

      const combined = [
        ...managed.map((s) => ({
          id: s.id,
          provider: s.provider || "agy",
          title: s.title,
          status: s.status || "idle",
          needs_attention: Boolean(s.needs_attention),
          snippet: mState.liveSnippets[s.id] || s.last_event_text || s.cwd || "",
          updated_at: s.updated_at,
          origin: "Managed",
        })),
        ...external.map((e) => ({
          id: e.id,
          provider: e.provider || "agy",
          title: e.title,
          status: e.status || "idle",
          needs_attention: Boolean(e.needs_attention),
          snippet: e.preview || e.cwd || "",
          updated_at: e.updated_at,
          origin: "Terminal",
        })),
      ];

      // Surface active and attention-needed sessions at the top of the compact frame.
      const priority = (item) =>
        item.status === "running" ? 0 : item.needs_attention || item.status === "waiting_input" ? 1 : 2;
      combined.sort((a, b) => priority(a) - priority(b));

      const maxSessions = Number(cfg.max_sessions || 8);
      const shown = combined.slice(0, maxSessions);
      countText.textContent =
        combined.length === 0
          ? "No active sessions"
          : `${combined.length} session${combined.length === 1 ? "" : "s"}`;

      listEl.innerHTML = "";
      if (!shown.length) {
        const empty = document.createElement("div");
        empty.className = "empty-state";
        empty.textContent =
          ready.length > 0
            ? "No AI agent sessions running or detected yet. Launch one from the AI Agent tab or your terminal."
            : "No local agent CLI or session transcripts detected on this machine.";
        listEl.appendChild(empty);
        return;
      }

      shown.forEach((item) => {
        const card = document.createElement("div");
        const isRunning = item.status === "running";
        const isAttention = item.needs_attention || item.status === "waiting_input";
        card.className = `agent-monitor-card${isRunning ? " is-running" : ""}${
          isAttention ? " is-attention" : ""
        }`;

        const dotCls = isRunning
          ? "running"
          : isAttention
          ? "attention"
          : item.status === "error"
          ? "error"
          : "idle";
        const statusLabel = isAttention ? "waiting for input" : item.status;

        card.innerHTML = `
          <span class="agent-dot ${dotCls}"></span>
          <div class="agent-monitor-card-body">
            <div class="agent-monitor-card-top">
              <span class="agent-monitor-title" title="${escapeHtml(item.title)}">${escapeHtml(
                item.title
              )}</span>
              <span class="agent-monitor-badges">
                <span class="agent-provider-tag agent-provider-${escapeHtml(
                  item.provider
                )}">${escapeHtml(item.provider)}</span>
                <span class="agent-monitor-status">${escapeHtml(statusLabel)}</span>
              </span>
            </div>
            ${
              item.snippet
                ? `<div class="agent-monitor-snippet" title="${escapeHtml(item.snippet)}">${escapeHtml(
                    item.snippet
                  )}</div>`
                : ""
            }
            <div class="agent-monitor-foot">
              <span>${escapeHtml(item.origin)}</span>
              ${
                item.updated_at
                  ? `<span class="timestamp" data-iso="${escapeHtml(
                      item.updated_at
                    )}">${escapeHtml(formatRelativeTime(item.updated_at))}</span>`
                  : ""
              }
            </div>
          </div>
        `;
        listEl.appendChild(card);
      });
    }

    /** Fetch the latest managed + local terminal session status from the server. */
    async function fetchStatus() {
      const includeExt = cfg.show_external_sessions !== false;
      const resp = await fetch(`/api/agent/status?include_external=${includeExt}`);
      if (!resp.ok) return;
      mState.statusData = await resp.json();
      draw();
    }

    state.agentHooks[panel.id] = {
      onEvent(sessionId, ev) {
        const summary = summarizeAgentEvent(ev);
        if (summary) {
          mState.liveSnippets[sessionId] = summary;
          draw();
        }
      },
      async onSessionsUpdated() {
        await fetchStatus();
      },
    };

    // Periodically refresh external terminal sessions while this monitor panel is visible.
    const pollId = setInterval(() => {
      fetchStatus();
    }, 15000);
    state.panelTimers.push(pollId);

    draw();
    fetchStatus();
  }

  /** Render the full interactive AI Agent workspace panel (launch, stream, steer, stop). */
  function renderAgentPanel(panel, body) {
    const cfg = panel.data || {};
    const aState = (state.agentState[panel.id] ||= {
      view: "new", // "new" | "session" | "external"
      selectedId: null,
      statusData: null,
      sessionDetail: null,
      externalItem: null,
      provider: cfg.default_provider || "auto",
      cwd: cfg.default_cwd || "",
      mode: cfg.default_mode || "accept-edits",
      model: cfg.default_model || "",
    });

    const root = document.createElement("div");
    root.className = "agent-workspace";

    const toolbar = document.createElement("div");
    toolbar.className = "agent-toolbar";
    const statusPill = document.createElement("span");
    statusPill.className = "badge";
    const toolbarActions = document.createElement("div");
    toolbarActions.className = "agent-toolbar-actions";

    const newBtn = document.createElement("button");
    newBtn.className = "agent-btn agent-btn-primary";
    newBtn.textContent = "+ New Session";
    newBtn.addEventListener("click", () => {
      aState.view = "new";
      aState.selectedId = null;
      aState.externalItem = null;
      drawMain();
      drawSidebar();
    });

    const syncBtn = document.createElement("button");
    syncBtn.className = "agent-btn";
    syncBtn.title = "Refresh agent sessions";
    syncBtn.textContent = "↻";
    syncBtn.addEventListener("click", () => fetchStatus());

    toolbarActions.append(newBtn, syncBtn);
    toolbar.append(statusPill, toolbarActions);

    const split = document.createElement("div");
    split.className = "agent-split";

    const sidebar = document.createElement("aside");
    sidebar.className = "agent-sidebar";

    const main = document.createElement("div");
    main.className = "agent-main";

    split.append(sidebar, main);
    root.append(toolbar, split);
    body.appendChild(root);

    let streamContainer = null;

    function getProviders() {
      return aState.statusData?.providers || cfg.providers || {
        agy: { label: "Antigravity (agy)", available: Boolean(cfg.available) },
        codex: { label: "OpenAI Codex (codex)", available: false },
      };
    }

    function getEffectiveProvider() {
      const providers = getProviders();
      if (aState.provider && aState.provider !== "auto" && providers[aState.provider]?.available) {
        return aState.provider;
      }
      if (providers.agy?.available) return "agy";
      if (providers.codex?.available) return "codex";
      return aState.provider && aState.provider !== "auto" ? aState.provider : "agy";
    }

    function updateStatusPill() {
      const providers = getProviders();
      const ready = Object.entries(providers)
        .filter(([, info]) => info.available)
        .map(([key]) => key);
      const attn = aState.statusData?.attention_count || 0;
      if (ready.length > 0) {
        statusPill.className = `badge ${attn > 0 ? "badge-warn" : "badge-ok"}`;
        statusPill.textContent =
          attn > 0 ? `${ready.join(" · ")} Ready · ${attn} Needs Input` : `${ready.join(" · ")} Ready`;
      } else {
        statusPill.className = "badge badge-stale";
        statusPill.textContent = "No Agent CLI Installed";
      }
    }

    function drawSidebar() {
      sidebar.innerHTML = "";
      const managed = aState.statusData?.managed_sessions || [];
      const external = cfg.show_external_sessions === false ? [] : aState.statusData?.external_sessions || [];

      const mHead = document.createElement("div");
      mHead.className = "agent-sec-title";
      mHead.textContent = `Active Sessions (${managed.length})`;
      sidebar.appendChild(mHead);

      if (!managed.length) {
        const empty = document.createElement("div");
        empty.className = "agent-empty-mini";
        empty.textContent = "No sessions launched yet.";
        sidebar.appendChild(empty);
      } else {
        managed.forEach((sess) => {
          const btn = document.createElement("button");
          btn.className = `agent-session-item${
            aState.view === "session" && aState.selectedId === sess.id ? " active" : ""
          }`;
          const dotCls =
            sess.status === "running"
              ? "running"
              : sess.needs_attention || sess.status === "waiting_input"
              ? "attention"
              : sess.status === "error"
              ? "error"
              : "idle";
          btn.innerHTML = `
            <span class="agent-dot ${dotCls}"></span>
            <span class="agent-session-meta">
              <span class="agent-session-title">${escapeHtml(sess.title)}</span>
              <span class="agent-session-sub"><span class="agent-provider-tag agent-provider-${escapeHtml(
                sess.provider || "agy"
              )}">${escapeHtml(sess.provider || "agy")}</span> ${escapeHtml(sess.status)}${
            sess.needs_attention ? " · input" : ""
          }</span>
            </span>
          `;
          btn.addEventListener("click", () => openManagedSession(sess.id));
          sidebar.appendChild(btn);
        });
      }

      if (cfg.show_external_sessions !== false) {
        const eHead = document.createElement("div");
        eHead.className = "agent-sec-title";
        eHead.textContent = `Local Terminal Sessions (${external.length})`;
        sidebar.appendChild(eHead);

        if (!external.length) {
          const empty = document.createElement("div");
          empty.className = "agent-empty-mini";
          empty.textContent = "None detected.";
          sidebar.appendChild(empty);
        } else {
          external.forEach((ext) => {
            const btn = document.createElement("button");
            btn.className = `agent-session-item${
              aState.view === "external" && aState.selectedId === ext.id ? " active" : ""
            }`;
            const dotCls =
              ext.status === "running"
                ? "running"
                : ext.needs_attention || ext.status === "waiting_input"
                ? "attention"
                : "idle";
            btn.innerHTML = `
              <span class="agent-dot ${dotCls}"></span>
              <span class="agent-session-meta">
                <span class="agent-session-title">${escapeHtml(ext.title)}</span>
                <span class="agent-session-sub"><span class="agent-provider-tag agent-provider-${escapeHtml(
                  ext.provider || "agy"
                )}">${escapeHtml(ext.provider || "agy")}</span> ${escapeHtml(
                  ext.needs_attention ? "waiting for input" : ext.status
                )}</span>
              </span>
            `;
            btn.addEventListener("click", () => {
              aState.view = "external";
              aState.selectedId = ext.id;
              aState.externalItem = ext;
              drawSidebar();
              drawMain();
            });
            sidebar.appendChild(btn);
          });
        }
      }
    }

    function drawMain() {
      main.innerHTML = "";
      streamContainer = null;
      const providers = getProviders();
      const anyAvailable = Object.values(providers).some((p) => p.available);

      if (aState.view === "session" && aState.sessionDetail) {
        const sess = aState.sessionDetail;
        const sessProvider = sess.provider || "agy";
        const providerAvailable = Boolean(providers[sessProvider]?.available);

        const head = document.createElement("div");
        head.className = "agent-detail-head";
        head.innerHTML = `
          <div>
            <div class="agent-detail-title"><span class="agent-provider-tag agent-provider-${escapeHtml(
              sessProvider
            )}">${escapeHtml(sessProvider)}</span> ${escapeHtml(sess.title)}</div>
            <div class="agent-detail-sub">${escapeHtml(sess.cwd)} · mode: ${escapeHtml(sess.mode)}</div>
          </div>
        `;
        const headBtns = document.createElement("div");
        headBtns.className = "agent-toolbar-actions";

        if (sess.status === "running") {
          const stopBtn = document.createElement("button");
          stopBtn.className = "agent-btn agent-btn-danger";
          stopBtn.textContent = "Stop";
          stopBtn.addEventListener("click", async () => {
            await fetch(`/api/agent/sessions/${encodeURIComponent(sess.id)}/stop`, { method: "POST" });
            await openManagedSession(sess.id);
          });
          headBtns.appendChild(stopBtn);
        } else {
          const delBtn = document.createElement("button");
          delBtn.className = "agent-btn";
          delBtn.textContent = "Close";
          delBtn.addEventListener("click", async () => {
            await fetch(`/api/agent/sessions/${encodeURIComponent(sess.id)}`, { method: "DELETE" });
            aState.view = "new";
            aState.selectedId = null;
            aState.sessionDetail = null;
            await fetchStatus();
            drawMain();
          });
          headBtns.appendChild(delBtn);
        }
        head.appendChild(headBtns);
        main.appendChild(head);

        streamContainer = document.createElement("div");
        streamContainer.className = "agent-stream";
        (sess.events || []).forEach((ev) => streamContainer.appendChild(buildAgentEventEl(ev)));
        main.appendChild(streamContainer);
        streamContainer.scrollTop = streamContainer.scrollHeight;

        const replyForm = document.createElement("form");
        replyForm.className = "agent-reply-form";
        const replyInput = document.createElement("input");
        replyInput.className = "todo-input";
        replyInput.placeholder =
          sess.status === "running"
            ? "Agent is running…"
            : "Send follow-up instruction or approval…";
        replyInput.disabled = !providerAvailable || sess.status === "running";
        const sendBtn = document.createElement("button");
        sendBtn.className = "agent-btn agent-btn-primary";
        sendBtn.type = "submit";
        sendBtn.textContent = "Send";
        sendBtn.disabled = !providerAvailable || sess.status === "running";
        replyForm.append(replyInput, sendBtn);

        replyForm.addEventListener("submit", async (e) => {
          e.preventDefault();
          const prompt = replyInput.value.trim();
          if (!prompt) return;
          replyInput.value = "";
          const resp = await fetch(`/api/agent/sessions/${encodeURIComponent(sess.id)}/message`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ prompt }),
          });
          if (resp.ok) {
            aState.sessionDetail = await resp.json();
            drawMain();
          }
        });
        main.appendChild(replyForm);
        return;
      }

      if (aState.view === "external" && aState.externalItem) {
        const ext = aState.externalItem;
        const extProvider = ext.provider || "agy";
        const canResume = Boolean(providers[extProvider]?.available);
        const box = document.createElement("div");
        box.className = "agent-ext-detail";
        box.innerHTML = `
          <div class="agent-detail-title"><span class="agent-provider-tag agent-provider-${escapeHtml(
            extProvider
          )}">${escapeHtml(extProvider)}</span> ${escapeHtml(ext.title)}</div>
          <div class="agent-detail-sub">Thread / Conversation ID: <code>${escapeHtml(
            ext.conversation_id || ext.id
          )}</code> · Status: <strong>${escapeHtml(ext.status)}</strong></div>
          ${ext.preview ? `<div class="agent-ext-preview">${escapeHtml(ext.preview)}</div>` : ""}
        `;

        if (canResume) {
          const form = document.createElement("form");
          form.className = "agent-reply-form";
          const input = document.createElement("input");
          input.className = "todo-input";
          input.placeholder = `Resume this ${extProvider} session with a follow-up prompt…`;
          const btn = document.createElement("button");
          btn.className = "agent-btn agent-btn-primary";
          btn.type = "submit";
          btn.textContent = "Resume & Steer";
          form.append(input, btn);
          form.addEventListener("submit", async (e) => {
            e.preventDefault();
            const prompt = input.value.trim();
            if (!prompt) return;
            const resp = await fetch("/api/agent/sessions", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                prompt,
                provider: extProvider,
                cwd: ext.cwd || aState.cwd || cfg.default_cwd,
                mode: aState.mode,
                title: ext.title,
                conversation_id: ext.conversation_id || ext.id,
              }),
            });
            if (resp.ok) {
              const detail = await resp.json();
              aState.view = "session";
              aState.selectedId = detail.id;
              aState.sessionDetail = detail;
              await fetchStatus();
              drawMain();
            }
          });
          box.appendChild(form);
        }
        main.appendChild(box);
        return;
      }

      // Launcher form ("new")
      const form = document.createElement("form");
      form.className = "agent-launcher";

      if (!anyAvailable) {
        const note = document.createElement("div");
        note.className = "agent-notice";
        note.innerHTML = `
          <strong>Neither <code>agy</code> nor <code>codex</code> CLI is installed on this machine.</strong><br />
          This panel degrades gracefully when no agent CLI is installed. Local session transcripts (if any) still appear on the left.
        `;
        form.appendChild(note);
      }

      const row = document.createElement("div");
      row.className = "agent-form-row";

      const providerSelect = document.createElement("select");
      providerSelect.className = "agent-select";
      const activeProvider = getEffectiveProvider();
      Object.entries(providers).forEach(([key, info]) => {
        const opt = document.createElement("option");
        opt.value = key;
        opt.textContent = info.available ? info.label : `${info.label} (not installed)`;
        opt.disabled = !info.available;
        if (activeProvider === key) opt.selected = true;
        providerSelect.appendChild(opt);
      });
      providerSelect.disabled = !anyAvailable;
      providerSelect.addEventListener("change", () => {
        aState.provider = providerSelect.value;
      });

      const cwdInput = document.createElement("input");
      cwdInput.className = "todo-input";
      cwdInput.placeholder = "Project directory (e.g., ~/Projects/my-app)";
      cwdInput.value = aState.cwd;
      cwdInput.disabled = !anyAvailable;
      cwdInput.addEventListener("input", () => {
        aState.cwd = cwdInput.value;
      });

      const modeSelect = document.createElement("select");
      modeSelect.className = "agent-select";
      modeSelect.disabled = !anyAvailable;
      [
        ["accept-edits", "Workspace Write"],
        ["plan", "Plan / Read-Only"],
        ["auto", "Auto"],
      ].forEach(([val, lbl]) => {
        const opt = document.createElement("option");
        opt.value = val;
        opt.textContent = lbl;
        if (aState.mode === val) opt.selected = true;
        modeSelect.appendChild(opt);
      });
      modeSelect.addEventListener("change", () => {
        aState.mode = modeSelect.value;
      });

      row.append(providerSelect, cwdInput, modeSelect);

      const promptArea = document.createElement("textarea");
      promptArea.className = "agent-textarea";
      promptArea.placeholder = anyAvailable
        ? "Describe a coding task for agy or Codex (e.g., 'Run pytest and summarize any failures')…"
        : "Install agy or OpenAI codex CLI to launch sessions from Dazzle.";
      promptArea.disabled = !anyAvailable;

      const footer = document.createElement("div");
      footer.className = "agent-launcher-footer";
      const errEl = document.createElement("span");
      errEl.className = "agent-form-err";
      const launchBtn = document.createElement("button");
      launchBtn.className = "agent-btn agent-btn-primary";
      launchBtn.type = "submit";
      launchBtn.textContent = "▶ Launch Session";
      launchBtn.disabled = !anyAvailable;
      footer.append(errEl, launchBtn);

      form.append(row, promptArea, footer);
      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        const prompt = promptArea.value.trim();
        if (!prompt) return;
        errEl.textContent = "";
        launchBtn.disabled = true;
        try {
          const resp = await fetch("/api/agent/sessions", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              prompt,
              provider: providerSelect.value,
              cwd: cwdInput.value.trim() || cfg.default_cwd || null,
              mode: modeSelect.value,
              model: aState.model || null,
            }),
          });
          if (!resp.ok) {
            const payload = await resp.json().catch(() => ({ detail: resp.statusText }));
            errEl.textContent = payload.detail || "Failed to launch session";
            launchBtn.disabled = false;
            return;
          }
          const detail = await resp.json();
          aState.view = "session";
          aState.selectedId = detail.id;
          aState.sessionDetail = detail;
          await fetchStatus();
          drawMain();
        } catch (err) {
          errEl.textContent = String(err);
          launchBtn.disabled = false;
        }
      });

      main.appendChild(form);
    }

    async function openManagedSession(sessionId) {
      const resp = await fetch(`/api/agent/sessions/${encodeURIComponent(sessionId)}`);
      if (!resp.ok) return;
      aState.view = "session";
      aState.selectedId = sessionId;
      aState.sessionDetail = await resp.json();
      drawSidebar();
      drawMain();
    }

    async function fetchStatus() {
      const includeExt = cfg.show_external_sessions !== false;
      const resp = await fetch(`/api/agent/status?include_external=${includeExt}`);
      if (!resp.ok) return;
      aState.statusData = await resp.json();
      if (!aState.cwd && aState.statusData.default_cwd) {
        aState.cwd = aState.statusData.default_cwd;
      }
      updateStatusPill();
      drawSidebar();
    }

    state.agentHooks[panel.id] = {
      onEvent(sessionId, ev) {
        if (aState.view === "session" && aState.selectedId === sessionId) {
          aState.sessionDetail?.events?.push(ev);
          if (streamContainer) {
            streamContainer.appendChild(buildAgentEventEl(ev));
            streamContainer.scrollTop = streamContainer.scrollHeight;
          }
        }
      },
      async onSessionsUpdated() {
        await fetchStatus();
        if (aState.view === "session" && aState.selectedId) {
          const resp = await fetch(`/api/agent/sessions/${encodeURIComponent(aState.selectedId)}`);
          if (resp.ok) {
            aState.sessionDetail = await resp.json();
            drawMain();
          }
        }
      },
    };

    updateStatusPill();
    drawSidebar();
    drawMain();
    fetchStatus();
  }

  window.DazzleEditor?.init?.({
    editButton: els.editBtn,
    getActiveTab: () => state.activeTab,
    setActiveTab: (idx) => {
      state.activeTab = idx;
    },
    getSnapshot: () => state.snapshot,
    setSnapshot: (snap) => {
      state.snapshot = snap;
    },
    requestRender: () => render(),
  });

  if (els.editBtn) {
    els.editBtn.addEventListener("click", () => {
      window.DazzleEditor?.toggleEditMode?.();
    });
  }

  els.refreshAll.addEventListener("click", async () => {
    els.refreshAll.disabled = true;
    await fetch("/api/refresh", { method: "POST" });
    els.refreshAll.disabled = false;
  });

  if (els.logoutBtn) {
    els.logoutBtn.addEventListener("click", async () => {
      await fetch("/api/auth/logout", { method: "POST" });
      location.href = "/login";
    });
  }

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
