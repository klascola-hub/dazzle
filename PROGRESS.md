# Dazzle — Project Progress & Handoff

> **How to resume in a future session:** Point the agent to this file (e.g., *"Read `PROGRESS.md` and let's pick up where we left off"*). All design decisions, completed work, and next milestones are recorded below.

---

## 1. Agreed Design Decisions & Constraints

- **Target machines:** Separate local instances on **Linux/Chromebook (home)** and **Windows (work)** — no Docker or admin rights required.
- **Memory budget:** `< 1 GB` running footprint (currently ~98 MB RSS including Plotly).
- **Code philosophy:** Flat, readable Python backend (no 3+ layer enterprise abstractions); charts must be human-editable in ~5 lines of YAML or ~15 lines of Python Plotly (no TypeScript/Node.js build step).
- **Stack:** Python 3.13 + FastAPI + SQLite + Plotly + PyYAML/Pydantic + Watchdog + minimal zero-build HTML/CSS/JS frontend (with offline-bundled `plotly.min.js`).
- **Layout:** Viewport-locked (no page scrolling), configurable grid (default 2×2), multiple tabs when more panels are needed.
- **Configuration lifecycle:** Config-as-code first (`dashboard.yaml` + drop-in `plugins/*.py`, hot-reloaded on save), designed so Phase 3 can layer a visual editor writing back to the same YAML schema.
- **Architecture:** Decoupled typed pipeline (`Source → SQLite Cache/History → Optional Python Transform → Visualization`), supporting multiple panels per source and bidirectional write-back actions (e.g., To-Dos).
- **Offline / VPN resilience:** Always serve cached data from SQLite with a subtle **Stale / Cached** badge when a source fails (e.g., off corporate VPN).
- **Network security:** Private localhost (`127.0.0.1`) by default with no login on work laptop; opt-in home-network hosting flag (`network_access: true`) + simple `.env` password planned for Phase 2.
- **To-Do & Project workflows:**
  - Work To-Dos: Local Markdown file synced via OneDrive (offline-safe, two-way editable).
  - Personal To-Dos: Google Tasks (Phase 2).
  - Monitored Projects: Structured `.md` / text files (with YAML frontmatter & collapsible `##` sections) updatable by the user or an AI from emails/verbal updates.

---

## 2. Completed — Phase 1 (Core Engine & First Working Dashboard)

Status: **Complete & verified** (`9/9` tests passing via `.venv/bin/pytest`, ~98 MB RSS).

- [x] Project packaging & dependencies (`pyproject.toml`, `.gitignore`, `.venv` with Python 3.13)
- [x] Core data shapes & models (`dazzle/models.py`)
- [x] YAML config loader, `${ENV_VAR}` expansion, Pydantic validation (`dazzle/config.py`)
- [x] SQLite latest-snapshot cache, offline/stale fallback, and opt-in `record_history` (`dazzle/store.py`)
- [x] Background scheduler, `watchdog` file watcher (config + watched files + plugins), transform runner, and WebSocket broadcaster (`dazzle/engine.py`)
- [x] Human-editable Plotly chart builder for YAML specs and Python chart plugins (`dazzle/charts.py`)
- [x] Built-in Phase 1 data sources (`dazzle/sources/`):
  - `todo_markdown` (`todo_md.py`) — bidirectional add/toggle/edit/delete preserving prose
  - `markdown_file` & `file` (`file.py`) — single/folder `.md` with frontmatter + CSV, JSON, Excel `.xlsx`, plain text
  - `sql` (`sql.py`) — SQLite, PostgreSQL, MySQL via SQLAlchemy
  - `http_json` / `http` & `rss` (`http.py`) — REST JSON (`json_path`) and RSS 2.0 / Atom feeds
  - `shell` & `python` (`script.py`) — command execution and drop-in Python plugin loader
- [x] FastAPI server, REST endpoints, WebSocket `/ws`, offline `/vendor/plotly.min.js`, and `dazzle` CLI (`dazzle/app.py`)
- [x] Viewport-locked tabbed grid UI supporting all 6 visuals (`dazzle/static/`): Plotly charts, KPI cards + sparklines + thresholds, filterable/sortable tables, interactive checklists, collapsible Markdown project cards, custom HTML/iframes
- [x] Starter `dashboard.yaml`, sample data (`sample_data/`), example Python plugins (`plugins/example_chart.py`), `README.md`, and test suite (`tests/test_dazzle.py`)

### Quick Commands
```bash
# Run the dashboard
.venv/bin/dazzle --config dashboard.yaml --open

# Run automated tests
.venv/bin/pytest -v
```

---

## 3. Up Next — Phase 2 (AI Agent Workspace, Google Integrations & Home Hosting)

- [ ] **User feedback / polish from trying Phase 1** (adjust layout, styling, or starter config based on real use)
- [ ] **`agy` AI Agent Panel** (`visual: { type: agent }`):
  - Launch & steer new `agy` coding sessions in a chosen project directory with live streaming output, tool calls, and interactive follow-ups/approvals (via Antigravity Python SDK / `agy` CLI)
  - Status list of existing terminal `agy` sessions (via local `ConversationService` / transcripts), with attention badge when waiting for input
  - Graceful degradation on work machines without `agy` installed
- [ ] **Google Workspace Connector**:
  - Shared OAuth setup helper & local token storage
  - Bidirectional `google_tasks` source (personal To-Dos using the same interactive checklist widget)
  - `google_doc` / `google_sheet` / `google_drive` read sources
- [ ] **Optional Home-Network Hosting Mode**:
  - When `server.network_access: true`, bind `0.0.0.0` and enforce simple password login via `DAZZLE_PASSWORD` in `.env`

---

## 4. Future — Phase 3 (Hybrid Visual Editor)

- [ ] In-browser UI for rearranging grid panels, adding/editing sources, and tweaking chart/visual settings
- [ ] Clean round-trip serialization writing edits back to `dashboard.yaml` (preserving readability)
