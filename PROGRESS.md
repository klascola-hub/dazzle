# Dazzle — Project Progress & Handoff

> **How to resume in a future session:** Point the agent to this file (e.g., *"Read `PROGRESS.md` and let's pick up where we left off"*). All design decisions, completed work, and next milestones are recorded below.

---

## 1. Agreed Design Decisions & Constraints

- **Target machines:** Separate local instances on **Linux/Chromebook (home)** and **Windows (work, Python 3.13)** — no Docker or admin rights required.
- **Memory budget:** `< 1 GB` running footprint (~98 MB RSS including Plotly, zero extra heavy SDKs added in Phase 2).
- **Code philosophy:** Flat, readable Python backend (no 3+ layer enterprise abstractions); charts must be human-editable in ~5 lines of YAML or ~15 lines of Python Plotly (no TypeScript/Node.js build step).
- **Stack:** Python 3.13 + FastAPI + SQLite + Plotly + PyYAML/Pydantic + Watchdog + httpx + minimal zero-build HTML/CSS/JS frontend (with offline-bundled `plotly.min.js`).
- **Layout:** Viewport-locked (no page scrolling), configurable grid (default 2×2), multiple tabs when more panels are needed.
- **Configuration lifecycle:** Config-as-code first (`dashboard.yaml` + drop-in `plugins/*.py`, hot-reloaded on save), designed so Phase 3 can layer a visual editor writing back to the same YAML schema.
- **Architecture:** Decoupled typed pipeline (`Source → SQLite Cache/History → Optional Python Transform → Visualization`), supporting multiple panels per source and bidirectional write-back actions (e.g., To-Dos).
- **Offline / VPN resilience:** Always serve cached data from SQLite with a subtle **Stale / Cached** badge when a source fails (e.g., off corporate VPN).
- **Network security:** Private localhost (`127.0.0.1`) by default with no login on work laptop; opt-in home-network hosting flag (`network_access: true`) + `.env` `DAZZLE_PASSWORD` session auth.
- **To-Do & Project workflows:**
  - Work To-Dos: Local Markdown file synced via OneDrive (offline-safe, two-way editable, UTF-8 BOM & CRLF safe).
  - Personal To-Dos: Bidirectional Google Tasks (`google_tasks`) using the shared interactive checklist UI.
  - Monitored Projects: Structured `.md` / text files (with YAML frontmatter & collapsible `##` sections) or Google Docs (`google_doc`).

---

## 2. Completed — Phase 1 (Core Engine & First Working Dashboard)

Status: **Complete & verified**

- [x] Project packaging & dependencies (`pyproject.toml`, `.gitignore`, `.venv` with Python 3.13)
- [x] Core data shapes & models (`dazzle/models.py`)
- [x] YAML config loader, `${ENV_VAR}` expansion, Pydantic validation (`dazzle/config.py`)
- [x] SQLite latest-snapshot cache, offline/stale fallback, and opt-in `record_history` (`dazzle/store.py`)
- [x] Background scheduler, `watchdog` file watcher (config + watched files + plugins), transform runner, and WebSocket broadcaster (`dazzle/engine.py`)
- [x] Human-editable Plotly chart builder for YAML specs and Python chart plugins (`dazzle/charts.py`)
- [x] Built-in Phase 1 data sources (`dazzle/sources/`): `todo_markdown`, `markdown_file`, `file`, `sql`, `http_json`/`http`, `rss`, `shell`, `python`
- [x] FastAPI server, REST endpoints, WebSocket `/ws`, offline `/vendor/plotly.min.js`, and `dazzle` CLI (`dazzle/app.py`)
- [x] Viewport-locked tabbed grid UI supporting all 6 Phase 1 visuals (`dazzle/static/`)
- [x] Starter `dashboard.yaml`, sample data (`sample_data/`), example Python plugins (`plugins/example_chart.py`), `README.md`, and test suite (`tests/test_dazzle.py`)

---

## 3. Completed — Phase 2 (Windows Polish, AI Agent Panel, Google Connectors & Home Hosting)

Status: **Complete & verified** (`14/14` tests passing via `.venv/bin/pytest -v`)

- [x] **Windows Hardening & Launchers:**
  - `start_dazzle.bat` (one-click `.venv` bootstrap + launch) and `scripts/setup_windows.ps1` (PowerShell setup + optional Desktop shortcut, no admin rights required)
  - UTF-8 BOM (`utf-8-sig`) tolerance across `dashboard.yaml`, `TODO.md`, Markdown, JSON, and text sources + CRLF preservation in `todo_markdown` writes
  - `PermissionError` backoff retries in `dazzle/engine.py` for transient OneDrive/Excel/Notepad locks on Windows
  - Drive-letter-safe `path/to/file.py:func` parsing (`split_python_spec`), case-normalized watcher debounce keys, and ready-checked `--open` browser launch
  - Cross-platform test suite (`tests/test_dazzle.py`) runnable natively on both Linux and Windows
