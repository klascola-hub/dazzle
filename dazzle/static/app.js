(() => {
  const state = {
    snapshot: null,
    activeTab: 0,
    tableState: {}, // panelId -> { query, sortCol, sortDir }
    todoFilter: {}, // panelId -> 'all' | 'open' | 'done'
    todoSort: {}, // panelId -> { col: null | 'tag' | 'due', dir: 1 | -1 }
    editingTodo: false, // True while an inline checklist text/tag/due editor is open
    pendingRenderAfterTodoEdit: false,
    agentState: {}, // panelId -> { selectedId, view, statusData, sessionDetail, externalItem, externalDetail }
    agentHooks: {}, // panelId -> { onEvent, onSessionsUpdated }
    pendingAgentSelection: null, // { origin: 'Managed'|'Terminal', id, item } from monitor card click
    panelTimers: [], // Interval IDs cleared whenever the active tab re-renders
    resizeObservers: [],
    ws: null,
    fetchTimer: null,
  };

  const els = {
    title: document.getElementById("app-title"),
    version: document.getElementById("app-version"),
    tabBar: document.getElementById("tab-bar"),
    grid: document.getElementById("grid-container"),
    banner: document.getElementById("config-banner"),
    conn: document.getElementById("conn-indicator"),
    editBtn: document.getElementById("edit-mode-btn"),
    editBar: document.getElementById("edit-bar"),
    refreshAll: document.getElementById("refresh-all-btn"),
    logoutBtn: document.getElementById("logout-btn"),
  };

  /** Perform a same-origin API fetch with the required X-Dazzle CSRF guard header. */
  function apiFetch(url, options = {}) {
    const headers = { "X-Dazzle": "1", ...(options.headers || {}) };
    return fetch(url, { ...options, headers });
  }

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

  /**
   * Render the top-left dashboard title with each visible character cycling
   * through the six bright rainbow letter classes (brand-c0 .. brand-c5).
   *
   * @param {HTMLElement} targetEl - Brand element to populate.
   * @param {string} titleText - Dashboard title text (e.g. "Dazzle").
   */
  function renderRainbowBrand(targetEl, titleText) {
    const text = String(titleText || "Dazzle");
    targetEl.textContent = "";
    targetEl.setAttribute("aria-label", text);
    let colorIdx = 0;
    for (const ch of text) {
      if (/\s/.test(ch)) {
        targetEl.appendChild(document.createTextNode(ch));
      } else {
        const span = document.createElement("span");
        span.className = `brand-c${colorIdx % 6}`;
        span.setAttribute("aria-hidden", "true");
        span.textContent = ch;
        targetEl.appendChild(span);
        colorIdx += 1;
      }
    }
  }

  /** Render topbar metadata, tabs, edit toolbar, and the currently selected grid tab. */
  function render() {
    if (window.DazzleEditor?.isDragging?.()) {
      window.DazzleEditor.markPendingRender();
      return;
    }
    // Defer full tab re-renders while an inline checklist editor is open.
    if (state.editingTodo) {
      state.pendingRenderAfterTodoEdit = true;
      return;
    }
    const snap = state.snapshot;
    if (!snap) return;

    document.documentElement.dataset.theme = snap.theme || "midnight";
    const appTitle = snap.title || "Dazzle";
    document.title = appTitle;
    renderRainbowBrand(els.title, appTitle);
    els.title.title = snap.version ? `${appTitle} v${snap.version}` : appTitle;
    if (els.version) {
      els.version.textContent = snap.version ? `v${snap.version}` : "";
    }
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
        await apiFetch(`/api/sources/${encodeURIComponent(panel.source)}/refresh`, { method: "POST" });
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
          <polyline fill="none" stroke="var(--accent)" stroke-width="2" points="${coords}" />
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

  /** Send a bidirectional mutation (add/toggle/edit/set_due/set_tags/delete) to a writable source. */
  async function sendSourceAction(sourceId, action, payload) {
    const resp = await apiFetch(`/api/sources/${encodeURIComponent(sourceId)}/actions`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action, payload }),
    });
    if (!resp.ok) {
      const err = await resp.text();
      console.error("Action failed:", err);
      return false;
    }
    return true;
  }

  /**
   * Remove inline due-date tokens (due:YYYY-MM-DD, due: YYYY-MM-DD, or @YYYY-MM-DD)
   * from task text so due dates only render once via the styled badge.
   *
   * @param {string} text - Raw or cached task text.
   * @returns {string} Cleaned task text without redundant inline due tokens.
   */
  function stripDueToken(text) {
    return String(text || "")
      .replace(/(?:^|\s)(?:due:[ \t]*|@)\d{4}-\d{2}-\d{2}\b/gi, "")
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

          /** Flush any WebSocket dashboard re-render deferred while an inline checklist editor was open. */
          const flushDeferredRender = () => {
            if (state.pendingRenderAfterTodoEdit) {
              state.pendingRenderAfterTodoEdit = false;
              render();
            }
          };

          // Strip inline due/tag tokens so they only display in their dedicated columns.
          let displayText = item.text || "";
          if (item.due) displayText = stripDueToken(displayText);
          if (Array.isArray(item.tags) && item.tags.length) {
            displayText = stripTagTokens(displayText);
          }

          const tdTask = document.createElement("td");
          tdTask.className = "todo-col-task";

          /** Render the task text span (clickable when editable) and optional completion badge. */
          const renderTaskDisplay = () => {
            tdTask.innerHTML = "";
            const textSpan = document.createElement("span");
            textSpan.className = `todo-text${editable ? " todo-text-editable" : ""}`;
            textSpan.textContent = displayText;
            if (editable) {
              textSpan.tabIndex = 0;
              textSpan.title = "Click to edit task";
              textSpan.addEventListener("click", () => openTaskEditor());
              textSpan.addEventListener("keydown", (e) => {
                if (e.key === "Enter" || e.key === " ") {
                  e.preventDefault();
                  openTaskEditor();
                }
              });
            }
            tdTask.appendChild(textSpan);
            if (item.done && item.completed_at) {
              const doneBadge = document.createElement("span");
              doneBadge.className = "todo-done-date";
              doneBadge.textContent = `done:${item.completed_at}`;
              tdTask.appendChild(doneBadge);
            }
          };

          /** Replace the Task cell with an inline text input preserving tags, due date, and done stamp. */
          const openTaskEditor = () => {
            state.editingTodo = true;
            tdTask.innerHTML = "";
            const textInput = document.createElement("input");
            textInput.type = "text";
            textInput.className = "todo-text-input";
            textInput.value = displayText;
            textInput.setAttribute("aria-label", "Edit task text");

            let finished = false;
            const closeWithoutSave = () => {
              if (finished) return;
              finished = true;
              state.editingTodo = false;
              renderTaskDisplay();
              flushDeferredRender();
            };

            const commitText = async () => {
              if (finished) return;
              finished = true;
              state.editingTodo = false;
              const nextVal = textInput.value.trim();
              if (!nextVal || nextVal === displayText) {
                renderTaskDisplay();
                flushDeferredRender();
                return;
              }
              const prevText = displayText;
              displayText = nextVal;
              item.text = nextVal;
              renderTaskDisplay();
              const ok = await sendSourceAction(panel.source, "edit", {
                id: item.id,
                line_no: item.line_no,
                text: nextVal,
              });
              if (!ok) {
                displayText = prevText;
                item.text = prevText;
                await loadDashboard();
                return;
              }
              flushDeferredRender();
            };

            textInput.addEventListener("keydown", (e) => {
              if (e.key === "Escape") {
                e.preventDefault();
                closeWithoutSave();
              } else if (e.key === "Enter") {
                e.preventDefault();
                commitText();
              }
            });
            textInput.addEventListener("blur", () => commitText());

            tdTask.appendChild(textInput);
            textInput.focus();
            textInput.setSelectionRange(textInput.value.length, textInput.value.length);
          };

          renderTaskDisplay();
          row.appendChild(tdTask);

          const tdTag = document.createElement("td");
          tdTag.className = "todo-col-tag";

          /** Parse user-entered tag text ("#home, urgent") into normalized display tag names. */
          const parseTagsDraft = (raw) => {
            const out = [];
            const seen = new Set();
            String(raw || "")
              .split(/[\s,]+/)
              .forEach((tok) => {
                const cleaned = tok.replace(/^#+/, "").trim();
                if (!cleaned) return;
                const low = cleaned.toLowerCase();
                if (!seen.has(low)) {
                  seen.add(low);
                  out.push(cleaned);
                }
              });
            return out;
          };

          /** Render tag pills (clickable when editable) or a hover "+ tag" button. */
          const renderTagDisplay = () => {
            tdTag.innerHTML = "";
            const tags = Array.isArray(item.tags) ? item.tags : [];
            if (!editable) {
              if (tags.length) {
                const tagWrap = document.createElement("div");
                tagWrap.className = "todo-tags";
                tags.forEach((tag) => {
                  const tg = document.createElement("span");
                  tg.className = "todo-tag";
                  tg.textContent = `#${tag}`;
                  tagWrap.appendChild(tg);
                });
                tdTag.appendChild(tagWrap);
              }
              return;
            }
            if (tags.length) {
              const btn = document.createElement("button");
              btn.type = "button";
              btn.className = "todo-tags-btn";
              btn.title = "Click to edit or clear tags";
              tags.forEach((tag) => {
                const tg = document.createElement("span");
                tg.className = "todo-tag";
                tg.textContent = `#${tag}`;
                btn.appendChild(tg);
              });
              btn.addEventListener("click", () => openTagEditor());
              tdTag.appendChild(btn);
            } else {
              const addBtn = document.createElement("button");
              addBtn.type = "button";
              addBtn.className = "todo-tag-add";
              addBtn.textContent = "+ tag";
              addBtn.title = "Add tags (space-separated, e.g. #home #urgent)";
              addBtn.addEventListener("click", () => openTagEditor());
              tdTag.appendChild(addBtn);
            }
          };

          /** Replace the Tag cell with an inline input and optional clear button. */
          const openTagEditor = () => {
            state.editingTodo = true;
            tdTag.innerHTML = "";
            const currentTags = Array.isArray(item.tags) ? item.tags : [];
            const initialStr = currentTags.map((t) => `#${t}`).join(" ");

            const wrap = document.createElement("div");
            wrap.className = "todo-tag-editor";

            const tagInput = document.createElement("input");
            tagInput.type = "text";
            tagInput.className = "todo-tag-input";
            tagInput.value = initialStr;
            tagInput.placeholder = "#tag1 #tag2";
            tagInput.setAttribute("aria-label", `Tags for ${displayText}`);
            wrap.appendChild(tagInput);

            let finished = false;
            const closeWithoutSave = () => {
              if (finished) return;
              finished = true;
              state.editingTodo = false;
              renderTagDisplay();
              flushDeferredRender();
            };

            const commitTags = async (rawValue) => {
              if (finished) return;
              finished = true;
              state.editingTodo = false;
              const nextTags = parseTagsDraft(rawValue);
              const unchanged =
                nextTags.length === currentTags.length &&
                nextTags.every((t, i) => t === currentTags[i]);
              if (unchanged) {
                renderTagDisplay();
                flushDeferredRender();
                return;
              }
              const prevTags = [...currentTags];
              item.tags = nextTags;
              renderTagDisplay();
              const ok = await sendSourceAction(panel.source, "set_tags", {
                id: item.id,
                line_no: item.line_no,
                tags: rawValue,
              });
              if (!ok) {
                item.tags = prevTags;
                await loadDashboard();
                return;
              }
              flushDeferredRender();
            };

            if (currentTags.length) {
              const clearBtn = document.createElement("button");
              clearBtn.type = "button";
              clearBtn.className = "todo-due-clear";
              clearBtn.title = "Clear all tags";
              clearBtn.textContent = "✕";
              clearBtn.addEventListener("mousedown", (e) => e.preventDefault());
              clearBtn.addEventListener("click", () => commitTags(""));
              wrap.appendChild(clearBtn);
            }

            tagInput.addEventListener("keydown", (e) => {
              if (e.key === "Escape") {
                e.preventDefault();
                closeWithoutSave();
              } else if (e.key === "Enter") {
                e.preventDefault();
                commitTags(tagInput.value);
              }
            });
            tagInput.addEventListener("blur", () => {
              setTimeout(() => {
                if (!finished && document.activeElement !== tagInput) {
                  commitTags(tagInput.value);
                }
              }, 100);
            });

            tdTag.appendChild(wrap);
            tagInput.focus();
            tagInput.setSelectionRange(tagInput.value.length, tagInput.value.length);
          };

          renderTagDisplay();
          row.appendChild(tdTag);

          const tdDue = document.createElement("td");
          tdDue.className = "todo-col-due";

          /** Render the clickable due-date badge (or "+ due" trigger) inside a task's Due cell. */
          const renderDueDisplay = () => {
            tdDue.innerHTML = "";
            if (!editable) {
              if (item.due) {
                const due = document.createElement("span");
                due.className = "todo-due";
                due.textContent = item.due;
                tdDue.appendChild(due);
              }
              return;
            }
            const btn = document.createElement("button");
            btn.type = "button";
            if (item.due) {
              btn.className = "todo-due todo-due-btn";
              btn.textContent = item.due;
              btn.title = "Click to edit or clear due date";
            } else {
              btn.className = "todo-due-add";
              btn.textContent = "+ due";
              btn.title = "Set a due date";
            }
            btn.addEventListener("click", () => openDueEditor());
            tdDue.appendChild(btn);
          };

          /** Replace the Due cell with an inline native date input and optional clear button. */
          const openDueEditor = () => {
            state.editingTodo = true;
            tdDue.innerHTML = "";
            const wrap = document.createElement("div");
            wrap.className = "todo-due-editor";

            const dateInput = document.createElement("input");
            dateInput.type = "date";
            dateInput.className = "todo-due-input";
            dateInput.value = item.due || "";
            dateInput.setAttribute("aria-label", `Due date for ${displayText}`);
            wrap.appendChild(dateInput);

            let finished = false;
            const closeWithoutSave = () => {
              if (finished) return;
              finished = true;
              state.editingTodo = false;
              renderDueDisplay();
              flushDeferredRender();
            };

            const commitDue = async (nextVal) => {
              if (finished) return;
              finished = true;
              state.editingTodo = false;
              const normalized = nextVal && String(nextVal).trim() ? String(nextVal).trim() : null;
              if (normalized === (item.due || null)) {
                renderDueDisplay();
                flushDeferredRender();
                return;
              }
              const prevDue = item.due || null;
              item.due = normalized;
              renderDueDisplay();
              const ok = await sendSourceAction(panel.source, "set_due", {
                id: item.id,
                line_no: item.line_no,
                due: normalized,
              });
              if (!ok) {
                item.due = prevDue;
                await loadDashboard();
                return;
              }
              flushDeferredRender();
            };

            if (item.due) {
              const clearBtn = document.createElement("button");
              clearBtn.type = "button";
              clearBtn.className = "todo-due-clear";
              clearBtn.title = "Clear due date";
              clearBtn.textContent = "✕";
              // Prevent the date input from blurring before click fires.
              clearBtn.addEventListener("mousedown", (e) => e.preventDefault());
              clearBtn.addEventListener("click", () => commitDue(null));
              wrap.appendChild(clearBtn);
            }

            dateInput.addEventListener("change", () => {
              commitDue(dateInput.value || null);
            });
            dateInput.addEventListener("keydown", (e) => {
              if (e.key === "Escape") {
                e.preventDefault();
                closeWithoutSave();
              } else if (e.key === "Enter") {
                e.preventDefault();
                commitDue(dateInput.value || null);
              }
            });
            dateInput.addEventListener("blur", () => {
              // Defer slightly so native picker interaction or Clear click finishes cleanly.
              setTimeout(() => {
                if (!finished && document.activeElement !== dateInput) {
                  closeWithoutSave();
                }
              }, 120);
            });

            tdDue.appendChild(wrap);
            dateInput.focus();
            try {
              dateInput.showPicker?.();
            } catch (_err) {
              // Ignore browsers that block showPicker() or do not support it.
            }
          };

          renderDueDisplay();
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
  /** Convert inline Markdown tokens inside already-HTML-escaped text safely. */
  function formatInlineMarkdown(escapedLine) {
    // Protect inline `code` spans first so bold/italic/link regexes don't mangle code text.
    const codeTokens = [];
    let out = escapedLine.replace(/`([^`]+)`/g, (_m, code) => {
      const idx = codeTokens.length;
      codeTokens.push(`<code>${code}</code>`);
      return `\u0000CODE${idx}\u0000`;
    });

    // Convert Markdown links: clickable external links for http(s), clean code chip for file:// links.
    out = out.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (_m, label, href) => {
      if (/^https?:\/\//i.test(href)) {
        return `<a href="${href}" target="_blank" rel="noopener noreferrer">${label}</a>`;
      }
      if (/^file:\/\//i.test(href)) {
        return `<code class="agent-file-ref">${label}</code>`;
      }
      return label;
    });

    out = out.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    out = out.replace(/(^|[\s(])\*([^*\n]+)\*(?=[\s).,!?:;]|$)/g, "$1<em>$2</em>");

    return out.replace(/\u0000CODE(\d+)\u0000/g, (_m, idx) => codeTokens[Number(idx)] || "");
  }

  /** Render agent Markdown replies into XSS-safe HTML (headings, lists, code blocks, inline formatting). */
  function renderAgentMarkdown(rawText) {
    const src = String(rawText || "").replace(/\r\n?/g, "\n");
    const lines = src.split("\n");
    const html = [];
    let i = 0;

    while (i < lines.length) {
      const line = lines[i];

      // Fenced code block (```lang ... ```)
      const fenceMatch = line.match(/^```([^\s`]*)\s*$/);
      if (fenceMatch) {
        const codeLines = [];
        i += 1;
        while (i < lines.length && !/^```\s*$/.test(lines[i])) {
          codeLines.push(lines[i]);
          i += 1;
        }
        if (i < lines.length) i += 1; // skip closing fence
        html.push(`<pre class="agent-md-pre"><code>${escapeHtml(codeLines.join("\n"))}</code></pre>`);
        continue;
      }

      if (!line.trim()) {
        i += 1;
        continue;
      }

      // Horizontal rule
      if (/^(?:---|\*\*\*|___)\s*$/.test(line.trim())) {
        html.push("<hr />");
        i += 1;
        continue;
      }

      // Headings (# through ####)
      const headingMatch = line.match(/^(#{1,4})\s+(.+)$/);
      if (headingMatch) {
        const level = Math.min(4, headingMatch[1].length);
        html.push(`<h${level + 2}>${formatInlineMarkdown(escapeHtml(headingMatch[2].trim()))}</h${level + 2}>`);
        i += 1;
        continue;
      }

      // Blockquote (> ...)
      if (/^>\s?/.test(line)) {
        const quoteLines = [];
        while (i < lines.length && /^>\s?/.test(lines[i])) {
          quoteLines.push(formatInlineMarkdown(escapeHtml(lines[i].replace(/^>\s?/, ""))));
          i += 1;
        }
        html.push(`<blockquote>${quoteLines.join("<br />")}</blockquote>`);
        continue;
      }

      // Unordered list (- or *)
      if (/^\s*[-*]\s+/.test(line)) {
        const items = [];
        while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
          items.push(`<li>${formatInlineMarkdown(escapeHtml(lines[i].replace(/^\s*[-*]\s+/, "")))}</li>`);
          i += 1;
        }
        html.push(`<ul>${items.join("")}</ul>`);
        continue;
      }

      // Ordered list (1. ...)
      if (/^\s*\d+\.\s+/.test(line)) {
        const items = [];
        while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
          items.push(`<li>${formatInlineMarkdown(escapeHtml(lines[i].replace(/^\s*\d+\.\s+/, "")))}</li>`);
          i += 1;
        }
        html.push(`<ol>${items.join("")}</ol>`);
        continue;
      }

      // Normal paragraph (group consecutive plain lines until blank line or block boundary)
      const paraLines = [];
      while (
        i < lines.length &&
        lines[i].trim() &&
        !/^```/.test(lines[i]) &&
        !/^#{1,4}\s+/.test(lines[i]) &&
        !/^>\s?/.test(lines[i]) &&
        !/^\s*[-*]\s+/.test(lines[i]) &&
        !/^\s*\d+\.\s+/.test(lines[i]) &&
        !/^(?:---|\*\*\*|___)\s*$/.test(lines[i].trim())
      ) {
        paraLines.push(formatInlineMarkdown(escapeHtml(lines[i])));
        i += 1;
      }
      html.push(`<p>${paraLines.join("<br />")}</p>`);
    }

    return html.join("");
  }

  /** Build one DOM element for a normalized agent conversation event. */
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
      result: "Agent",
      attention: "Attention Needed",
      error: "Error",
      system: "System",
    };
    const head = document.createElement("div");
    head.className = "agent-ev-head";
    head.textContent = labelMap[ev.kind] || ev.kind || "Agent";

    const content = document.createElement("div");
    if (ev.kind === "assistant" || ev.kind === "result") {
      content.className = "agent-ev-md";
      content.innerHTML = renderAgentMarkdown(ev.text || "");
    } else {
      content.className = "agent-ev-text";
      content.textContent = ev.text || "";
    }
    item.append(head, content);

    if (ev.meta && typeof ev.meta === "object") {
      const metaBits = [];
      if (typeof ev.meta.num_turns === "number") {
        metaBits.push(`${ev.meta.num_turns} turn${ev.meta.num_turns === 1 ? "" : "s"}`);
      }
      if (typeof ev.meta.duration_seconds === "number" && ev.meta.duration_seconds > 0) {
        metaBits.push(`${ev.meta.duration_seconds.toFixed(1)}s`);
      }
      if (metaBits.length) {
        const foot = document.createElement("div");
        foot.className = "agent-ev-meta";
        foot.textContent = metaBits.join(" · ");
        item.appendChild(foot);
      }
    }
    return item;
  }

  /** Format a raw token count into a compact human-readable string (e.g. "733K", "8.3M"). */
  function formatTokenCount(n) {
    const num = Number(n);
    if (!Number.isFinite(num) || num <= 0) return "";
    if (num >= 1_000_000) return `${(num / 1_000_000).toFixed(1)}M`;
    if (num >= 10_000) return `${Math.round(num / 1000)}K`;
    if (num >= 1_000) return `${(num / 1000).toFixed(1)}K`;
    return String(Math.round(num));
  }

  /** Format a session `usage` object into a compact inline summary (e.g. "733K tok"). */
  function formatUsageInline(usage, { detailed = false } = {}) {
    if (!usage || typeof usage !== "object") return "";
    const input = Number(usage.input_tokens || 0);
    const output = Number(usage.output_tokens || 0);
    const cached = Number(usage.cache_read_tokens || 0);
    const total = Number(usage.total_tokens || input + output);
    if (total <= 0 && cached <= 0) return "";
    const mainLabel = `${formatTokenCount(total || cached)} tok`;
    if (!detailed) return mainLabel;
    const parts = [];
    if (input > 0) parts.push(`${formatTokenCount(input)} in`);
    if (output > 0) parts.push(`${formatTokenCount(output)} out`);
    if (cached > 0) parts.push(`${formatTokenCount(cached)} cached`);
    return parts.length ? `${mainLabel} (${parts.join(" · ")})` : mainLabel;
  }

  /** Build a full comma-formatted token breakdown string for hover tooltips. */
  function formatUsageTooltip(usage) {
    if (!usage || typeof usage !== "object") return "";
    const bits = [];
    if (usage.input_tokens) bits.push(`Input: ${Number(usage.input_tokens).toLocaleString()}`);
    if (usage.output_tokens) bits.push(`Output: ${Number(usage.output_tokens).toLocaleString()}`);
    if (usage.thinking_tokens) bits.push(`Thinking: ${Number(usage.thinking_tokens).toLocaleString()}`);
    if (usage.cache_read_tokens) bits.push(`Cache read: ${Number(usage.cache_read_tokens).toLocaleString()}`);
    return bits.join(" · ");
  }

  /** Format a future ISO-8601 reset timestamp into a concise countdown (e.g. "resets in 3h 24m"). */
  function formatResetCountdown(isoString) {
    if (!isoString) return "";
    const targetMs = Date.parse(isoString);
    if (!Number.isFinite(targetMs)) return "";
    const diffSec = Math.floor((targetMs - Date.now()) / 1000);
    if (diffSec <= 0) return "resets soon";
    const days = Math.floor(diffSec / 86400);
    const hours = Math.floor((diffSec % 86400) / 3600);
    const mins = Math.floor((diffSec % 3600) / 60);
    if (days > 0) return `resets in ${days}d ${hours}h`;
    if (hours > 0) return `resets in ${hours}h ${mins}m`;
    return `resets in ${Math.max(1, mins)}m`;
  }

  /** Format an elapsed duration in seconds (e.g. "14s", "1m 05s"). */
  function formatElapsedSeconds(totalSec) {
    const sec = Math.max(0, Math.floor(totalSec));
    if (sec < 60) return `${sec}s`;
    const mins = Math.floor(sec / 60);
    const rem = sec % 60;
    return `${mins}m ${String(rem).padStart(2, "0")}s`;
  }

  /** Build an animated "Working…" status banner with live elapsed timer for active agent turns. */
  function buildWorkingBanner(startedIso, activityText) {
    const wrap = document.createElement("div");
    wrap.className = "agent-working-banner";
    const startMs = startedIso ? Date.parse(startedIso) : Date.now();
    wrap.dataset.startMs = String(Number.isFinite(startMs) ? startMs : Date.now());
    wrap.dataset.lastActivityMs = String(Date.now());
    wrap.innerHTML = `
      <span class="agent-dot running"></span>
      <span class="agent-working-text">${escapeHtml(activityText || "Agent is working…")}</span>
      <span class="agent-working-elapsed">${escapeHtml(
        formatElapsedSeconds((Date.now() - Number(wrap.dataset.startMs)) / 1000)
      )}</span>
    `;
    return wrap;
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
          turn_count: null,
          usage: s.usage || null,
          origin: "Managed",
          raw: s,
        })),
        ...external.map((e) => ({
          id: e.id,
          provider: e.provider || "agy",
          title: e.title,
          status: e.status || "idle",
          needs_attention: Boolean(e.needs_attention),
          snippet: e.preview || e.cwd || "",
          updated_at: e.updated_at,
          turn_count: typeof e.turn_count === "number" ? e.turn_count : null,
          usage: e.usage || null,
          origin: "Terminal",
          raw: e,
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

      const canJumpToAgentTab = targetTabIdx >= 0 && targetTabIdx !== state.activeTab;

      shown.forEach((item) => {
        const card = document.createElement(canJumpToAgentTab ? "button" : "div");
        if (canJumpToAgentTab) {
          card.type = "button";
        }
        const isRunning = item.status === "running";
        const isAttention = item.needs_attention || item.status === "waiting_input";
        card.className = `agent-monitor-card${isRunning ? " is-running" : ""}${
          isAttention ? " is-attention" : ""
        }${canJumpToAgentTab ? " is-clickable" : ""}`;

        const dotCls = isRunning
          ? "running"
          : isAttention
          ? "attention"
          : item.status === "error"
          ? "error"
          : "idle";
        const statusLabel = isAttention ? "waiting for input" : item.status;
        const turnMeta =
          item.turn_count && item.turn_count > 0
            ? ` · ${item.turn_count} turn${item.turn_count === 1 ? "" : "s"}`
            : "";
        const tokLabel = formatUsageInline(item.usage);
        const tokMeta = tokLabel ? ` · ${tokLabel}` : "";
        const tokTip = formatUsageTooltip(item.usage);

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
              <span title="${escapeHtml(tokTip)}">${escapeHtml(item.origin + turnMeta + tokMeta)}</span>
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
        if (canJumpToAgentTab) {
          card.title = "Open full conversation in the AI Agent tab";
          card.addEventListener("click", () => {
            state.pendingAgentSelection = {
              origin: item.origin,
              id: item.id,
              item: item.raw,
            };
            state.activeTab = targetTabIdx;
            render();
          });
        }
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
      externalDetail: null,
      externalLoading: false,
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

    const quotaBtn = document.createElement("button");
    quotaBtn.className = "agent-btn";
    quotaBtn.title = "Fetch latest Antigravity account quota usage (`agy usage --json`)";
    quotaBtn.textContent = "↻ Refresh Quota";
    quotaBtn.addEventListener("click", async () => {
      aState.showQuota = true;
      await fetchQuota(true);
    });

    toolbarActions.append(quotaBtn, newBtn, syncBtn);
    toolbar.append(statusPill, toolbarActions);

    const quotaDrawer = document.createElement("div");
    quotaDrawer.className = "agent-quota-drawer hidden";

    const split = document.createElement("div");
    split.className = "agent-split";

    const sidebar = document.createElement("aside");
    sidebar.className = "agent-sidebar";

    const main = document.createElement("div");
    main.className = "agent-main";

    split.append(sidebar, main);
    root.append(toolbar, quotaDrawer, split);
    body.appendChild(root);

    let streamContainer = null;

    /** Render the compact horizontal bar-chart quota strip populated on demand by `/api/agent/usage`. */
    function renderQuotaDrawer() {
      if (!aState.showQuota) {
        quotaDrawer.classList.add("hidden");
        return;
      }
      quotaDrawer.classList.remove("hidden");
      const q = aState.quotaData;

      const closeBtnHtml = `<button type="button" class="agent-btn agent-quota-close" data-quota-close="1" title="Hide quota bars">✕</button>`;

      if (aState.quotaLoading && !q) {
        quotaDrawer.innerHTML = `<div class="agent-quota-head"><span>Account Quota</span><div class="agent-toolbar-actions"><span class="agent-monitor-stat">Refreshing…</span>${closeBtnHtml}</div></div>`;
      } else if (!q) {
        quotaDrawer.innerHTML = `<div class="agent-quota-head"><span>Account Quota</span>${closeBtnHtml}</div>`;
      } else if (!q.available) {
        quotaDrawer.innerHTML = `<div class="agent-quota-head"><span>Account Quota</span><div class="agent-toolbar-actions"><span class="agent-form-err">${escapeHtml(
          q.error || "Unavailable"
        )}</span>${closeBtnHtml}</div></div>`;
      } else {
        const groups = Array.isArray(q.groups) ? q.groups : [];
        const updatedLabel = aState.quotaLoading
          ? "Refreshing…"
          : `updated ${formatRelativeTime(q.fetched_at)}`;
        let bodyHtml = "";

        if (groups.length) {
          bodyHtml = `<div class="agent-quota-groups">${groups
            .map((grp) => {
              const rowsHtml = (grp.buckets || [])
                .map((b) => {
                  const pct = Math.max(0, Math.min(100, Number(b.remaining_pct ?? 0)));
                  const displayPct = Math.round(pct);
                  const tone = pct >= 50 ? "ok" : pct >= 20 ? "warn" : "alert";
                  const resetStr = formatResetCountdown(b.reset_time);
                  const tip = [b.name, b.description, resetStr].filter(Boolean).join(" — ");
                  return `
                    <div class="agent-quota-row" title="${escapeHtml(tip)}">
                      <div class="agent-quota-row-top">
                        <span class="agent-quota-bucket">${escapeHtml(b.label || b.name)}</span>
                        <span class="agent-quota-pct agent-quota-pct-${tone}">${displayPct}% left</span>
                      </div>
                      <div class="agent-quota-track">
                        <div class="agent-quota-fill agent-quota-fill-${tone}" style="width:${pct}%"></div>
                      </div>
                      ${resetStr ? `<div class="agent-quota-reset">${escapeHtml(resetStr)}</div>` : ""}
                    </div>
                  `;
                })
                .join("");
              return `
                <div class="agent-quota-group" title="${escapeHtml(grp.description || grp.name)}">
                  <div class="agent-quota-group-title">${escapeHtml(grp.name)}</div>
                  ${rowsHtml}
                </div>
              `;
            })
            .join("")}</div>`;
        } else {
          const fallback =
            q.data != null ? JSON.stringify(q.data, null, 2) : String(q.raw_text || "No usage data returned.");
          bodyHtml = `<pre class="agent-quota-pre">${escapeHtml(fallback)}</pre>`;
        }

        quotaDrawer.innerHTML = `
          <div class="agent-quota-head">
            <span title="${escapeHtml(q.description || "")}">Account Quota · <span class="agent-monitor-stat">${escapeHtml(
              updatedLabel
            )}</span></span>
            ${closeBtnHtml}
          </div>
          ${bodyHtml}
        `;
      }

      const closeBtn = quotaDrawer.querySelector("[data-quota-close]");
      if (closeBtn) {
        closeBtn.addEventListener("click", () => {
          aState.showQuota = false;
          renderQuotaDrawer();
        });
      }
    }

    /** Fetch account-level quota usage on demand (button click or after a completed turn). */
    async function fetchQuota(force = true) {
      if (aState.quotaLoading) return;
      aState.quotaLoading = true;
      quotaBtn.disabled = true;
      quotaBtn.textContent = "↻ Refreshing…";
      renderQuotaDrawer();
      try {
        const resp = await fetch(`/api/agent/usage?refresh=${force ? "true" : "false"}`);
        if (resp.ok) {
          aState.quotaData = await resp.json();
        }
      } catch (_err) {
        // Non-fatal: quota inspection is optional.
      } finally {
        aState.quotaLoading = false;
        quotaBtn.disabled = false;
        quotaBtn.textContent = "↻ Refresh Quota";
        renderQuotaDrawer();
      }
    }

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
              openExternalSession(ext);
            });
            sidebar.appendChild(btn);
          });
        }
      }
    }

    /** Build a lightweight fingerprint for an external transcript payload to skip no-op redraws. */
    function externalDetailSignature(detail) {
      if (!detail) return "";
      const evs = Array.isArray(detail.events) ? detail.events : [];
      const last = evs.length ? evs[evs.length - 1] : null;
      return [
        detail.id || "",
        detail.updated_at || "",
        detail.status || "",
        detail.needs_attention ? "1" : "0",
        detail.total_events ?? evs.length,
        evs.length,
        last ? `${last.kind || ""}:${String(last.text || last.name || "").slice(-80)}` : "",
      ].join("|");
    }

    /** Render the right-hand agent conversation stream or session launcher form. */
    function drawMain() {
      const nextKey = `${aState.view}:${aState.selectedId || ""}`;
      const sameView = main.dataset.renderedKey === nextKey;
      // Capture scroll state and any in-progress reply text BEFORE clearing main.innerHTML.
      const prevScrollTop = sameView && streamContainer ? streamContainer.scrollTop : null;
      const wasNearBottom =
        !sameView ||
        !streamContainer ||
        streamContainer.scrollHeight - streamContainer.scrollTop - streamContainer.clientHeight < 48;
      const prevReplyInput = sameView ? main.querySelector(".agent-reply-form input") : null;
      const prevDraft = prevReplyInput ? prevReplyInput.value : "";
      const hadReplyFocus = Boolean(prevReplyInput && document.activeElement === prevReplyInput);

      main.dataset.renderedKey = nextKey;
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
        const sessUsage = formatUsageInline(sess.usage, { detailed: true });
        const sessMetaParts = [
          escapeHtml(sess.cwd),
          `mode: ${escapeHtml(sess.mode)}`,
          `status: <strong>${escapeHtml(sess.status)}</strong>`,
        ];
        if (sessUsage) {
          sessMetaParts.push(
            `<span title="${escapeHtml(formatUsageTooltip(sess.usage))}">${escapeHtml(sessUsage)}</span>`
          );
        }
        head.innerHTML = `
          <div>
            <div class="agent-detail-title"><span class="agent-provider-tag agent-provider-${escapeHtml(
              sessProvider
            )}">${escapeHtml(sessProvider)}</span> ${escapeHtml(sess.title)}</div>
            <div class="agent-detail-sub">${sessMetaParts.join(" · ")}</div>
          </div>
        `;
        const headBtns = document.createElement("div");
        headBtns.className = "agent-toolbar-actions";

        if (sess.status === "running") {
          const stopBtn = document.createElement("button");
          stopBtn.className = "agent-btn agent-btn-danger";
          stopBtn.textContent = "Stop";
          stopBtn.addEventListener("click", async () => {
            await apiFetch(`/api/agent/sessions/${encodeURIComponent(sess.id)}/stop`, { method: "POST" });
            await openManagedSession(sess.id);
          });
          headBtns.appendChild(stopBtn);
        } else {
          const delBtn = document.createElement("button");
          delBtn.className = "agent-btn";
          delBtn.textContent = "Close";
          delBtn.addEventListener("click", async () => {
            await apiFetch(`/api/agent/sessions/${encodeURIComponent(sess.id)}`, { method: "DELETE" });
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
        if (sess.status === "running") {
          const lastEv = (sess.events || []).slice().reverse().find((e) => e.kind !== "user" && e.kind !== "system");
          const activity = lastEv ? summarizeAgentEvent(lastEv) : "Agent is working…";
          streamContainer.appendChild(
            buildWorkingBanner(sess.turn_started_at || sess.updated_at, activity)
          );
        }
        main.appendChild(streamContainer);

        const replyForm = document.createElement("form");
        replyForm.className = "agent-reply-form";
        const replyInput = document.createElement("input");
        replyInput.className = "todo-input";
        replyInput.value = prevDraft;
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
          const resp = await apiFetch(`/api/agent/sessions/${encodeURIComponent(sess.id)}/message`, {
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

        // Apply scroll AFTER appending replyForm so flex height is finalized and the last line isn't clipped.
        streamContainer.scrollTop =
          wasNearBottom || prevScrollTop === null ? streamContainer.scrollHeight : prevScrollTop;
        if (hadReplyFocus && !replyInput.disabled) {
          replyInput.focus();
        }
        return;
      }

      if (aState.view === "external" && aState.externalItem) {
        const ext = aState.externalDetail || aState.externalItem;
        const displayTitle = aState.externalItem.title || ext.title;
        const extProvider = ext.provider || "agy";
        const canResume = Boolean(providers[extProvider]?.available);
        const events = Array.isArray(aState.externalDetail?.events) ? aState.externalDetail.events : [];

        const head = document.createElement("div");
        head.className = "agent-detail-head";
        const metaParts = [
          `<code>${escapeHtml((ext.conversation_id || ext.id).slice(0, 12))}</code>`,
          `Status: <strong>${escapeHtml(ext.needs_attention ? "waiting for input" : ext.status || "idle")}</strong>`,
        ];
        if (ext.turn_count) {
          metaParts.push(`${ext.turn_count} turn${ext.turn_count === 1 ? "" : "s"}`);
        }
        if (ext.model) {
          metaParts.push(escapeHtml(ext.model));
        }
        const extUsage = formatUsageInline(ext.usage, { detailed: true });
        if (extUsage) {
          metaParts.push(
            `<span title="${escapeHtml(formatUsageTooltip(ext.usage))}">${escapeHtml(extUsage)}</span>`
          );
        }
        head.innerHTML = `
          <div>
            <div class="agent-detail-title"><span class="agent-provider-tag agent-provider-${escapeHtml(
              extProvider
            )}">${escapeHtml(extProvider)}</span> ${escapeHtml(displayTitle)}</div>
            <div class="agent-detail-sub">${metaParts.join(" · ")}</div>
          </div>
        `;
        const headBtns = document.createElement("div");
        headBtns.className = "agent-toolbar-actions";
        const refreshExtBtn = document.createElement("button");
        refreshExtBtn.className = "agent-btn";
        refreshExtBtn.type = "button";
        refreshExtBtn.title = "Reload transcript from disk";
        refreshExtBtn.textContent = "↻ Refresh";
        refreshExtBtn.addEventListener("click", () => openExternalSession(aState.externalItem));
        headBtns.appendChild(refreshExtBtn);
        head.appendChild(headBtns);
        main.appendChild(head);

        streamContainer = document.createElement("div");
        streamContainer.className = "agent-stream";

        if (aState.externalLoading && !events.length) {
          const loadingEl = document.createElement("div");
          loadingEl.className = "empty-state";
          loadingEl.textContent = "Loading conversation transcript…";
          streamContainer.appendChild(loadingEl);
        } else if (events.length) {
          if (aState.externalDetail?.truncated) {
            const note = document.createElement("div");
            note.className = "agent-ev agent-ev-system";
            note.textContent = `Showing the latest ${events.length} of ${aState.externalDetail.total_events} transcript events.`;
            streamContainer.appendChild(note);
          }
          events.forEach((ev) => streamContainer.appendChild(buildAgentEventEl(ev)));
          if (ext.status === "running") {
            streamContainer.appendChild(
              buildWorkingBanner(ext.updated_at, ext.preview || "Terminal agent is running…")
            );
          }
        } else if (ext.preview) {
          const fallback = document.createElement("div");
          fallback.className = "agent-ext-preview";
          fallback.textContent = ext.preview;
          streamContainer.appendChild(fallback);
        } else {
          const empty = document.createElement("div");
          empty.className = "empty-state";
          empty.textContent = "No readable transcript events found for this session.";
          streamContainer.appendChild(empty);
        }

        main.appendChild(streamContainer);

        let resumeInput = null;
        if (canResume) {
          const form = document.createElement("form");
          form.className = "agent-reply-form";
          resumeInput = document.createElement("input");
          resumeInput.className = "todo-input";
          resumeInput.value = prevDraft;
          resumeInput.placeholder = `Resume this ${extProvider} session with a follow-up prompt…`;
          const btn = document.createElement("button");
          btn.className = "agent-btn agent-btn-primary";
          btn.type = "submit";
          btn.textContent = "Resume & Steer";
          form.append(resumeInput, btn);
          form.addEventListener("submit", async (e) => {
            e.preventDefault();
            const prompt = resumeInput.value.trim();
            if (!prompt) return;
            const resp = await apiFetch("/api/agent/sessions", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                prompt,
                provider: extProvider,
                cwd: ext.cwd || aState.cwd || cfg.default_cwd,
                mode: aState.mode,
                title: displayTitle,
                conversation_id: ext.conversation_id || ext.id,
              }),
            });
            if (resp.ok) {
              const detail = await resp.json();
              aState.view = "session";
              aState.selectedId = detail.id;
              aState.sessionDetail = detail;
              aState.externalDetail = null;
              await fetchStatus();
              drawMain();
            }
          });
          main.appendChild(form);
        }

        // Apply scroll AFTER appending the bottom form so streamContainer's final flex height is known.
        streamContainer.scrollTop =
          wasNearBottom || prevScrollTop === null ? streamContainer.scrollHeight : prevScrollTop;
        if (hadReplyFocus && resumeInput) {
          resumeInput.focus();
        }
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
          const resp = await apiFetch("/api/agent/sessions", {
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

    /** Load full parsed conversation history for an external local terminal session. */
    async function openExternalSession(ext, { silent = false } = {}) {
      if (!ext) return;
      const switching = aState.view !== "external" || aState.selectedId !== ext.id;
      const prevSig = switching ? "" : externalDetailSignature(aState.externalDetail);
      aState.view = "external";
      aState.selectedId = ext.id;
      aState.externalItem = ext;
      if (switching) {
        aState.externalDetail = null;
      }
      if (!silent) {
        aState.externalLoading = true;
        drawSidebar();
        drawMain();
      }
      let changed = !silent;
      try {
        const resp = await fetch(`/api/agent/external/${encodeURIComponent(ext.id)}?max_events=200`);
        if (resp.ok) {
          const detail = await resp.json();
          // Ignore stale responses if the user already clicked another session.
          if (aState.view === "external" && aState.selectedId === ext.id) {
            const nextSig = externalDetailSignature(detail);
            aState.externalDetail = detail;
            if (nextSig !== prevSig) {
              changed = true;
            }
          }
        }
      } finally {
        aState.externalLoading = false;
        if (aState.view === "external" && aState.selectedId === ext.id && changed) {
          drawSidebar();
          drawMain();
        }
      }
    }

    /** Load full event history for a Dazzle-managed agent session. */
    async function openManagedSession(sessionId) {
      const resp = await fetch(`/api/agent/sessions/${encodeURIComponent(sessionId)}`);
      if (!resp.ok) return;
      aState.view = "session";
      aState.selectedId = sessionId;
      aState.sessionDetail = await resp.json();
      aState.externalDetail = null;
      drawSidebar();
      drawMain();
    }

    /** Open any session requested by clicking a card in the Overview agent monitor. */
    async function consumePendingSelection() {
      const pending = state.pendingAgentSelection;
      if (!pending) return;
      state.pendingAgentSelection = null;
      if (pending.origin === "Managed") {
        await openManagedSession(pending.id);
        return;
      }
      const latestExt =
        (aState.statusData?.external_sessions || []).find((e) => e.id === pending.id) || pending.item;
      if (latestExt) {
        await openExternalSession(latestExt);
      }
    }

    /** Fetch provider availability and managed/external session lists from the server. */
    async function fetchStatus() {
      const includeExt = cfg.show_external_sessions !== false;
      const resp = await fetch(`/api/agent/status?include_external=${includeExt}`);
      if (!resp.ok) return;
      aState.statusData = await resp.json();
      if (!aState.cwd && aState.statusData.default_cwd) {
        aState.cwd = aState.statusData.default_cwd;
      }
      // Keep the selected external item's summary metadata (title/status) fresh.
      if (aState.view === "external" && aState.selectedId) {
        const refreshed = (aState.statusData.external_sessions || []).find(
          (e) => e.id === aState.selectedId
        );
        if (refreshed) {
          aState.externalItem = refreshed;
        }
      }
      updateStatusPill();
      drawSidebar();
      await consumePendingSelection();
    }

    // Periodically refresh external session list & open external transcript so terminal progress streams live.
    const extPollId = setInterval(async () => {
      await fetchStatus();
      if (aState.view === "external" && aState.externalItem) {
        await openExternalSession(aState.externalItem, { silent: true });
      }
    }, 6000);
    state.panelTimers.push(extPollId);

    // Tick the live elapsed timer on any active "Working…" banner every second without redrawing DOM.
    const elapsedTickId = setInterval(() => {
      const banner = streamContainer?.querySelector(".agent-working-banner");
      if (!banner) return;
      const startMs = Number(banner.dataset.startMs || Date.now());
      const lastActMs = Number(banner.dataset.lastActivityMs || startMs);
      const elapsedSec = (Date.now() - startMs) / 1000;
      const idleSec = (Date.now() - lastActMs) / 1000;
      const elapsedEl = banner.querySelector(".agent-working-elapsed");
      if (elapsedEl) {
        elapsedEl.textContent = formatElapsedSeconds(elapsedSec);
      }
      if (idleSec >= 90) {
        banner.classList.add("is-slow");
        const txt = banner.querySelector(".agent-working-text");
        if (txt && !txt.dataset.slowHint) {
          txt.dataset.slowHint = "1";
          txt.textContent = `${txt.textContent} (still waiting — click Stop if stuck)`;
        }
      }
    }, 1000);
    state.panelTimers.push(elapsedTickId);

    state.agentHooks[panel.id] = {
      onEvent(sessionId, ev) {
        if (aState.view === "session" && aState.selectedId === sessionId) {
          aState.sessionDetail?.events?.push(ev);
          if (streamContainer) {
            const wasNearBottom =
              streamContainer.scrollHeight - streamContainer.scrollTop - streamContainer.clientHeight < 64;
            const el = buildAgentEventEl(ev);
            const banner = streamContainer.querySelector(".agent-working-banner");
            if (banner) {
              streamContainer.insertBefore(el, banner);
              banner.dataset.lastActivityMs = String(Date.now());
              banner.classList.remove("is-slow");
              const txt = banner.querySelector(".agent-working-text");
              const summary = summarizeAgentEvent(ev);
              if (txt && summary) {
                delete txt.dataset.slowHint;
                txt.textContent = summary;
              }
            } else {
              streamContainer.appendChild(el);
            }
            if (wasNearBottom) {
              streamContainer.scrollTop = streamContainer.scrollHeight;
            }
          }
        }
      },
      async onSessionsUpdated() {
        const prevManagedStatus = aState.sessionDetail?.status;
        await fetchStatus();
        if (aState.view === "session" && aState.selectedId) {
          const resp = await fetch(`/api/agent/sessions/${encodeURIComponent(aState.selectedId)}`);
          if (resp.ok) {
            aState.sessionDetail = await resp.json();
            drawMain();
            // Refresh quota bars once automatically right after a managed round completes.
            if (
              prevManagedStatus === "running" &&
              aState.sessionDetail.status !== "running" &&
              aState.showQuota
            ) {
              fetchQuota(true);
            }
          }
        }
      },
    };

    updateStatusPill();
    renderQuotaDrawer();
    drawSidebar();
    drawMain();
    if (aState.view === "external" && aState.externalItem && !aState.externalDetail) {
      openExternalSession(aState.externalItem);
    }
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
    await apiFetch("/api/refresh", { method: "POST" });
    els.refreshAll.disabled = false;
  });

  if (els.logoutBtn) {
    els.logoutBtn.addEventListener("click", async () => {
      await apiFetch("/api/auth/logout", { method: "POST" });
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
