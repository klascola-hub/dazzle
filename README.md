# Dazzle

A lightweight, reconfigurable personal dashboard powered by **Python**, **YAML**, and **Plotly** — works natively on **Linux/Chromebook** and **Windows** (Python 3.11+, no Docker, Node.js, or admin rights required).

- **Config-as-code first**: Define tabs, viewport-locked grids, data sources, schedules, and charts in `dashboard.yaml` (hot-reloaded on save).
- **Decoupled pipeline**: `Data Source → SQLite Cache/History → Optional Python Transform → Visualization`. One source can power multiple panels.
- **Offline & VPN friendly**: Latest data is always cached locally in SQLite; if a database or API is unreachable, Dazzle keeps displaying cached data with a subtle **Stale / Cached** badge.
- **Human-editable charts**: Standard charts take ~5 lines of YAML; custom charts take ~15 lines of standard Python Plotly.
- **Built-in Phase 2 capabilities**: Interactive AI Agent panel supporting both **Antigravity (`agy`)** and **OpenAI Codex CLI (`codex`)** (with graceful degradation when neither is installed), Google Workspace & Tasks connectors, and opt-in home-network hosting with password login.
- **Selectable color themes**: Set `server.theme` in `dashboard.yaml` (or switch live in **✎ Edit** mode) between `paper` (clean light), `crimson_teal` (red outlines + teal buttons), `crimson_cobalt` (red outlines + blue buttons), `cobalt_amber` (blue outlines + amber-orange buttons), `emerald_rose` (green outlines + rose buttons), and `midnight` (dark default)—automatically styling panels, Plotly charts, and the `/login` page.
- **Hybrid Visual Editor (Phase 3)**: Click **✎ Edit** in the browser topbar to switch color themes, rearrange panels via drag-and-drop, resize grids, configure all 8 visual types (with auto-discovered field suggestions), manage & test-run all 12 data sources, or edit raw YAML—while writing cleanly back to `dashboard.yaml` and preserving comments, `${ENV_VAR}` placeholders, UTF-8 BOMs, and Windows `CRLF` line endings.

## Quick Start

### Windows (Python 3.11+ / 3.13, no admin rights needed)

**Option A — One-click launcher:**
Double-click `start_dazzle.bat` (creates `.venv`, installs dependencies on first run, and opens `http://127.0.0.1:8000`).

**Option B — PowerShell setup (optional Desktop shortcut):**
```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1 -CreateShortcut
.venv\Scripts\dazzle --config dashboard.yaml --open
```

*(Pass `-Extras "dev"` to include test tools, or `-Extras "dev,mssql"` to also include SQL Server `pyodbc` support.)*

### Linux / macOS

**Option A — Standard Python `venv` (recommended, no extra tools required):**
```bash
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -e ".[dev]"
.venv/bin/dazzle --config dashboard.yaml --open
```

> **Note (Debian / Ubuntu):** If `python3 -m venv` reports that `ensurepip` is unavailable, install the venv package first: `sudo apt install python3-venv`.
> **Note (Headless / remote server):** Omit `--open` when starting Dazzle over SSH or on a server without a desktop browser (`.venv/bin/dazzle --config dashboard.yaml`).

**Option B — Using `uv` (optional, faster):**
```bash
uv venv .venv
uv pip install -e ".[dev]"
.venv/bin/dazzle --config dashboard.yaml --open
```

**Optional extras:** Replace `".[dev]"` with `.` for runtime dependencies only, or `".[dev,mssql]"` to also install `pyodbc` for SQL Server / ODBC sources. If you prefer activating the environment (`source .venv/bin/activate` on Linux/macOS or `.venv\Scripts\Activate.ps1` on Windows), you can run `dazzle` and `pytest` directly without the `.venv/bin/` prefix.

Then open `http://127.0.0.1:8000` in your browser. You can check the installed version anytime with `.venv/bin/dazzle --version` (or `-V`), or right next to the top-left **Dazzle** title in the dashboard.

## Google Workspace & Google Tasks Setup