- [x] **Multi-Provider AI Agent Panel (`agy` & OpenAI `codex`)** (`visual: { type: agent }`, `dazzle/agent.py`):
  - Launch & steer sessions in a chosen working directory using either **Antigravity (`agy`)** (`--print --output-format stream-json`) or **OpenAI Codex CLI (`codex`)** (`codex exec --json` / `codex exec resume <thread_id> --json`) with live NDJSON streaming, collapsible tool/shell cards, stop controls, and follow-up turns
  - Provider selector auto-detects installed CLIs (`agy`, `codex`, including Windows `codex.cmd` shims) and supports `default_provider: auto | agy | codex` in `dashboard.yaml`
  - Local terminal session discovery across Antigravity `ConversationService`, `~/.gemini/antigravity/brain/*/transcript.jsonl`, and `~/.codex/sessions/**/*.jsonl`, with attention badges when waiting for input and one-click resume
  - Graceful degradation on work machines without either CLI installed
- [x] **Google Workspace Connector** (`dazzle/sources/google.py`):
  - Zero-extra-dependency OAuth 2.0 (PKCE + loopback) setup helper (`dazzle --google-auth --client-secret client_secret.json`) with local token storage (`.dazzle/google_token.json`) and automatic refresh
  - Bidirectional `google_tasks` source (add with `@YYYY-MM-DD` due dates, toggle, edit, delete) sharing the interactive checklist UI
  - Read sources for `google_sheet` (tabular, URL or ID), `google_doc` (collapsible Markdown sections), and `google_drive` (searchable table with clickable links)
- [x] **Optional Home-Network Hosting Mode** (`dazzle/auth.py` + `dazzle/app.py`):
  - When `server.network_access: true`, binds `0.0.0.0` and requires `DAZZLE_PASSWORD` in `.env` (or `server.password`), refusing unauthenticated startup
  - Protects UI (`/login`), REST API (`401`), and WebSocket (`/ws` code `4401`) with HMAC-signed `HttpOnly` session cookies and a topbar `Lock` sign-out button

- [x] **Post-Phase-2 Polish & User Feedback Updates:**
  - Added full user-facing Source & Panel Setup Guide (`docs/SOURCES.md`) covering all 12 data sources, SQL Server/ODBC, and all 8 visual panel types
  - Added To-Do completion date stamping (`done:YYYY-MM-DD`, matching `due:YYYY-MM-DD`) and configurable same-day completion aging (`completed_retention_days: 0`) across `todo_markdown` and `google_tasks`
  - Added SQL Server & ODBC connection support in `dazzle/sources/sql.py` (raw ODBC connection strings, named DSNs, structured SQL Server fields, and `mssql` optional `pyodbc` extra)
  - Added compact read-only AI progress monitor (`visual: { type: agent_monitor }`) and placed it in Frame 4 of Tab 1 (`Overview`) in `dashboard.yaml`
  - Added 100% docstring coverage across `dazzle/` & `plugins/`, JSDoc comments in `dazzle/static/app.js`, and persisted coding/doc guidelines in `AGENTS.md` (workspace + global)

### Quick Commands
```bash
# Linux / macOS
.venv/bin/dazzle --config dashboard.yaml --open
.venv/bin/pytest -v

# Windows
start_dazzle.bat
.venv\Scripts\pytest -v

# One-time Google OAuth setup
.venv/bin/dazzle --google-auth --client-secret path/to/client_secret.json
```

---

## 4. Completed — Phase 3 (Hybrid Visual Editor)

Status: **Implemented & verified via automated suite** (`21/21` tests passing via `.venv/bin/pytest -v`; awaiting manual browser walkthrough on Windows & Linux)

- [x] **Comment- & Secret-Preserving Round-Trip YAML Engine (`dazzle/yaml_editor.py`):**
  - Line-level block-scalar-aware patcher (`update_dashboard_yaml`) preserving file headers, inline comments, commented-out examples, untouched sections, `${ENV_VAR}` placeholders, compact `grid: { rows, cols }` & inline list formatting, and `|` literal multiline strings
  - UTF-8 BOM (`utf-8-sig`) and `CRLF` / `LF` preservation with atomic temp-file writes and `PermissionError` backoff retries
  - Full pre-save YAML, Pydantic, duration, and connector validation (`validate_raw_yaml`) plus automatic source field/column discovery (`extract_source_fields`)
- [x] **Editor REST API & Smart Reload (`dazzle/app.py`, `dazzle/engine.py`):**
  - `GET /api/config/editor`, `PUT /api/config/editor`, `PUT /api/config/raw`, and `POST /api/config/test-source` (automatically protected by LAN session auth when `network_access: true`)
  - Watcher echo suppression and smart reload skipping redundant immediate re-fetches for unchanged cached sources
- [x] **In-Browser Hybrid Visual Editor (`dazzle/static/editor.js`, `dazzle/static/editor.css`):**
  - **✎ Edit** mode toggle & viewport-locked Edit Toolbar (tab rename, `Rows × Cols` grid sizing, tab reorder/add/delete, `+ Add Panel`, `Data Sources`, `Raw YAML`)
  - Direct on-grid panel rearranging (drag-and-drop + `←`/`→` buttons), duplicate (`⧉`), delete (`✕`), and empty-slot `+ Add Panel` cards
  - Panel & Visual Settings modal covering all 8 visual types with live field/column autocomplete chips from SQLite cache
  - Two-pane Data Sources Manager covering all 12 source types, Extra JSON parameters preservation, safe rename/delete checks, and **▶ Test Source** live preview
  - Raw YAML escape-hatch modal with server-side validation before disk writes
- [ ] Real-world browser walkthrough & feedback polish on Windows (work) and Linux (home)
