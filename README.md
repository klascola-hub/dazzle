# Dazzle

A lightweight, reconfigurable personal dashboard powered by **Python**, **YAML**, and **Plotly** — works natively on **Linux/Chromebook** and **Windows** (Python 3.11+, no Docker, Node.js, or admin rights required).

- **Config-as-code first**: Define tabs, viewport-locked grids, data sources, schedules, and charts in `dashboard.yaml` (hot-reloaded on save).
- **Decoupled pipeline**: `Data Source → SQLite Cache/History → Optional Python Transform → Visualization`. One source can power multiple panels.
- **Offline & VPN friendly**: Latest data is always cached locally in SQLite; if a database or API is unreachable, Dazzle keeps displaying cached data with a subtle **Stale / Cached** badge.
- **Human-editable charts**: Standard charts take ~5 lines of YAML; custom charts take ~15 lines of standard Python Plotly.
- **Built-in Phase 2 capabilities**: Interactive AI Agent panel supporting both **Antigravity (`agy`)** and **OpenAI Codex CLI (`codex`)** (with graceful degradation when neither is installed), Google Workspace & Tasks connectors, and opt-in home-network hosting with password login.

## Quick Start

### Windows (Python 3.11+ / 3.13, no admin rights needed)

**Option A — One-click launcher:**
Double-click `start_dazzle.bat` (creates `.venv`, installs dependencies on first run, and opens `http://127.0.0.1:8000`).

**Option B — PowerShell setup (optional Desktop shortcut):**
```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1 -CreateShortcut
.venv\Scripts\dazzle --config dashboard.yaml --open
```

### Linux / macOS

```bash
uv pip install -e ".[dev]"
.venv/bin/dazzle --config dashboard.yaml --open
```

Then open `http://127.0.0.1:8000` in your browser.

## Google Workspace & Google Tasks Setup

1. Create an OAuth 2.0 **Desktop App** client in Google Cloud Console (enable Tasks, Docs, Sheets, and Drive APIs) and download `client_secret.json`.
2. Run the one-time OAuth setup helper (saves tokens locally to `.dazzle/google_token.json`, automatically refreshed on expiry):
   ```bash
   # Linux / macOS
   .venv/bin/dazzle --google-auth --client-secret path/to/client_secret.json

   # Windows
   .venv\Scripts\dazzle --google-auth --client-secret path\to\client_secret.json
   ```
3. Uncomment the `google_tasks`, `google_sheet`, `google_doc`, or `google_drive` examples in `dashboard.yaml`.

## Home-Network Hosting Mode (Optional)

By default, Dazzle binds privately to `127.0.0.1` with no login required (ideal for a work laptop). To access Dazzle from other devices on your home LAN:

1. Create a `.env` file next to `dashboard.yaml`:
   ```env
   DAZZLE_PASSWORD=choose-a-strong-password
   ```
2. Set `network_access: true` under `server:` in `dashboard.yaml`.
3. Restart Dazzle — it binds `0.0.0.0` and protects all routes and WebSockets with an `HttpOnly` signed session cookie and `/login` screen.

## Built-in Data Sources & Visuals

> **Full Setup Guide:** See **[docs/SOURCES.md](docs/SOURCES.md)** for step-by-step setup instructions, prerequisites, all supported YAML parameters, SQL Server / ODBC examples, and visual panel options.

| Source `type` | Purpose |
| :--- | :--- |
| `todo_markdown` | Bidirectional Markdown checklist (auto-stamps `done:YYYY-MM-DD` and hides completed tasks after the day completed) |
| `google_tasks` | Bidirectional Google Tasks checklist (add, toggle, edit, delete, with same-day completion aging) |
| `google_sheet` | Read a Google Sheet range into tabular data for charts, KPIs, or tables |
| `google_doc` | Read a Google Doc into collapsible Markdown project cards |
| `google_drive` | List/search recent or folder-scoped Google Drive files with clickable links |
| `markdown_file` | Single `.md` file or folder of project `.md` files with YAML frontmatter |
| `file` | Local or shared-drive CSV, JSON, Excel (`.xlsx`), Markdown, or text |
| `sql` | SQLite, **SQL Server / ODBC** (connection string, DSN, or structured fields), PostgreSQL, or MySQL queries |
| `http_json` / `http` | REST/JSON APIs with optional `json_path` extraction |
| `rss` | RSS 2.0 and Atom news feeds |
| `shell` | Any shell command (auto-parses JSON or renders text/HTML) |
| `python` | Drop-in Python function (`module: plugins/my_source.py:fetch`) |

Visual panel types: `chart`, `kpi`, `table`, `checklist`, `markdown_card`, `html`, `agent` (full interactive Antigravity `agy` & OpenAI `codex` workspace), and `agent_monitor` (compact read-only live progress monitor for Overview frames).

## Project Layout

```text
dazzle/
├── dashboard.yaml           # Declarative dashboard layout & sources
├── docs/
│   └── SOURCES.md           # Full user setup guide for every data source & visual panel
├── start_dazzle.bat         # Windows one-click setup & launch script
├── scripts/
│   └── setup_windows.ps1    # Windows PowerShell setup & shortcut script
├── plugins/                 # Drop-in Python sources, transforms, & custom Plotly charts
├── sample_data/             # Starter Markdown To-Do, project status cards, and CSV data
├── dazzle/
│   ├── app.py               # FastAPI server, auth middleware, agent API, WebSocket push, & CLI
│   ├── auth.py              # Optional password login & HMAC-signed HttpOnly session cookies
│   ├── agent.py             # Multi-provider CLI agent manager (`agy` & `codex`), streamer, & session monitor
│   ├── config.py            # YAML loader, ${ENV_VAR} expansion, & Pydantic schema
│   ├── engine.py            # Scheduler, file watcher, lock-retry logic, transform pipeline, & renderer
│   ├── store.py             # SQLite cache & opt-in historical snapshot recorder
│   ├── charts.py            # YAML-to-Plotly builder & custom Python chart loader
│   ├── sources/             # Connectors: todo_md, google, file, sql, http, script
│   └── static/              # Minimal zero-build HTML/CSS/JS tabbed grid UI
└── tests/
```

## Running Tests

```bash
# Linux / macOS
.venv/bin/pytest -v

# Windows
.venv\Scripts\pytest -v
```