1. Create an OAuth 2.0 **Desktop App** client in Google Cloud Console (enable only the APIs you need: Tasks, Docs, Sheets, and/or Drive) and download `client_secret.json`.
2. Run the one-time OAuth setup helper. By default, `--google-auth` requests **only** the `tasks` scope (least privilege); pass `--google-scopes` to include `docs`, `sheets`, or `drive` (which uses metadata-only `drive.metadata.readonly`), or `all`:
   ```bash
   # Linux / macOS — Google Tasks only (default)
   .venv/bin/dazzle --google-auth --client-secret path/to/client_secret.json

   # Linux / macOS — Tasks + Docs + Sheets + Drive metadata
   .venv/bin/dazzle --google-auth --client-secret path/to/client_secret.json --google-scopes tasks,docs,sheets,drive

   # Windows
   .venv\Scripts\dazzle --google-auth --client-secret path\to\client_secret.json --google-scopes tasks,docs
   ```
   Tokens are saved atomically to `.dazzle/google_token.json` (`0700` dir / `0600` file on Linux/macOS; on Windows keep Dazzle under your user profile—`scripts\setup_windows.ps1` restricts `.dazzle` ACLs). Inline `access_token` keys in `dashboard.yaml` are rejected (use `DAZZLE_GOOGLE_ACCESS_TOKEN` in `.env` for CI/testing).
3. **Upgrading from an older version:** Re-run `dazzle --google-auth` (with your desired `--google-scopes`) so Google replaces any older `drive.readonly` token with the narrower `drive.metadata.readonly` scope.
4. **Revoking / signing out:** Revoke the refresh token with Google and delete `.dazzle/google_token.json`:
   ```bash
   .venv/bin/dazzle --google-revoke
   ```
5. Uncomment the `google_tasks`, `google_sheet`, `google_doc`, or `google_drive` examples in `dashboard.yaml`.

## Home-Network Hosting & Remote Access (Optional)

By default, Dazzle binds privately to `127.0.0.1` with no login required and rejects requests whose `Host` header is not a loopback address (`localhost`, `127.0.0.1`, `[::1]`). To run Dazzle on a server and access it from other devices on your home LAN:

1. Create a `.env` file next to `dashboard.yaml`:
   ```env
   DAZZLE_PASSWORD=choose-a-strong-password
   ```
2. Set `network_access: true` and list your server's static LAN IP (and/or future Tailscale hostname) in `server.allowed_hosts` in `dashboard.yaml`:
   ```yaml
   server:
     title: Dazzle
     port: 8000
     network_access: true
     allowed_hosts:
       - "192.168.1.50"            # Your server's static LAN IP (what you type in the browser)
       - "my-server.tailnet.ts.net" # Optional: Tailscale hostname (wildcards like "*.ts.net" also work)
     db_path: .dazzle/cache.db
   ```
   *(Localhost is always allowed automatically. If your server does not have a static IP and you want to opt out of `Host` validation, you may explicitly set `allowed_hosts: ["*"]`.)*
3. Start Dazzle (omitting `--open` on a headless server):
   ```bash
   .venv/bin/dazzle --config dashboard.yaml
   ```
   Dazzle binds `0.0.0.0` (refusing to start if either `DAZZLE_PASSWORD` or `server.allowed_hosts` is missing) and protects all routes and WebSockets with an `HttpOnly` signed session cookie, `/login` screen, `Host`/WebSocket `Origin` validation, and `Content-Security-Policy` headers. Open `http://<server-ip>:8000` from another device on your LAN (ensure port `8000` is allowed by your firewall if enabled).

> **Note for scripts calling Dazzle's write APIs:** State-changing `/api/*` endpoints (`POST`, `PUT`, `PATCH`, `DELETE`, except `/api/auth/login`) require the header `X-Dazzle: 1` as a CSRF guard. The Dazzle web UI sends this automatically; include `-H "X-Dazzle: 1"` when calling write endpoints from `curl` or external scripts.

> **Accessing remotely outside your LAN:** Dazzle serves plain HTTP directly. For remote access over the internet, keep it behind an encrypted tunnel or proxy — for example, **Tailscale / WireGuard**, **SSH port forwarding** (`ssh -L 8000:127.0.0.1:8000 user@your-server`, which works even with `network_access: false`), or a reverse proxy with HTTPS (such as Caddy or Nginx).

### Stopping, Restarting, & Running as a Linux Service

Dazzle shuts down cleanly on `SIGINT` (`Ctrl+C`) or `SIGTERM` (`kill <pid>`), stopping file watchers, schedulers, and SQLite gracefully (avoid `kill -9` unless the process is unresponsive).

- **When running in a terminal:** Press `Ctrl+C` to stop, then start again with `.venv/bin/dazzle --config dashboard.yaml` (or your local config, e.g., `dashboard.local.yaml`).
- **When a restart is needed:**
  - *No restart needed:* Changes to your `dashboard*.yaml` config or watched files (such as `TODO.md`) hot-reload automatically; changes to frontend files (`dazzle/static/`) only require a browser hard-refresh (`Ctrl+Shift+R`).
  - *Restart needed:* Changes to Python code under `dazzle/` or environment variables in `.env`.
