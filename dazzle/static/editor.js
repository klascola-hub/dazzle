(() => {
  const SOURCE_FIELD_DEFS = {
    todo_markdown: [
      { key: "path", label: "Markdown File Path", placeholder: "sample_data/TODO.md", required: true },
      { key: "completed_retention_days", label: "Completed Retention Days", type: "number", placeholder: "0 (same day)" },
      { key: "hide_undated_completed", label: "Hide Undated Completed", type: "checkbox", defaultVal: true },
    ],
    google_tasks: [
      { key: "tasklist", label: "Tasklist ID", placeholder: "@default" },
      { key: "tasklist_name", label: "Tasklist Name (optional)", placeholder: "Personal" },
      { key: "section", label: "Section Header", placeholder: "Personal" },
      { key: "show_completed", label: "Include Completed", type: "checkbox", defaultVal: true },
      { key: "completed_retention_days", label: "Completed Retention Days", type: "number", placeholder: "0" },
      { key: "max_results", label: "Max Results", type: "number", placeholder: "100" },
      { key: "token_path", label: "Token Path", placeholder: ".dazzle/google_token.json" },
    ],
    google_sheet: [
      { key: "spreadsheet_id", label: "Spreadsheet URL or ID", placeholder: "https://docs.google.com/spreadsheets/d/...", required: true },
      { key: "range", label: "Sheet Range", placeholder: "Sheet1!A1:D50" },
      { key: "has_header", label: "First Row Is Header", type: "checkbox", defaultVal: true },
      { key: "token_path", label: "Token Path", placeholder: ".dazzle/google_token.json" },
    ],
    google_doc: [
      { key: "document_id", label: "Google Doc URL or ID", placeholder: "https://docs.google.com/document/d/...", required: true },
      { key: "token_path", label: "Token Path", placeholder: ".dazzle/google_token.json" },
    ],
    google_drive: [
      { key: "folder_id", label: "Folder URL or ID (optional)", placeholder: "https://drive.google.com/drive/folders/..." },
      { key: "query", label: "Drive Search Query", placeholder: "name contains 'Q4'" },
      { key: "limit", label: "Limit", type: "number", placeholder: "25" },
      { key: "order_by", label: "Order By", placeholder: "modifiedTime desc" },
      { key: "token_path", label: "Token Path", placeholder: ".dazzle/google_token.json" },
    ],
    markdown_file: [
      { key: "path", label: "File or Folder Path", placeholder: "sample_data/projects", required: true },
      { key: "glob", label: "Directory Glob", placeholder: "*.md" },
    ],
    file: [
      { key: "path", label: "File Path", placeholder: "sample_data/metrics.csv", required: true },
      { key: "format", label: "Format Override", type: "select", options: ["", "csv", "xlsx", "xlsm", "json", "md", "html", "txt"] },
      { key: "sheet", label: "Excel Sheet Name", placeholder: "Sheet1" },
    ],
    sql: [
      { key: "connection", label: "Connection URL or ODBC String", placeholder: "sqlite:///sample_data/demo.db" },
      { key: "odbc_connect", label: "ODBC Connect String (optional)", placeholder: "Driver={ODBC Driver 17 for SQL Server};..." },
      { key: "dsn", label: "ODBC DSN (optional)", placeholder: "CorpAnalyticsDSN" },
      { key: "server", label: "SQL Server Host (optional)", placeholder: "${SQL_SERVER_HOST}" },
      { key: "database", label: "Database (optional)", placeholder: "OpsDB" },
      { key: "driver", label: "ODBC Driver", placeholder: "ODBC Driver 17 for SQL Server" },
      { key: "trusted_connection", label: "Windows Integrated Auth", type: "checkbox", defaultVal: false },
      { key: "username", label: "Username (use ${ENV_VAR})", placeholder: "${SQL_USER}" },
      { key: "password", label: "Password (use ${ENV_VAR})", placeholder: "${SQL_PASS}" },
      { key: "shape", label: "Output Shape", type: "select", options: ["tabular", "metric"] },
      { key: "query", label: "SQL Query", type: "textarea", placeholder: "SELECT date, count FROM tickets ORDER BY date", required: true, full: true },
    ],
    http_json: [
      { key: "url", label: "Endpoint URL", placeholder: "https://api.example.com/v1/stats", required: true },
      { key: "json_path", label: "JSON Path (optional)", placeholder: "data.items" },
      { key: "timeout", label: "Timeout (seconds)", type: "number", placeholder: "15" },
    ],
    rss: [
      { key: "url", label: "Feed URL", placeholder: "https://hnrss.org/frontpage", required: true },
      { key: "limit", label: "Max Entries", type: "number", placeholder: "25" },
      { key: "timeout", label: "Timeout (seconds)", type: "number", placeholder: "15" },
    ],
    shell: [
      { key: "command", label: "Shell Command", placeholder: "git status -sb", required: true },
      { key: "cwd", label: "Working Directory", placeholder: "." },
      { key: "format", label: "Output Format", type: "select", options: ["auto", "json", "html", "text"] },
      { key: "timeout", label: "Timeout (seconds)", type: "number", placeholder: "30" },
    ],
    python: [
      { key: "module", label: "Python Callable (path/file.py:fn)", placeholder: "plugins/example_chart.py:fetch_watchlist", required: true },
    ],
  };
  SOURCE_FIELD_DEFS.http = SOURCE_FIELD_DEFS.http_json;
  SOURCE_FIELD_DEFS.script = SOURCE_FIELD_DEFS.shell;

  const COMMON_SOURCE_KEYS = new Set([
    "type",
    "interval",
    "watch",
    "record_history",
    "history_limit",
    "stale_after",
    "transform",
  ]);

  const KNOWN_VISUAL_KEYS = new Set([
    "type",
    "chart_type",
    "x",
    "y",
    "color",
    "use_history",
    "python_chart",
    "x_title",
    "y_title",
    "value_field",
    "label",
    "prefix",
    "suffix",
    "decimals",
    "thresholds",
    "columns",
    "max_rows",
    "collapsible",
    "iframe_url",
    "html",
    "default_provider",
    "default_cwd",
    "default_mode",
    "default_model",
    "show_external_sessions",
    "read_only",
    "max_sessions",
    "agent_tab",
  ]);

  const editorState = {
    editMode: false,
    config: null,
    dragging: false,
    pendingRender: false,
    dragFromIndex: null,
    toastTimer: null,
    callbacks: null,
  };

  /** Deep-clone plain JSON-compatible objects without mutating cached editor state. */
  function cloneJson(value) {
    return JSON.parse(JSON.stringify(value));
  }

  /** Create a DOM element with attributes, event listeners, and children cleanly. */
  function el(tag, attrs = {}, children = []) {
    const node = document.createElement(tag);
    Object.entries(attrs).forEach(([k, v]) => {
      if (v === undefined || v === null) return;
      if (k === "className") {
        node.className = v;
      } else if (k === "textContent") {
        node.textContent = v;
      } else if (k === "value") {
        // Assign .value directly so <textarea> and <select> initialize properly.
        node.value = String(v);
      } else if (k.startsWith("on") && typeof v === "function") {
        node.addEventListener(k.slice(2).toLowerCase(), v);
      } else if (typeof v === "boolean") {
        if (v) node.setAttribute(k, "");
        node[k] = v;
      } else {
        node.setAttribute(k, String(v));
      }
    });
    const list = Array.isArray(children) ? children : [children];
    list.forEach((child) => {
      if (child === null || child === undefined || child === false) return;
      node.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
    });
    return node;
  }

  /** Display a transient toast banner in the bottom-right corner. */
  function showToast(message, isError = false) {
    const toast = document.getElementById("editor-toast");
    if (!toast) return;
    toast.textContent = message;
    toast.className = `editor-toast${isError ? " error" : ""}`;
    clearTimeout(editorState.toastTimer);
    editorState.toastTimer = setTimeout(() => {
      toast.classList.add("hidden");
    }, 3200);
  }

  /** Perform a JSON fetch request with the X-Dazzle CSRF header, redirecting on 401. */
  async function apiJson(url, options = {}) {
    const headers = { "X-Dazzle": "1", ...(options.headers || {}) };
    const resp = await fetch(url, { ...options, headers });
    if (resp.status === 401) {
      location.href = "/login";
      throw new Error("Authentication required");
    }
    const payload = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(payload.detail || payload.error || `HTTP ${resp.status}`);
    }
    return payload;
  }

  /** Fetch the unexpanded editor payload (`server`, `sources`, `tabs`, `raw_yaml`, `source_fields`). */
  async function fetchEditorConfig() {
    editorState.config = await apiJson("/api/config/editor");
    return editorState.config;
  }

  /** Ensure `editorState.config` is loaded before opening a modal or applying an edit. */
  async function ensureEditorConfig() {
    if (!editorState.config) {
      await fetchEditorConfig();
    }
    return editorState.config;
  }

  /** Persist partial config updates via `PUT /api/config/editor` and sync UI state. */
  async function saveEditorSections(sections, successMessage = "Saved to dashboard.yaml") {
    const result = await apiJson("/api/config/editor", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(sections),
    });
    if (result.snapshot && editorState.callbacks?.setSnapshot) {
      editorState.callbacks.setSnapshot(result.snapshot);
    }
    await fetchEditorConfig();
    editorState.callbacks?.requestRender?.();
    showToast(successMessage);
    return result;
  }

  /** Persist raw `dashboard.yaml` text via `PUT /api/config/raw` and sync UI state. */
  async function saveRawYaml(rawYaml) {
    const result = await apiJson("/api/config/raw", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ raw_yaml: rawYaml }),
    });
    if (result.snapshot && editorState.callbacks?.setSnapshot) {
      editorState.callbacks.setSnapshot(result.snapshot);
    }
    await fetchEditorConfig();
    editorState.callbacks?.requestRender?.();
    showToast("Saved raw dashboard.yaml");
    return result;
  }

  /** Close any open modal dialog inside `#editor-modal-root`. */
  function closeModal() {
    const root = document.getElementById("editor-modal-root");
    if (root) root.innerHTML = "";
  }

  /** Render a modal shell inside `#editor-modal-root` and return its body/footer hosts. */
  function openModalShell(titleText, { wide = false } = {}) {
    const root = document.getElementById("editor-modal-root");
    if (!root) return null;
    root.innerHTML = "";

    const bodyEl = el("div", { className: "editor-modal-body" });
    const footerEl = el("div", { className: "editor-modal-footer" });
    const modal = el("div", { className: `editor-modal${wide ? " editor-modal-wide" : ""}` }, [
      el("div", { className: "editor-modal-header" }, [
        el("span", { className: "editor-modal-title", textContent: titleText }),
        el("button", {
          type: "button",
          className: "editor-modal-close",
          title: "Close (Esc)",
          textContent: "✕",
          onClick: closeModal,
        }),
      ]),
      bodyEl,
      footerEl,
    ]);

    const backdrop = el(
      "div",
      {
        className: "editor-modal-backdrop",
        onClick: (e) => {
          if (e.target === backdrop) closeModal();
        },
      },
      [modal]
    );
    root.appendChild(backdrop);
    return { bodyEl, footerEl };
  }

  /** Strip empty/default fields from a panel dictionary before saving to YAML. */
  function normalizePanelForSave(panel) {
    const out = {};
    if (panel.id) out.id = panel.id;
    out.title = String(panel.title || "").trim() || "Untitled Panel";
    if (panel.source) out.source = panel.source;
    if (panel.col_span && Number(panel.col_span) > 1) out.col_span = Number(panel.col_span);
    if (panel.row_span && Number(panel.row_span) > 1) out.row_span = Number(panel.row_span);
    if (panel.transform && String(panel.transform).trim()) {
      out.transform = String(panel.transform).trim();
    }

    const vis = {};
    Object.entries(panel.visual || {}).forEach(([k, v]) => {
      if (v === undefined || v === null || v === "") return;
      if (Array.isArray(v) && v.length === 0) return;
      if (typeof v === "object" && !Array.isArray(v) && Object.keys(v).length === 0) return;
      vis[k] = v;
    });
    if (!vis.type) vis.type = "markdown_card";
    out.visual = vis;
    return out;
  }

  /** Strip empty/default fields from a source dictionary before saving to YAML. */
  function normalizeSourceForSave(source) {
    const out = {};
    Object.entries(source || {}).forEach(([k, v]) => {
      if (v === undefined || v === null || v === "") return;
      if ((k === "watch" || k === "record_history") && v === false) return;
      if (k === "history_limit" && Number(v) === 500) return;
      if (typeof v === "object" && !Array.isArray(v) && Object.keys(v).length === 0) return;
      out[k] = v;
    });
    return out;
  }

  /** Count how many panels across all tabs reference a given source ID. */
  function findPanelsReferencingSource(tabs, sourceId) {
    const refs = [];
    (tabs || []).forEach((tab) => {
      (tab.panels || []).forEach((panel) => {
        if (panel.source === sourceId) {
          refs.push(`${tab.name} → ${panel.title}`);
        }
      });
    });
    return refs;
  }

  /** Reorder two panels within the active tab and save immediately. */
  async function movePanel(tabIndex, fromIndex, toIndex) {
    const cfg = await ensureEditorConfig();
    const tabs = cloneJson(cfg.tabs || []);
    const tab = tabs[tabIndex];
    if (!tab || !Array.isArray(tab.panels)) return;
    if (fromIndex < 0 || toIndex < 0 || fromIndex >= tab.panels.length || toIndex >= tab.panels.length) {
      return;
    }
    const [moved] = tab.panels.splice(fromIndex, 1);
    tab.panels.splice(toIndex, 0, moved);
    await saveEditorSections({ tabs }, "Updated panel order");
  }

  /** Duplicate a panel inside the active tab and save immediately. */
  async function duplicatePanel(tabIndex, panelIndex) {
    const cfg = await ensureEditorConfig();
    const tabs = cloneJson(cfg.tabs || []);
    const tab = tabs[tabIndex];
    if (!tab || !tab.panels?.[panelIndex]) return;
    const copy = cloneJson(tab.panels[panelIndex]);
    delete copy.id;
    copy.title = `${copy.title || "Panel"} (Copy)`;
    tab.panels.splice(panelIndex + 1, 0, copy);
    await saveEditorSections({ tabs }, `Duplicated "${copy.title}"`);
  }

  /** Delete a panel from the active tab after confirmation. */
  async function deletePanel(tabIndex, panelIndex) {
    const cfg = await ensureEditorConfig();
    const tabs = cloneJson(cfg.tabs || []);
    const tab = tabs[tabIndex];
    const panel = tab?.panels?.[panelIndex];
    if (!panel) return;
    if (!confirm(`Remove panel "${panel.title}" from "${tab.name}"?`)) return;
    tab.panels.splice(panelIndex, 1);
    await saveEditorSections({ tabs }, `Removed "${panel.title}"`);
  }

  /** Open the Panel & Visual Settings modal for creating or editing a panel. */
  async function openPanelModal(tabIndex, panelIndex = null) {
    const cfg = await ensureEditorConfig();
    const tabs = cloneJson(cfg.tabs || []);
    const sources = cfg.sources || {};
    const sourceFields = cfg.source_fields || {};
    const isNew = panelIndex === null || panelIndex === undefined;
    const targetTab = tabs[tabIndex];
    if (!targetTab) return;

    const existing = isNew ? null : cloneJson(targetTab.panels?.[panelIndex] || {});
    const draft = existing || {
      title: "",
      source: Object.keys(sources)[0] || "",
      col_span: 1,
      row_span: 1,
      visual: { type: "chart", chart_type: "line" },
    };
    draft.visual = draft.visual || { type: "chart" };

    let selectedTabIdx = tabIndex;
    let chartMode = draft.visual.python_chart ? "python" : "yaml";

    const shell = openModalShell(isNew ? "Add Dashboard Panel" : `Edit Panel — ${draft.title || "Panel"}`);
    if (!shell) return;
    const { bodyEl, footerEl } = shell;

    const errBox = el("div", { className: "editor-error hidden" });
    const dynamicVisualHost = el("div", { className: "editor-form-grid" });

    // Shared field inputs
    const titleInput = el("input", {
      className: "editor-input",
      value: draft.title || "",
      placeholder: "e.g., Ticket Volume Trend",
    });

    const visualTypeSelect = el("select", { className: "editor-select" });
    (cfg.schema?.visual_types || ["chart", "kpi", "table", "checklist", "markdown_card", "html", "agent", "agent_monitor"]).forEach(
      (vt) => {
        visualTypeSelect.appendChild(
          el("option", { value: vt, textContent: vt, selected: draft.visual.type === vt })
        );
      }
    );

    const sourceSelect = el("select", { className: "editor-select" });
    function populateSourceSelect() {
      sourceSelect.innerHTML = "";
      sourceSelect.appendChild(el("option", { value: "", textContent: "(none — static / agent panel)" }));
      Object.entries(editorState.config?.sources || {}).forEach(([sid, scfg]) => {
        sourceSelect.appendChild(
          el("option", {
            value: sid,
            textContent: `${sid} (${scfg.type})`,
            selected: draft.source === sid,
          })
        );
      });
    }
    populateSourceSelect();

    const tabSelect = el("select", { className: "editor-select" });
    tabs.forEach((t, idx) => {
      tabSelect.appendChild(
        el("option", { value: String(idx), textContent: t.name, selected: idx === selectedTabIdx })
      );
    });
    tabSelect.addEventListener("change", () => {
      selectedTabIdx = Number(tabSelect.value);
    });

    const colSpanInput = el("input", {
      className: "editor-input",
      type: "number",
      min: "1",
      max: "6",
      value: String(draft.col_span || 1),
    });
    const rowSpanInput = el("input", {
      className: "editor-input",
      type: "number",
      min: "1",
      max: "6",
      value: String(draft.row_span || 1),
    });
    const transformInput = el("input", {
      className: "editor-input",
      value: draft.transform || "",
      placeholder: "Optional: plugins/my_transform.py:transform_fn",
    });

    /** Return discovered field names for the currently selected source. */
    function activeSourceFields() {
      const sid = sourceSelect.value;
      return (editorState.config?.source_fields?.[sid] || sourceFields[sid] || []);
    }

    /** Rebuild dynamic visual-type-specific controls when type or source changes. */
    function renderVisualFields() {
      dynamicVisualHost.innerHTML = "";
      const v = draft.visual;
      const vType = visualTypeSelect.value;
      v.type = vType;

      const fields = activeSourceFields();
      const datalistId = "dazzle-source-fields-dl";
      const datalist = el("datalist", { id: datalistId });
      fields.forEach((f) => datalist.appendChild(el("option", { value: f })));
      dynamicVisualHost.appendChild(datalist);

      /** Helper to append a field wrapper into the visual grid. */
      function addField(label, inputEl, { full = false, help = null, extra = null } = {}) {
        const wrap = el("div", { className: `editor-field${full ? " full" : ""}` }, [
          el("label", { textContent: label }),
          inputEl,
          extra,
          help ? el("div", { className: "editor-help", textContent: help }) : null,
        ]);
        dynamicVisualHost.appendChild(wrap);
      }

      if (vType === "chart") {
        const modeBar = el("div", { className: "editor-mode-tabs" }, [
          el("button", {
            type: "button",
            className: `editor-mode-tab${chartMode === "yaml" ? " active" : ""}`,
            textContent: "YAML Chart Settings",
            onClick: () => {
              chartMode = "yaml";
              delete v.python_chart;
              renderVisualFields();
            },
          }),
          el("button", {
            type: "button",
            className: `editor-mode-tab${chartMode === "python" ? " active" : ""}`,
            textContent: "Custom Python Plotly",
            onClick: () => {
              chartMode = "python";
              renderVisualFields();
            },
          }),
        ]);
        addField("Chart Mode", modeBar, { full: true });

        if (chartMode === "python") {
          const pyInput = el("input", {
            className: "editor-input",
            value: v.python_chart || "",
            placeholder: "plugins/example_chart.py:build_watchlist_chart",
            onInput: (e) => {
              v.python_chart = e.target.value;
            },
          });
          addField("Python Chart Function", pyInput, {
            full: true,
            help: "Format: path/to/file.py:function_name (must return a Plotly Figure or dict).",
          });
        } else {
          const chartTypeSel = el("select", {
            className: "editor-select",
            onChange: (e) => {
              v.chart_type = e.target.value;
            },
          });
          (cfg.schema?.chart_types || ["line", "bar", "area", "scatter", "sparkline"]).forEach((ct) => {
            chartTypeSel.appendChild(
              el("option", { value: ct, textContent: ct, selected: (v.chart_type || "line") === ct })
            );
          });
          addField("Chart Type", chartTypeSel);

          const xInput = el("input", {
            className: "editor-input",
            list: datalistId,
            value: v.x || "",
            placeholder: fields[0] || "date or recorded_at",
            onInput: (e) => {
              v.x = e.target.value;
            },
          });
          addField("X-Axis Field", xInput);

          const yStr = Array.isArray(v.y) ? v.y.join(", ") : v.y || "";
          const yInput = el("input", {
            className: "editor-input",
            value: yStr,
            placeholder: "Comma-separated fields (e.g., open_tickets, resolved_tickets)",
            onInput: (e) => {
              const parts = e.target.value
                .split(",")
                .map((s) => s.trim())
                .filter(Boolean);
              v.y = parts.length <= 1 ? parts[0] || "" : parts;
            },
          });
          const chipBar = fields.length
            ? el(
                "div",
                { className: "editor-chips" },
                fields.map((f) =>
                  el("button", {
                    type: "button",
                    className: "editor-chip",
                    textContent: `+ ${f}`,
                    onClick: () => {
                      const current = Array.isArray(v.y)
                        ? [...v.y]
                        : v.y
                        ? [v.y]
                        : [];
                      if (!current.includes(f)) current.push(f);
                      v.y = current.length === 1 ? current[0] : current;
                      yInput.value = current.join(", ");
                    },
                  })
                )
              )
            : null;
          addField("Y-Axis Field(s)", yInput, {
            full: true,
            extra: chipBar,
            help: "Click a discovered source field chip to add it as a series.",
          });

          addField(
            "X-Axis Title",
            el("input", {
              className: "editor-input",
              value: v.x_title || "",
              placeholder: "Optional",
              onInput: (e) => {
                v.x_title = e.target.value;
              },
            })
          );
          addField(
            "Y-Axis Title",
            el("input", {
              className: "editor-input",
              value: v.y_title || "",
              placeholder: "Optional",
              onInput: (e) => {
                v.y_title = e.target.value;
              },
            })
          );

          const histWrap = el("label", { className: "editor-checkbox-row" }, [
            el("input", {
              type: "checkbox",
              checked: Boolean(v.use_history),
              onChange: (e) => {
                v.use_history = e.target.checked;
              },
            }),
            el("span", { textContent: "Plot historical snapshots from SQLite (use_history)" }),
          ]);
          addField("History Mode", histWrap, { full: true });
        }

        const thresh = v.thresholds || {};
        addField(
          "Warn Threshold",
          el("input", {
            className: "editor-input",
            type: "number",
            step: "any",
            value: thresh.warn ?? "",
            placeholder: "Optional",
            onInput: (e) => {
              v.thresholds = v.thresholds || {};
              v.thresholds.warn = e.target.value === "" ? null : Number(e.target.value);
            },
          })
        );
        addField(
          "Alert Threshold",
          el("input", {
            className: "editor-input",
            type: "number",
            step: "any",
            value: thresh.alert ?? "",
            placeholder: "Optional",
            onInput: (e) => {
              v.thresholds = v.thresholds || {};
              v.thresholds.alert = e.target.value === "" ? null : Number(e.target.value);
            },
          })
        );
      } else if (vType === "kpi") {
        addField(
          "Value Field",
          el("input", {
            className: "editor-input",
            list: datalistId,
            value: v.value_field || "",
            placeholder: fields[0] || "count",
            onInput: (e) => {
              v.value_field = e.target.value;
            },
          })
        );
        addField(
          "Display Label",
          el("input", {
            className: "editor-input",
            value: v.label || "",
            placeholder: "Defaults to panel title",
            onInput: (e) => {
              v.label = e.target.value;
            },
          })
        );
        addField(
          "Prefix",
          el("input", {
            className: "editor-input",
            value: v.prefix || "",
            placeholder: "e.g., $",
            onInput: (e) => {
              v.prefix = e.target.value;
            },
          })
        );
        addField(
          "Suffix",
          el("input", {
            className: "editor-input",
            value: v.suffix || "",
            placeholder: "e.g., % or ms",
            onInput: (e) => {
              v.suffix = e.target.value;
            },
          })
        );
        addField(
          "Decimals",
          el("input", {
            className: "editor-input",
            type: "number",
            min: "0",
            max: "6",
            value: v.decimals ?? "",
            placeholder: "Auto",
            onInput: (e) => {
              v.decimals = e.target.value === "" ? null : Number(e.target.value);
            },
          })
        );
        const dirSel = el("select", {
          className: "editor-select",
          onChange: (e) => {
            v.thresholds = v.thresholds || {};
            v.thresholds.direction = e.target.value;
          },
        });
        ["above", "below"].forEach((d) => {
          dirSel.appendChild(
            el("option", { value: d, textContent: d, selected: (v.thresholds?.direction || "above") === d })
          );
        });
        addField("Threshold Direction", dirSel);
        addField(
          "Warn Threshold",
          el("input", {
            className: "editor-input",
            type: "number",
            step: "any",
            value: v.thresholds?.warn ?? "",
            onInput: (e) => {
              v.thresholds = v.thresholds || {};
              v.thresholds.warn = e.target.value === "" ? null : Number(e.target.value);
            },
          })
        );
        addField(
          "Alert Threshold",
          el("input", {
            className: "editor-input",
            type: "number",
            step: "any",
            value: v.thresholds?.alert ?? "",
            onInput: (e) => {
              v.thresholds = v.thresholds || {};
              v.thresholds.alert = e.target.value === "" ? null : Number(e.target.value);
            },
          })
        );
      } else if (vType === "table") {
        const colsInput = el("input", {
          className: "editor-input",
          value: Array.isArray(v.columns) ? v.columns.join(", ") : "",
          placeholder: "Leave blank for all columns",
          onInput: (e) => {
            const cols = e.target.value
              .split(",")
              .map((s) => s.trim())
              .filter(Boolean);
            v.columns = cols.length ? cols : null;
          },
        });
        const chipBar = fields.length
          ? el(
              "div",
              { className: "editor-chips" },
              fields.map((f) =>
                el("button", {
                  type: "button",
                  className: "editor-chip",
                  textContent: `+ ${f}`,
                  onClick: () => {
                    const curr = Array.isArray(v.columns) ? [...v.columns] : [];
                    if (!curr.includes(f)) curr.push(f);
                    v.columns = curr;
                    colsInput.value = curr.join(", ");
                  },
                })
              )
            )
          : null;
        addField("Columns (optional)", colsInput, { full: true, extra: chipBar });
        addField(
          "Max Rows",
          el("input", {
            className: "editor-input",
            type: "number",
            min: "1",
            max: "5000",
            value: v.max_rows ?? 200,
            onInput: (e) => {
              v.max_rows = e.target.value === "" ? null : Number(e.target.value);
            },
          })
        );
      } else if (vType === "checklist") {
        dynamicVisualHost.appendChild(
          el("div", {
            className: "editor-help full",
            style: "grid-column: 1 / -1",
            textContent:
              "Interactive checklist works with todo_markdown and google_tasks sources (supports #tags, due:YYYY-MM-DD, and same-day done aging).",
          })
        );
      } else if (vType === "markdown_card") {
        const chk = el("label", { className: "editor-checkbox-row" }, [
          el("input", {
            type: "checkbox",
            checked: v.collapsible !== false,
            onChange: (e) => {
              v.collapsible = e.target.checked;
            },
          }),
          el("span", { textContent: "Collapsible ## headings (collapsible: true)" }),
        ]);
        addField("Markdown Options", chk, { full: true });
      } else if (vType === "html") {
        addField(
          "Embed URL (iframe_url, optional)",
          el("input", {
            className: "editor-input",
            value: v.iframe_url || "",
            placeholder: "https://...",
            onInput: (e) => {
              v.iframe_url = e.target.value;
            },
          }),
          { full: true }
        );
        addField(
          "Inline HTML (optional)",
          el("textarea", {
            className: "editor-textarea",
            value: v.html || "",
            placeholder: "<div>...</div>",
            onInput: (e) => {
              v.html = e.target.value;
            },
          }),
          { full: true }
        );
      } else if (vType === "agent" || vType === "agent_monitor") {
        if (vType === "agent") {
          const provSel = el("select", {
            className: "editor-select",
            onChange: (e) => {
              v.default_provider = e.target.value;
            },
          });
          ["auto", "agy", "codex"].forEach((p) => {
            provSel.appendChild(
              el("option", { value: p, textContent: p, selected: (v.default_provider || "auto") === p })
            );
          });
          addField("Default Provider", provSel);
          addField(
            "Default Working Directory",
            el("input", {
              className: "editor-input",
              value: v.default_cwd || ".",
              onInput: (e) => {
                v.default_cwd = e.target.value;
              },
            })
          );
          const modeSel = el("select", {
            className: "editor-select",
            onChange: (e) => {
              v.default_mode = e.target.value;
            },
          });
          ["accept-edits", "plan", "auto"].forEach((m) => {
            modeSel.appendChild(
              el("option", { value: m, textContent: m, selected: (v.default_mode || "accept-edits") === m })
            );
          });
          addField("Default Mode", modeSel);
          addField(
            "Default Model (optional)",
            el("input", {
              className: "editor-input",
              value: v.default_model || "",
              placeholder: "Provider default",
              onInput: (e) => {
                v.default_model = e.target.value;
              },
            })
          );
          const roChk = el("label", { className: "editor-checkbox-row" }, [
            el("input", {
              type: "checkbox",
              checked: Boolean(v.read_only),
              onChange: (e) => {
                v.read_only = e.target.checked;
              },
            }),
            el("span", { textContent: "Read-only monitor mode (read_only)" }),
          ]);
          addField("Display Mode", roChk, { full: true });
        } else {
          addField(
            "Max Sessions",
            el("input", {
              className: "editor-input",
              type: "number",
              min: "1",
              max: "50",
              value: v.max_sessions ?? 8,
              onInput: (e) => {
                v.max_sessions = e.target.value === "" ? null : Number(e.target.value);
              },
            })
          );
          addField(
            "Target AI Tab Name (optional)",
            el("input", {
              className: "editor-input",
              value: v.agent_tab || "",
              placeholder: "AI Agent",
              onInput: (e) => {
                v.agent_tab = e.target.value;
              },
            })
          );
        }
        const extChk = el("label", { className: "editor-checkbox-row" }, [
          el("input", {
            type: "checkbox",
            checked: v.show_external_sessions !== false,
            onChange: (e) => {
              v.show_external_sessions = e.target.checked;
            },
          }),
          el("span", { textContent: "Include local terminal agy / Codex sessions" }),
        ]);
        addField("Session Discovery", extChk, { full: true });
      }
    }

    visualTypeSelect.addEventListener("change", renderVisualFields);
    sourceSelect.addEventListener("change", () => {
      draft.source = sourceSelect.value || null;
      renderVisualFields();
    });

    const sourceControlRow = el("div", { className: "editor-field-row" }, [
      sourceSelect,
      el("button", {
        type: "button",
        className: "edit-btn",
        textContent: "+ Source",
        title: "Open Data Sources Manager",
        onClick: () => openSourcesModal(sourceSelect.value || null),
      }),
    ]);

    bodyEl.appendChild(errBox);
    bodyEl.appendChild(el("div", { className: "editor-section-title", textContent: "Panel Basics" }));
    bodyEl.appendChild(
      el("div", { className: "editor-form-grid" }, [
        el("div", { className: "editor-field" }, [el("label", { textContent: "Panel Title" }), titleInput]),
        el("div", { className: "editor-field" }, [
          el("label", { textContent: "Visual Type" }),
          visualTypeSelect,
        ]),
        el("div", { className: "editor-field full" }, [
          el("label", { textContent: "Data Source" }),
          sourceControlRow,
        ]),
        el("div", { className: "editor-field" }, [el("label", { textContent: "Tab" }), tabSelect]),
        el("div", { className: "editor-field" }, [
          el("label", { textContent: "Grid Span (Cols × Rows)" }),
          el("div", { className: "editor-field-row" }, [colSpanInput, el("span", { textContent: "×" }), rowSpanInput]),
        ]),
        el("div", { className: "editor-field full" }, [
          el("label", { textContent: "Panel Transform (optional)" }),
          transformInput,
        ]),
      ])
    );

    bodyEl.appendChild(
      el("div", { className: "editor-section-title", textContent: "Visual Settings" })
    );
    bodyEl.appendChild(dynamicVisualHost);
    renderVisualFields();

    const saveBtn = el("button", {
      type: "button",
      className: "edit-btn edit-btn-primary",
      textContent: isNew ? "Add Panel" : "Save Panel",
      onClick: async () => {
        errBox.classList.add("hidden");
        draft.title = titleInput.value.trim();
        draft.source = sourceSelect.value || null;
        draft.col_span = Math.max(1, Number(colSpanInput.value) || 1);
        draft.row_span = Math.max(1, Number(rowSpanInput.value) || 1);
        draft.transform = transformInput.value.trim() || null;

        // Clean empty threshold sub-object so we don't emit `{}` to YAML.
        if (draft.visual.thresholds) {
          const t = {};
          if (draft.visual.thresholds.warn !== null && draft.visual.thresholds.warn !== undefined) {
            t.warn = draft.visual.thresholds.warn;
          }
          if (draft.visual.thresholds.alert !== null && draft.visual.thresholds.alert !== undefined) {
            t.alert = draft.visual.thresholds.alert;
          }
          if (draft.visual.thresholds.direction && (t.warn !== undefined || t.alert !== undefined)) {
            if (draft.visual.thresholds.direction !== "above") {
              t.direction = draft.visual.thresholds.direction;
            }
          }
          draft.visual.thresholds = Object.keys(t).length ? t : null;
        }

        // Preserve any unknown extra visual keys while keeping standard shape clean.
        const cleaned = normalizePanelForSave(draft);
        Object.entries(existing?.visual || {}).forEach(([k, v]) => {
          if (!KNOWN_VISUAL_KEYS.has(k) && cleaned.visual[k] === undefined) {
            cleaned.visual[k] = v;
          }
        });

        const nextTabs = cloneJson(editorState.config?.tabs || []);
        if (isNew) {
          nextTabs[selectedTabIdx].panels = nextTabs[selectedTabIdx].panels || [];
          nextTabs[selectedTabIdx].panels.push(cleaned);
        } else if (selectedTabIdx === tabIndex) {
          nextTabs[tabIndex].panels[panelIndex] = cleaned;
        } else {
          nextTabs[tabIndex].panels.splice(panelIndex, 1);
          nextTabs[selectedTabIdx].panels = nextTabs[selectedTabIdx].panels || [];
          nextTabs[selectedTabIdx].panels.push(cleaned);
        }

        saveBtn.disabled = true;
        try {
          await saveEditorSections({ tabs: nextTabs }, `Saved panel "${cleaned.title}"`);
          if (selectedTabIdx !== tabIndex && editorState.callbacks?.setActiveTab) {
            editorState.callbacks.setActiveTab(selectedTabIdx);
            editorState.callbacks.requestRender?.();
          }
          closeModal();
        } catch (err) {
          errBox.textContent = err.message || String(err);
          errBox.classList.remove("hidden");
        } finally {
          saveBtn.disabled = false;
        }
      },
    });

    footerEl.appendChild(
      el("div", { className: "editor-modal-footer-actions" }, [
        el("button", { type: "button", className: "edit-btn", textContent: "Cancel", onClick: closeModal }),
        saveBtn,
      ])
    );
  }

  /** Open the two-pane Data Sources Manager modal with live Test Source preview. */
  async function openSourcesModal(initialSourceId = null) {
    const cfg = await ensureEditorConfig();
    const sourcesCopy = cloneJson(cfg.sources || {});
    const tabsCopy = cloneJson(cfg.tabs || []);
    const allIds = Object.keys(sourcesCopy);
    let activeId = initialSourceId && sourcesCopy[initialSourceId] ? initialSourceId : allIds[0] || null;
    let isCreatingNew = !activeId;
    let draftId = activeId || "new_source";
    let draftCfg = activeId ? cloneJson(sourcesCopy[activeId]) : { type: "file", path: "", watch: true };

    const shell = openModalShell("Data Sources Manager", { wide: true });
    if (!shell) return;
    const { bodyEl, footerEl } = shell;

    const listHost = el("div", { className: "sources-list" });
    const detailHost = el("div", { className: "sources-detail" });
    const layout = el("div", { className: "sources-layout" }, [
      el("div", { className: "sources-sidebar" }, [
        el("button", {
          type: "button",
          className: "edit-btn edit-btn-primary",
          textContent: "+ Add Source",
          onClick: () => {
            isCreatingNew = true;
            activeId = null;
            let idx = 1;
            while (sourcesCopy[`new_source_${idx}`]) idx += 1;
            draftId = `new_source_${idx}`;
            draftCfg = { type: "file", path: "", watch: true };
            renderSidebar();
            renderDetail();
          },
        }),
        listHost,
      ]),
      detailHost,
    ]);
    bodyEl.appendChild(layout);

    /** Render the selectable list of configured sources in the left pane. */
    function renderSidebar() {
      listHost.innerHTML = "";
      const ids = Object.keys(sourcesCopy);
      if (!ids.length) {
        listHost.appendChild(el("div", { className: "editor-help", textContent: "No sources configured yet." }));
        return;
      }
      ids.forEach((sid) => {
        const scfg = sourcesCopy[sid];
        const refs = findPanelsReferencingSource(tabsCopy, sid).length;
        const btn = el(
          "button",
          {
            type: "button",
            className: `source-item-btn${!isCreatingNew && activeId === sid ? " active" : ""}`,
            onClick: () => {
              isCreatingNew = false;
              activeId = sid;
              draftId = sid;
              draftCfg = cloneJson(sourcesCopy[sid]);
              renderSidebar();
              renderDetail();
            },
          },
          [
            el("span", { className: "source-item-id", textContent: sid }),
            el("span", {
              className: "source-item-meta",
              textContent: `${scfg.type} · ${refs} panel${refs === 1 ? "" : "s"}`,
            }),
          ]
        );
        listHost.appendChild(btn);
      });
    }

    let currentExtraError = null;
    let extraText = "";

    /** Extract extra unlisted connector keys into a JSON string for round-trip preservation. */
    function computeExtraJson(cfgObj) {
      const known = new Set(COMMON_SOURCE_KEYS);
      (SOURCE_FIELD_DEFS[cfgObj.type] || []).forEach((d) => known.add(d.key));
      const extras = {};
      Object.entries(cfgObj).forEach(([k, v]) => {
        if (!known.has(k)) extras[k] = v;
      });
      return Object.keys(extras).length ? JSON.stringify(extras, null, 2) : "";
    }

    /** Assemble the normalized source object from current form draft and Extra JSON box. */
    function buildCandidateSource() {
      const candidate = cloneJson(draftCfg);
      const known = new Set(COMMON_SOURCE_KEYS);
      (SOURCE_FIELD_DEFS[candidate.type] || []).forEach((d) => known.add(d.key));
      // Strip previous extra keys first so edits/removals in the Extra JSON box take effect.
      Object.keys(candidate).forEach((k) => {
        if (!known.has(k)) delete candidate[k];
      });

      currentExtraError = null;
      const trimmedExtra = extraText.trim();
      if (trimmedExtra) {
        let parsedExtra;
        try {
          parsedExtra = JSON.parse(trimmedExtra);
        } catch (err) {
          currentExtraError = `Invalid Extra Parameters JSON: ${err.message}`;
          throw new Error(currentExtraError);
        }
        if (!parsedExtra || typeof parsedExtra !== "object" || Array.isArray(parsedExtra)) {
          currentExtraError = "Extra Parameters must be a JSON object (e.g., {\"headers\": {...}}).";
          throw new Error(currentExtraError);
        }
        Object.assign(candidate, parsedExtra);
      }
      return normalizeSourceForSave(candidate);
    }

    /** Render the right-hand source form, Extra Parameters box, and Test Source preview. */
    function renderDetail() {
      detailHost.innerHTML = "";
      extraText = computeExtraJson(draftCfg);

      const errBox = el("div", { className: "editor-error hidden" });
      const testHost = el("div");

      const idInput = el("input", {
        className: "editor-input",
        value: draftId,
        placeholder: "e.g., work_todos",
        onInput: (e) => {
          draftId = e.target.value;
        },
      });

      const typeSelect = el("select", { className: "editor-select" });
      const types = [...(cfg.schema?.source_types || Object.keys(SOURCE_FIELD_DEFS))];
      if (draftCfg.type && !types.includes(draftCfg.type)) types.push(draftCfg.type);
      types.forEach((t) => {
        typeSelect.appendChild(el("option", { value: t, textContent: t, selected: draftCfg.type === t }));
      });
      typeSelect.addEventListener("change", () => {
        const nextType = typeSelect.value;
        draftCfg = {
          type: nextType,
          interval: draftCfg.interval,
          watch: draftCfg.watch,
          record_history: draftCfg.record_history,
          history_limit: draftCfg.history_limit,
          stale_after: draftCfg.stale_after,
          transform: draftCfg.transform,
        };
        renderDetail();
      });

      detailHost.appendChild(errBox);
      detailHost.appendChild(el("div", { className: "editor-section-title", textContent: isCreatingNew ? "New Data Source" : `Source: ${activeId}` }));
      detailHost.appendChild(
        el("div", { className: "editor-form-grid" }, [
          el("div", { className: "editor-field" }, [
            el("label", { textContent: "Source ID" }),
            idInput,
          ]),
          el("div", { className: "editor-field" }, [
            el("label", { textContent: "Connector Type" }),
            typeSelect,
          ]),
        ])
      );

      // Type-specific fields
      const typeDefs = SOURCE_FIELD_DEFS[draftCfg.type] || [];
      if (typeDefs.length) {
        const typeGrid = el("div", { className: "editor-form-grid" });
        typeDefs.forEach((def) => {
          const val = draftCfg[def.key];
          let control;
          if (def.type === "checkbox") {
            const checked = val !== undefined ? Boolean(val) : Boolean(def.defaultVal);
            control = el("label", { className: "editor-checkbox-row" }, [
              el("input", {
                type: "checkbox",
                checked,
                onChange: (e) => {
                  draftCfg[def.key] = e.target.checked;
                },
              }),
              el("span", { textContent: def.label }),
            ]);
            typeGrid.appendChild(el("div", { className: "editor-field" }, [control]));
            return;
          }
          if (def.type === "select") {
            control = el("select", {
              className: "editor-select",
              onChange: (e) => {
                draftCfg[def.key] = e.target.value || undefined;
              },
            });
            (def.options || []).forEach((optVal) => {
              control.appendChild(
                el("option", {
                  value: optVal,
                  textContent: optVal || "(auto)",
                  selected: (val ?? "") === optVal,
                })
              );
            });
          } else if (def.type === "textarea") {
            control = el("textarea", {
              className: "editor-textarea",
              value: val ?? "",
              placeholder: def.placeholder || "",
              onInput: (e) => {
                draftCfg[def.key] = e.target.value;
              },
            });
          } else {
            control = el("input", {
              className: "editor-input",
              type: def.type === "number" ? "number" : "text",
              value: val ?? "",
              placeholder: def.placeholder || "",
              onInput: (e) => {
                if (def.type === "number") {
                  draftCfg[def.key] = e.target.value === "" ? undefined : Number(e.target.value);
                } else {
                  draftCfg[def.key] = e.target.value;
                }
              },
            });
          }
          typeGrid.appendChild(
            el("div", { className: `editor-field${def.full ? " full" : ""}` }, [
              el("label", { textContent: def.label }),
              control,
            ])
          );
        });
        detailHost.appendChild(typeGrid);
      }

      // Common schedule / caching / transform settings
      detailHost.appendChild(el("div", { className: "editor-section-title", textContent: "Schedule, Watch & History" }));
      detailHost.appendChild(
        el("div", { className: "editor-form-grid" }, [
          el("div", { className: "editor-field" }, [
            el("label", { textContent: "Refresh Interval" }),
            el("input", {
              className: "editor-input",
              value: draftCfg.interval ?? "",
              placeholder: "e.g., 30s, 5m, 1h (optional)",
              onInput: (e) => {
                draftCfg.interval = e.target.value;
              },
            }),
          ]),
          el("div", { className: "editor-field" }, [
            el("label", { textContent: "Stale After" }),
            el("input", {
              className: "editor-input",
              value: draftCfg.stale_after ?? "",
              placeholder: "Defaults to 2.5x interval",
              onInput: (e) => {
                draftCfg.stale_after = e.target.value;
              },
            }),
          ]),
          el("div", { className: "editor-field" }, [
            el("label", { className: "editor-checkbox-row" }, [
              el("input", {
                type: "checkbox",
                checked: Boolean(draftCfg.watch),
                onChange: (e) => {
                  draftCfg.watch = e.target.checked;
                },
              }),
              el("span", { textContent: "Watch local file/plugin for changes" }),
            ]),
          ]),
          el("div", { className: "editor-field" }, [
            el("label", { className: "editor-checkbox-row" }, [
              el("input", {
                type: "checkbox",
                checked: Boolean(draftCfg.record_history),
                onChange: (e) => {
                  draftCfg.record_history = e.target.checked;
                },
              }),
              el("span", { textContent: "Record SQLite history (record_history)" }),
            ]),
          ]),
          el("div", { className: "editor-field" }, [
            el("label", { textContent: "History Limit" }),
            el("input", {
              className: "editor-input",
              type: "number",
              min: "1",
              value: draftCfg.history_limit ?? 500,
              onInput: (e) => {
                draftCfg.history_limit = e.target.value === "" ? undefined : Number(e.target.value);
              },
            }),
          ]),
          el("div", { className: "editor-field" }, [
            el("label", { textContent: "Transform Plugin (optional)" }),
            el("input", {
              className: "editor-input",
              value: draftCfg.transform ?? "",
              placeholder: "plugins/file.py:transform_fn",
              onInput: (e) => {
                draftCfg.transform = e.target.value;
              },
            }),
          ]),
          el("div", { className: "editor-field full" }, [
            el("label", { textContent: "Extra Parameters (JSON object, optional)" }),
            el("textarea", {
              className: "editor-textarea",
              style: "min-height: 64px;",
              value: extraText,
              placeholder: '{"headers": {"Authorization": "Bearer ${API_TOKEN}"}}',
              onInput: (e) => {
                extraText = e.target.value;
              },
            }),
            el("div", {
              className: "editor-help",
              textContent: "Preserves advanced connector options such as headers, params, encrypt, or custom Python params.",
            }),
          ]),
        ])
      );

      // Action buttons for Test Source, Delete Source, Save Source
      const testBtn = el("button", {
        type: "button",
        className: "edit-btn",
        textContent: "▶ Test Source",
        onClick: async () => {
          errBox.classList.add("hidden");
          testHost.innerHTML = "";
          let candidate;
          try {
            candidate = buildCandidateSource();
          } catch (err) {
            errBox.textContent = err.message;
            errBox.classList.remove("hidden");
            return;
          }
          testBtn.disabled = true;
          testBtn.textContent = "Testing…";
          try {
            const res = await apiJson("/api/config/test-source", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ config: candidate }),
            });
            if (res.status === "ok") {
              const summaryParts = [`Shape: ${res.shape}`];
              if (res.row_count !== null && res.row_count !== undefined) {
                summaryParts.push(`Rows: ${res.row_count}`);
              }
              if (res.fields?.length) {
                summaryParts.push(`Fields: ${res.fields.join(", ")}`);
              }
              testHost.appendChild(
                el("div", { className: "editor-test-result ok" }, [
                  el("strong", { textContent: `✓ Connection succeeded (${summaryParts.join(" · ")})` }),
                  el("pre", {
                    className: "editor-test-preview",
                    textContent:
                      typeof res.preview === "string" ? res.preview : JSON.stringify(res.preview, null, 2),
                  }),
                ])
              );
            } else {
              testHost.appendChild(
                el("div", { className: "editor-test-result err", textContent: `✕ ${res.error || "Test failed"}` })
              );
            }
          } catch (err) {
            testHost.appendChild(
              el("div", { className: "editor-test-result err", textContent: `✕ ${err.message}` })
            );
          } finally {
            testBtn.disabled = false;
            testBtn.textContent = "▶ Test Source";
          }
        },
      });

      const deleteBtn = !isCreatingNew
        ? el("button", {
            type: "button",
            className: "edit-btn edit-btn-danger",
            textContent: "Delete Source",
            onClick: async () => {
              errBox.classList.add("hidden");
              const refs = findPanelsReferencingSource(tabsCopy, activeId);
              if (refs.length) {
                errBox.textContent = `Cannot delete '${activeId}' while referenced by: ${refs.join(", ")}. Reassign or remove those panels first.`;
                errBox.classList.remove("hidden");
                return;
              }
              if (!confirm(`Delete data source "${activeId}"?`)) return;
              const nextSources = cloneJson(sourcesCopy);
              delete nextSources[activeId];
              await saveEditorSections({ sources: nextSources }, `Deleted source "${activeId}"`);
              closeModal();
            },
          })
        : null;

      const saveSrcBtn = el("button", {
        type: "button",
        className: "edit-btn edit-btn-primary",
        textContent: isCreatingNew ? "Create Source" : "Save Source",
        onClick: async () => {
          errBox.classList.add("hidden");
          const nextId = draftId.trim();
          if (!/^[A-Za-z0-9_.-]+$/.test(nextId)) {
            errBox.textContent = "Source ID must contain only letters, numbers, underscores, dots, or hyphens.";
            errBox.classList.remove("hidden");
            return;
          }
          if ((isCreatingNew || nextId !== activeId) && sourcesCopy[nextId]) {
            errBox.textContent = `Source ID '${nextId}' already exists.`;
            errBox.classList.remove("hidden");
            return;
          }

          let candidate;
          try {
            candidate = buildCandidateSource();
          } catch (err) {
            errBox.textContent = err.message;
            errBox.classList.remove("hidden");
            return;
          }

          const nextSources = {};
          const nextTabs = cloneJson(tabsCopy);
          let renamed = false;

          if (isCreatingNew) {
            Object.assign(nextSources, sourcesCopy);
            nextSources[nextId] = candidate;
          } else {
            // Preserve source order while updating or renaming in place.
            Object.entries(sourcesCopy).forEach(([sid, scfg]) => {
              if (sid === activeId) {
                nextSources[nextId] = candidate;
                if (nextId !== activeId) renamed = true;
              } else {
                nextSources[sid] = scfg;
              }
            });
            if (renamed) {
              nextTabs.forEach((tab) => {
                (tab.panels || []).forEach((panel) => {
                  if (panel.source === activeId) panel.source = nextId;
                });
              });
            }
          }

          saveSrcBtn.disabled = true;
          try {
            await saveEditorSections(
              renamed ? { sources: nextSources, tabs: nextTabs } : { sources: nextSources },
              `Saved source "${nextId}"`
            );
            closeModal();
          } catch (err) {
            errBox.textContent = err.message || String(err);
            errBox.classList.remove("hidden");
          } finally {
            saveSrcBtn.disabled = false;
          }
        },
      });

      detailHost.appendChild(
        el("div", { className: "editor-field-row" }, [testBtn, deleteBtn, saveSrcBtn])
      );
      detailHost.appendChild(testHost);
    }

    renderSidebar();
    renderDetail();

    footerEl.appendChild(
      el("div", { className: "editor-modal-footer-actions" }, [
        el("button", { type: "button", className: "edit-btn", textContent: "Close", onClick: closeModal }),
      ])
    );
  }

  /** Open the Raw YAML escape-hatch modal with server-side validation before saving. */
  async function openRawYamlModal() {
    const cfg = await fetchEditorConfig();
    const shell = openModalShell(`Raw YAML Editor — ${cfg.config_path || "dashboard.yaml"}`, { wide: true });
    if (!shell) return;
    const { bodyEl, footerEl } = shell;

    const errBox = el("div", { className: "editor-error hidden" });
    const textarea = el("textarea", {
      className: "editor-textarea raw-yaml-textarea",
      spellcheck: "false",
    });
    textarea.value = cfg.raw_yaml || "";
    textarea.addEventListener("keydown", (e) => {
      if (e.key === "Tab") {
        e.preventDefault();
        const start = textarea.selectionStart;
        const end = textarea.selectionEnd;
        textarea.value = `${textarea.value.slice(0, start)}  ${textarea.value.slice(end)}`;
        textarea.selectionStart = textarea.selectionEnd = start + 2;
      }
    });

    bodyEl.appendChild(
      el("div", {
        className: "editor-help",
        textContent:
          "Edit dashboard.yaml directly. Dazzle validates syntax, ${ENV_VAR} expansion, and panel source references before touching disk.",
      })
    );
    bodyEl.appendChild(errBox);
    bodyEl.appendChild(textarea);

    const saveBtn = el("button", {
      type: "button",
      className: "edit-btn edit-btn-primary",
      textContent: "Validate & Save YAML",
      onClick: async () => {
        errBox.classList.add("hidden");
        saveBtn.disabled = true;
        try {
          await saveRawYaml(textarea.value);
          closeModal();
        } catch (err) {
          errBox.textContent = err.message || String(err);
          errBox.classList.remove("hidden");
        } finally {
          saveBtn.disabled = false;
        }
      },
    });

    footerEl.appendChild(
      el("div", { className: "editor-modal-footer-actions" }, [
        el("button", { type: "button", className: "edit-btn", textContent: "Cancel", onClick: closeModal }),
        saveBtn,
      ])
    );
  }

  /** Render or hide the top Edit Mode toolbar for managing tabs, grids, panels, and sources. */
  function renderEditBar(editBarEl, snapshot, activeTabIdx) {
    if (!editBarEl) return;
    if (!editorState.editMode) {
      editBarEl.classList.add("hidden");
      editBarEl.innerHTML = "";
      return;
    }

    const tabs = editorState.config?.tabs || snapshot?.tabs || [];
    const activeTab = tabs[activeTabIdx];
    editBarEl.classList.remove("hidden");
    editBarEl.innerHTML = "";

    const tabControls = el("div", { className: "edit-bar-group" });
    if (activeTab) {
      const nameInput = el("input", {
        className: "edit-bar-input",
        value: activeTab.name || "",
        title: "Rename active tab",
        onKeydown: (e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            nameInput.blur();
          }
        },
        onBlur: async () => {
          const nextName = nameInput.value.trim();
          if (!nextName || nextName === activeTab.name) {
            nameInput.value = activeTab.name || "";
            return;
          }
          const cfg = await ensureEditorConfig();
          const nextTabs = cloneJson(cfg.tabs || []);
          if (nextTabs[activeTabIdx]) {
            nextTabs[activeTabIdx].name = nextName;
            await saveEditorSections({ tabs: nextTabs }, `Renamed tab to "${nextName}"`);
          }
        },
      });

      const rowsSel = el("select", {
        className: "edit-bar-select",
        title: "Grid rows",
        onChange: async (e) => {
          const cfg = await ensureEditorConfig();
          const nextTabs = cloneJson(cfg.tabs || []);
          nextTabs[activeTabIdx].grid = nextTabs[activeTabIdx].grid || { rows: 2, cols: 2 };
          nextTabs[activeTabIdx].grid.rows = Number(e.target.value);
          await saveEditorSections({ tabs: nextTabs }, "Updated grid rows");
        },
      });
      const colsSel = el("select", {
        className: "edit-bar-select",
        title: "Grid columns",
        onChange: async (e) => {
          const cfg = await ensureEditorConfig();
          const nextTabs = cloneJson(cfg.tabs || []);
          nextTabs[activeTabIdx].grid = nextTabs[activeTabIdx].grid || { rows: 2, cols: 2 };
          nextTabs[activeTabIdx].grid.cols = Number(e.target.value);
          await saveEditorSections({ tabs: nextTabs }, "Updated grid columns");
        },
      });
      [1, 2, 3, 4, 5, 6].forEach((n) => {
        rowsSel.appendChild(
          el("option", { value: String(n), textContent: `${n}R`, selected: (activeTab.grid?.rows || 2) === n })
        );
        colsSel.appendChild(
          el("option", { value: String(n), textContent: `${n}C`, selected: (activeTab.grid?.cols || 2) === n })
        );
      });

      const moveLeftBtn = el("button", {
        type: "button",
        className: "edit-btn",
        textContent: "◀",
        title: "Move tab left",
        disabled: activeTabIdx <= 0,
        onClick: async () => {
          const cfg = await ensureEditorConfig();
          const nextTabs = cloneJson(cfg.tabs || []);
          const [moved] = nextTabs.splice(activeTabIdx, 1);
          nextTabs.splice(activeTabIdx - 1, 0, moved);
          editorState.callbacks?.setActiveTab?.(activeTabIdx - 1);
          await saveEditorSections({ tabs: nextTabs }, "Moved tab left");
        },
      });

      const moveRightBtn = el("button", {
        type: "button",
        className: "edit-btn",
        textContent: "▶",
        title: "Move tab right",
        disabled: activeTabIdx >= tabs.length - 1,
        onClick: async () => {
          const cfg = await ensureEditorConfig();
          const nextTabs = cloneJson(cfg.tabs || []);
          const [moved] = nextTabs.splice(activeTabIdx, 1);
          nextTabs.splice(activeTabIdx + 1, 0, moved);
          editorState.callbacks?.setActiveTab?.(activeTabIdx + 1);
          await saveEditorSections({ tabs: nextTabs }, "Moved tab right");
        },
      });

      const delTabBtn = el("button", {
        type: "button",
        className: "edit-btn edit-btn-danger",
        textContent: "Delete Tab",
        disabled: tabs.length <= 1,
        onClick: async () => {
          const panelCount = activeTab.panels?.length || 0;
          if (panelCount > 0 && !confirm(`Delete tab "${activeTab.name}" and its ${panelCount} panel(s)?`)) {
            return;
          }
          const cfg = await ensureEditorConfig();
          const nextTabs = cloneJson(cfg.tabs || []);
          nextTabs.splice(activeTabIdx, 1);
          editorState.callbacks?.setActiveTab?.(Math.max(0, activeTabIdx - 1));
          await saveEditorSections({ tabs: nextTabs }, `Deleted tab "${activeTab.name}"`);
        },
      });

      tabControls.append(
        el("span", { className: "edit-bar-label", textContent: "Tab:" }),
        nameInput,
        el("span", { className: "edit-bar-label", textContent: "Grid:" }),
        rowsSel,
        el("span", { textContent: "×" }),
        colsSel,
        moveLeftBtn,
        moveRightBtn,
        delTabBtn
      );
    }

    const addTabBtn = el("button", {
      type: "button",
      className: "edit-btn",
      textContent: "+ Tab",
      onClick: async () => {
        const name = prompt("New tab name:", `Tab ${tabs.length + 1}`);
        if (!name || !name.trim()) return;
        const cfg = await ensureEditorConfig();
        const nextTabs = cloneJson(cfg.tabs || []);
        nextTabs.push({ name: name.trim(), grid: { rows: 2, cols: 2 }, panels: [] });
        editorState.callbacks?.setActiveTab?.(nextTabs.length - 1);
        await saveEditorSections({ tabs: nextTabs }, `Added tab "${name.trim()}"`);
      },
    });
    tabControls.appendChild(addTabBtn);

    const THEME_LABELS = {
      paper: "Paper (Light)",
      crimson_teal: "Crimson & Teal (Red / Teal)",
      crimson_cobalt: "Crimson & Cobalt (Red / Blue)",
      cobalt_amber: "Cobalt & Amber (Blue / Orange)",
      emerald_rose: "Emerald & Rose (Green / Rose)",
      midnight: "Midnight (Dark)",
    };
    const availableThemes = editorState.config?.schema?.themes || [
      "paper",
      "crimson_teal",
      "crimson_cobalt",
      "cobalt_amber",
      "emerald_rose",
      "midnight",
    ];
    const currentTheme = editorState.config?.server?.theme || snapshot?.theme || "midnight";
    const themeSel = el("select", {
      className: "edit-bar-select",
      title: "Dashboard color theme (saved to server.theme in dashboard.yaml)",
      onChange: async (e) => {
        const nextTheme = e.target.value;
        const cfg = await ensureEditorConfig();
        const nextServer = cloneJson(cfg.server || {});
        nextServer.theme = nextTheme;
        await saveEditorSections({ server: nextServer }, `Switched theme to "${nextTheme}"`);
      },
    });
    availableThemes.forEach((name) => {
      themeSel.appendChild(
        el("option", {
          value: name,
          textContent: THEME_LABELS[name] || name,
          selected: currentTheme === name,
        })
      );
    });

    const globalActions = el("div", { className: "edit-bar-group" }, [
      el("span", { className: "edit-bar-label", textContent: "Theme:" }),
      themeSel,
      el("button", {
        type: "button",
        className: "edit-btn edit-btn-primary",
        textContent: "+ Add Panel",
        onClick: () => openPanelModal(activeTabIdx, null),
      }),
      el("button", {
        type: "button",
        className: "edit-btn",
        textContent: "Data Sources",
        onClick: () => openSourcesModal(null),
      }),
      el("button", {
        type: "button",
        className: "edit-btn",
        textContent: "Raw YAML",
        onClick: () => openRawYamlModal(),
      }),
    ]);

    editBarEl.append(tabControls, globalActions);
  }

  /** Decorate a grid panel card with drag-and-drop rearranging and quick edit actions. */
  function decoratePanel(card, headerMeta, tabIndex, panelIndex, _panel, tab) {
    if (!editorState.editMode) return;

    card.classList.add("edit-mode");
    card.draggable = true;
    card.dataset.panelIndex = String(panelIndex);

    const header = card.querySelector(".panel-header");
    if (header) {
      header.insertBefore(
        el("span", { className: "panel-drag-handle", textContent: "⋮⋮", title: "Drag to reorder" }),
        header.firstChild
      );
    }

    const totalPanels = tab?.panels?.length || 0;
    const actions = el("div", { className: "panel-edit-actions" }, [
      el("button", {
        type: "button",
        className: "panel-edit-btn",
        textContent: "←",
        title: "Move earlier",
        disabled: panelIndex <= 0,
        onClick: (e) => {
          e.stopPropagation();
          movePanel(tabIndex, panelIndex, panelIndex - 1);
        },
      }),
      el("button", {
        type: "button",
        className: "panel-edit-btn",
        textContent: "→",
        title: "Move later",
        disabled: panelIndex >= totalPanels - 1,
        onClick: (e) => {
          e.stopPropagation();
          movePanel(tabIndex, panelIndex, panelIndex + 1);
        },
      }),
      el("button", {
        type: "button",
        className: "panel-edit-btn",
        textContent: "✎",
        title: "Edit panel settings",
        onClick: (e) => {
          e.stopPropagation();
          openPanelModal(tabIndex, panelIndex);
        },
      }),
      el("button", {
        type: "button",
        className: "panel-edit-btn",
        textContent: "⧉",
        title: "Duplicate panel",
        onClick: (e) => {
          e.stopPropagation();
          duplicatePanel(tabIndex, panelIndex);
        },
      }),
      el("button", {
        type: "button",
        className: "panel-edit-btn danger",
        textContent: "✕",
        title: "Delete panel",
        onClick: (e) => {
          e.stopPropagation();
          deletePanel(tabIndex, panelIndex);
        },
      }),
    ]);
    headerMeta.appendChild(actions);

    card.addEventListener("dragstart", (e) => {
      editorState.dragging = true;
      editorState.dragFromIndex = panelIndex;
      card.classList.add("dragging");
      if (e.dataTransfer) {
        e.dataTransfer.effectAllowed = "move";
        e.dataTransfer.setData("text/plain", String(panelIndex));
      }
    });

    card.addEventListener("dragover", (e) => {
      if (!editorState.dragging || editorState.dragFromIndex === panelIndex) return;
      e.preventDefault();
      card.classList.add("drag-over");
    });

    card.addEventListener("dragleave", () => {
      card.classList.remove("drag-over");
    });

    card.addEventListener("drop", async (e) => {
      e.preventDefault();
      card.classList.remove("drag-over");
      const fromIdx = editorState.dragFromIndex;
      editorState.dragFromIndex = null;
      if (fromIdx !== null && fromIdx !== panelIndex) {
        await movePanel(tabIndex, fromIdx, panelIndex);
      }
    });

    card.addEventListener("dragend", () => {
      card.classList.remove("dragging");
      document.querySelectorAll(".panel.drag-over").forEach((elNode) => elNode.classList.remove("drag-over"));
      editorState.dragging = false;
      editorState.dragFromIndex = null;
      if (editorState.pendingRender) {
        editorState.pendingRender = false;
        editorState.callbacks?.requestRender?.();
      }
    });
  }

  /** Append a dashed `+ Add Panel` slot card when the active grid has unused capacity. */
  function appendAddPanelSlot(gridEl, tabIndex, tab) {
    if (!editorState.editMode || !tab) return;
    const rows = tab.grid?.rows || 2;
    const cols = tab.grid?.cols || 2;
    const totalCells = rows * cols;
    const usedCells = (tab.panels || []).reduce(
      (sum, p) => sum + (Number(p.col_span) || 1) * (Number(p.row_span) || 1),
      0
    );
    if (usedCells >= totalCells) return;

    const slot = el(
      "button",
      {
        type: "button",
        className: "panel-add-slot",
        onClick: () => openPanelModal(tabIndex, null),
      },
      [
        el("span", { textContent: "+ Add Panel" }),
        el("span", { className: "panel-add-slot-sub", textContent: `${totalCells - usedCells} open grid slot(s)` }),
      ]
    );
    gridEl.appendChild(slot);
  }

  /** Toggle Edit Mode on/off, loading the unexpanded config when entering Edit Mode. */
  async function toggleEditMode() {
    editorState.editMode = !editorState.editMode;
    const btn = editorState.callbacks?.editButton;
    if (btn) {
      btn.classList.toggle("active-edit", editorState.editMode);
      btn.textContent = editorState.editMode ? "✓ Done" : "✎ Edit";
    }
    if (editorState.editMode) {
      try {
        await fetchEditorConfig();
      } catch (err) {
        showToast(`Failed to load editor config: ${err.message}`, true);
        editorState.editMode = false;
        if (btn) {
          btn.classList.remove("active-edit");
          btn.textContent = "✎ Edit";
        }
        return;
      }
    } else {
      closeModal();
    }
    editorState.callbacks?.requestRender?.();
  }

  /** Initialize the Visual Editor module with host dashboard state callbacks. */
  function init(callbacks) {
    editorState.callbacks = callbacks;
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        closeModal();
      }
    });
  }

  window.DazzleEditor = {
    init,
    toggleEditMode,
    isEditMode: () => editorState.editMode,
    isDragging: () => editorState.dragging,
    markPendingRender: () => {
      editorState.pendingRender = true;
    },
    renderEditBar,
    decoratePanel,
    appendAddPanelSlot,
  };
})();