- **Running in the background with `systemd` (recommended on a Linux server):**
  Create `~/.config/systemd/user/dazzle.service` (adjust paths and config filename as needed):
  ```ini
  [Unit]
  Description=Dazzle Personal Dashboard
  After=network-online.target

  [Service]
  Type=simple
  WorkingDirectory=/path/to/dazzle
  ExecStart=/path/to/dazzle/.venv/bin/dazzle --config dashboard.local.yaml
  Restart=on-failure
  RestartSec=3

  [Install]
  WantedBy=default.target
  ```
  Then enable and manage it:
  ```bash
  systemctl --user daemon-reload
  systemctl --user enable --now dazzle
  # Optional: keep running after SSH logout and auto-start on boot
  sudo loginctl enable-linger "$USER"

  # Day-to-day management:
  systemctl --user restart dazzle
  systemctl --user stop dazzle
  systemctl --user status dazzle
  journalctl --user -u dazzle -f
  ```

## In-Browser Hybrid Visual Editor

Click **✎ Edit** in the top-right bar to switch into Edit Mode without leaving the dashboard:

- **Tab, Theme & Grid Toolbar:** Switch the dashboard color theme (`server.theme`), rename the active tab, adjust the viewport-locked `Rows × Cols` grid (`1×1` up to `6×6`), reorder (`◀` / `▶`), add (`+ Tab`), or delete tabs.
- **On-Grid Panel Layout:** Drag and drop panels directly on the grid (or use `←` / `→` header buttons), duplicate (`⧉`), delete (`✕`), or click any empty `+ Add Panel` slot.
- **Panel & Visual Settings Modal:** Configure titles, `col_span` / `row_span`, target tab, transforms, and visual-specific options across all 8 panel types (`chart`, `kpi`, `table`, `checklist`, `markdown_card`, `html`, `agent`, `agent_monitor`)—with field/column autocomplete populated automatically from cached SQLite payloads.
- **Data Sources Manager & Live Test:** Create, edit, rename (auto-updating panel references), or delete any of the 12 built-in source types, and click **▶ Test Source** to preview the shape, row count, and discovered fields before saving.
- **Raw YAML Escape Hatch:** Open **Raw YAML** in the edit bar to inspect or edit `dashboard.yaml` directly with server-side validation before saving.
- **Clean Round-Trip Serialization:** Edits are validated first, written atomically to `dashboard.yaml`, and preserve comments, commented-out examples, `${ENV_VAR}` placeholders, UTF-8 BOMs, and Windows `CRLF` line endings. Unchanged cached sources are not needlessly re-fetched on layout edits.

## Built-in Data Sources & Visuals

> **Full Setup Guide:** See **[docs/SOURCES.md](docs/SOURCES.md)** for step-by-step setup instructions, prerequisites, all supported YAML parameters, SQL Server / ODBC examples, and visual panel options.

| Source `type` | Purpose |
| :--- | :--- |
| `todo_markdown` | Bidirectional Markdown checklist (inline task/tag/due-date editing, auto-stamps `done:YYYY-MM-DD`, hides older completed tasks) |
| `google_tasks` | Bidirectional Google Tasks checklist (add, toggle, inline task/tag/due-date edit, delete, with same-day completion aging) |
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
│   ├── app.py               # FastAPI server, auth middleware, agent API, config editor API, WebSocket push, & CLI
│   ├── auth.py              # Optional password login & HMAC-signed HttpOnly session cookies
│   ├── agent.py             # Multi-provider CLI agent manager (`agy` & `codex`), streamer, & session monitor
│   ├── config.py            # YAML loader, ${ENV_VAR} expansion, & Pydantic schema
│   ├── yaml_editor.py       # Comment- and ${ENV_VAR}-preserving round-trip YAML serializer & validator
│   ├── engine.py            # Scheduler, file watcher, lock-retry logic, transform pipeline, & renderer
│   ├── store.py             # SQLite cache & opt-in historical snapshot recorder
│   ├── charts.py            # YAML-to-Plotly builder & custom Python chart loader
│   ├── sources/             # Connectors: todo_md, google, file, sql, http, script
│   └── static/              # Minimal zero-build HTML/CSS/JS tabbed grid UI + Hybrid Visual Editor
└── tests/
```

## Running Tests

Requires the `dev` extra (`pip install -e ".[dev]"`):

```bash
# Linux / macOS
.venv/bin/pytest -v

# Windows
.venv\Scripts\pytest -v
```
