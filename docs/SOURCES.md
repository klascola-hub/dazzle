# Dazzle Data Source & Panel Setup Guide

This guide explains how to configure every built-in Dazzle data source and visual panel directly from `dashboard.yaml`—without needing to read the Python source code.

> **Tip:** You can edit `dashboard.yaml` directly (Dazzle hot-reloads it whenever you save) **or** click **✎ Edit** in the browser topbar to configure sources, test connections live, edit visual settings, and rearrange panels—all saved cleanly back to `dashboard.yaml` with comments and `${ENV_VAR}` placeholders intact. If a source fails to load (for example, while off a corporate VPN), Dazzle keeps showing the last cached snapshot with a **Stale / Cached** badge. You can also inspect raw cached data and error messages at `http://127.0.0.1:8000/api/sources`.

---

## Table of Contents

1. [Common Source Settings, Themes & Secrets](#1-common-source-settings--secrets)
2. [To-Do & Checklist Sources](#2-to-do--checklist-sources)
   - [`todo_markdown`](#todo_markdown-bidirectional-markdown-checklist)
   - [`google_tasks`](#google_tasks-bidirectional-google-tasks)
3. [Google Workspace Sources](#3-google-workspace-sources)
   - [One-Time Google OAuth Setup](#one-time-google-oauth-setup)
   - [`google_sheet`](#google_sheet)
   - [`google_doc`](#google_doc)
   - [`google_drive`](#google_drive)
4. [Local & Shared-Drive Files](#4-local--shared-drive-files)
   - [`markdown_file`](#markdown_file)
   - [`file`](#file-csv-excel-json-html-text)
5. [SQL Databases (Including SQL Server & ODBC)](#5-sql-databases-including-sql-server--odbc)
   - [`sql`](#sql)
6. [Web APIs, Feeds & Custom Code](#6-web-apis-feeds--custom-code)
   - [`http_json` / `http`](#http_json--http)
   - [`rss`](#rss)
   - [`shell` / `script`](#shell--script)
   - [`python`](#python)
7. [Visual Panel Reference (Including Read-Only AI Monitor)](#7-visual-panel-reference)
   - [Custom Python Plotly Charts (`python_chart`)](#custom-python-plotly-charts-python_chart)

---

## 1. Common Source Settings & Secrets

### Dashboard Color Themes (`server.theme`)

Choose a color palette under `server:` in `dashboard.yaml` (hot-reloaded on save, or switchable in one click from the **✎ Edit** toolbar). Built-in Plotly charts, UI panels, and the LAN `/login` screen all adapt automatically:

| `server.theme` | Style | Description |
| :--- | :--- | :--- |
| `midnight` *(default)* | Dark | Deep navy-slate canvas with sky-blue accents |
| `paper` | Light | Clean editorial white cards on warm stone-gray with subtle cobalt accents |
| `crimson_teal` | Red / Teal | Crisp light cards with bold red outlines & stripes paired with complementary vivid teal buttons and active tabs |
| `crimson_cobalt` | Red / Blue | Crisp light cards with bold red outlines & stripes paired with strong royal blue buttons and active tabs |
| `cobalt_amber` | Blue / Orange | Crisp light cards with bold royal-blue outlines & stripes paired with complementary vivid amber-orange buttons and active tabs |
| `emerald_rose` | Green / Rose | Crisp light cards with bold emerald-green outlines & stripes paired with complementary vivid rose buttons and active tabs |

```yaml
server:
  title: Dazzle
  theme: paper
  port: 8000
```

*(Custom `python_chart` plugins receive the active theme name in `visual["theme"]` and can call `dazzle.charts.get_chart_theme_style(visual.get("theme"))` to match.)*

### Common Source Keys

Every entry under `sources:` in `dashboard.yaml` accepts these common keys in addition to its source-specific settings:

| Key | Default | Description |
| :--- | :--- | :--- |
| `type` | *(required)* | Connector type (see sections below). |
| `interval` | `null` | Background refresh schedule such as `30s`, `5m`, `1h`, `1d`, or numeric seconds. Omit if you only want file-watch or manual refresh. |
| `watch` | `false` | When `true`, automatically refreshes whenever the local file/folder (or Python plugin file) changes on disk. |
| `record_history` | `false` | When `true`, appends each successful fetch to SQLite history so KPIs get deltas/sparklines and charts can plot trends over time. |
| `history_limit` | `500` | Maximum historical snapshots retained per source in SQLite. |
| `stale_after` | `2.5 × interval` | Duration (e.g., `30m`) after which cached data displays a **Stale / Cached** badge if not refreshed. |
| `transform` | `null` | Optional Python transform function (`plugins/my_plugin.py:transform_fn`) applied to fetched data before caching. |

### Keeping Passwords & Tokens Out of `dashboard.yaml`

Create a `.env` file in the same folder as `dashboard.yaml`:

```env
SQL_SERVER_HOST=sql01.corp.local
SQL_USER=readonly_user
SQL_PASS=super-secret-password
API_TOKEN=tok_abc123
```

Reference those values in `dashboard.yaml` with `${VAR}` or `${VAR:-fallback_default}`:

```yaml
headers:
  Authorization: "Bearer ${API_TOKEN}"
```

> **Security notes:**
> - Never put raw Google `access_token` values in `dashboard.yaml`—inline `access_token` keys are rejected by Dazzle. Use `dazzle --google-auth` (or set `DAZZLE_GOOGLE_ACCESS_TOKEN` in `.env` for CI/testing).
> - In the browser Visual Editor, **▶ Test Source** (`POST /api/config/test-source`) blocks expanding sensitive credential variables (`GOOGLE_*`, `DAZZLE_GOOGLE_*`, and `DAZZLE_PASSWORD`) so preview requests cannot accidentally leak those secrets. Other `.env` variables still expand normally during source testing.

---

## 2. To-Do & Checklist Sources

Both `todo_markdown` and `google_tasks` share Dazzle's interactive `checklist` visual panel (add, check off, click task text to edit inline, click tags or hover `+ tag` to edit/clear tags, click any due badge or hover `+ due` to edit/clear due dates inline, delete, filter by `All` / `Open` / `Done`, dedicated **Tag** and right-aligned **Due** columns, and click-to-sort by tag or due date while keeping tasks grouped under their original headings).

### `todo_markdown` (Bidirectional Markdown Checklist)

Reads and edits a standard Markdown file directly—ideal for a OneDrive-synced `TODO.md` on a work laptop. Surrounding prose, Windows `CRLF` line endings, and UTF-8 BOMs are preserved.

**Markdown syntax supported:**
- `## Section Name` headings group tasks visually.
- `- [ ] Task text` (open) and `- [x] Task text` (completed). Click any task's text in the dashboard to edit it inline (existing tags, due date, and completion stamp are preserved automatically).
- `#tag` inline tags (e.g., `#planning`, `#infra`). Click a task's tag pills (or hover `+ tag`) to add, edit, or clear tags inline.
- `due:YYYY-MM-DD`, `due: YYYY-MM-DD` (spaces after `due:` and case-insensitive `Due:` are allowed), or `@YYYY-MM-DD` due dates. Click a due badge (or hover `+ due` on undated rows) in the dashboard to set, change, or clear the due date directly in the Markdown file.
- `done:YYYY-MM-DD` completion dates (automatically added by Dazzle when you check a task off, and removed if you uncheck it; `done: YYYY-MM-DD`, `@done(YYYY-MM-DD)`, and `✅ YYYY-MM-DD` are also recognized).

**Completed-task aging:** By default (`completed_retention_days: 0`), a task you check off stays visible and crossed off for the rest of the calendar day it was completed, then hides automatically starting the next day (the completed line stays safely recorded in your `.md` file).

| Key | Required | Default | Description |
| :--- | :--- | :--- | :--- |
| `path` | Yes | — | Path to your `.md` file (relative to `dashboard.yaml`, `~`, or absolute, e.g., `C:/Users/you/OneDrive/TODO.md`). Created automatically if missing. |
| `watch` | No | `false` | Set `true` to live-reload edits made in VS Code, Notepad, or OneDrive. |
| `completed_retention_days` | No | `0` | Days *after* the completion date to keep completed tasks visible. `0` = visible on completion day only; `3` = visible for 3 extra days; `null` or `"all"` = always show all completed tasks. |
| `hide_undated_completed` | No | `true` | When aging is enabled, hides older `[x]` tasks that have no `done:YYYY-MM-DD` date stamp. Set `false` to keep undated completed items visible. |

```yaml
sources:
  work_todos:
    type: todo_markdown
    path: "~/OneDrive/Notes/TODO.md"
    watch: true
    completed_retention_days: 0
    hide_undated_completed: true
```

---

### `google_tasks` (Bidirectional Google Tasks)

Connects to a Google Tasks list so you can add, check off, and delete personal tasks from Dazzle. Uses the same completion-date aging as `todo_markdown` via Google Tasks' built-in `completed` timestamp.

**Prerequisites:** Complete [One-Time Google OAuth Setup](#one-time-google-oauth-setup).

| Key | Required | Default | Description |
| :--- | :--- | :--- | :--- |
| `tasklist` | No | `"@default"` | Google Tasklist ID (leave `"@default"` for your primary My Tasks list). |
| `tasklist_name` | No | `null` | Look up a list by its human title (e.g., `"Personal"` or `"Errands"`) instead of an ID. |
| `section` | No | list title | Custom section header displayed above tasks in the checklist panel. |
| `show_completed` | No | `true` | Whether to request completed tasks from Google Tasks at all. |
| `completed_retention_days` | No | `0` | `0` = show tasks completed today crossed off, hide older completed tasks; `null` or `"all"` = show all completed tasks. |
| `hide_undated_completed` | No | `true` | Hide completed tasks that lack a `completed` timestamp when aging is enabled. |
| `max_results` | No | `100` | Maximum tasks fetched per request. |
| `token_path` | No | `.dazzle/google_token.json` | Override OAuth token file path. |

```yaml
sources:
  personal_todos:
    type: google_tasks
    tasklist_name: "Personal"
    completed_retention_days: 0
    interval: 5m
```

---

## 3. Google Workspace Sources

### One-Time Google OAuth Setup

All four Google sources (`google_tasks`, `google_sheet`, `google_doc`, `google_drive`) share a single local OAuth token with automatic thread-safe refresh:

1. Open [Google Cloud Console](https://console.cloud.google.com/), create (or select) a project, and enable only the APIs you plan to use:
   - **Google Tasks API**
   - **Google Sheets API**
   - **Google Docs API**
   - **Google Drive API**
2. Under **APIs & Services → Credentials**, create an **OAuth client ID** with application type **Desktop app**, and download the JSON file as `client_secret.json`.
   *(If your OAuth consent screen is in Testing mode, add your Google account under Test Users.)*
3. Choose the minimum scopes needed for your configured sources using `--google-scopes` (defaults to `tasks` only when omitted):

   | `--google-scopes` alias | Google OAuth Scope | Required By |
   | :--- | :--- | :--- |
   | `tasks` *(default)* | `https://www.googleapis.com/auth/tasks` | `google_tasks` (read + check off / add / edit / delete) |
   | `tasks_readonly` | `https://www.googleapis.com/auth/tasks.readonly` | `google_tasks` (read-only) |
   | `docs` | `https://www.googleapis.com/auth/documents.readonly` | `google_doc` |
   | `sheets` | `https://www.googleapis.com/auth/spreadsheets.readonly` | `google_sheet` |
   | `drive` | `https://www.googleapis.com/auth/drive.metadata.readonly` | `google_drive` (lists/searches file metadata without reading file contents) |
   | `all` | Shorthand for `tasks,docs,sheets,drive` | All four Google sources |

   ```bash
   # Linux / macOS — Google Tasks only (default)
   .venv/bin/dazzle --google-auth --client-secret path/to/client_secret.json

   # Linux / macOS — specific subset of scopes
   .venv/bin/dazzle --google-auth --client-secret path/to/client_secret.json --google-scopes tasks,docs,sheets,drive

   # Windows
   .venv\Scripts\dazzle --google-auth --client-secret path\to\client_secret.json --google-scopes tasks,docs
   ```
4. Approve access in your browser. Dazzle atomically saves the refreshable token to `.dazzle/google_token.json` (`0700` directory / `0600` file on Linux/macOS). On Windows, keep Dazzle inside your user profile directory (running `scripts\setup_windows.ps1` restricts `.dazzle` to your user account via `icacls`).
5. **Upgrading from an older token:** Re-run `dazzle --google-auth` (with your chosen `--google-scopes`) so Google replaces any previous `drive.readonly` grant with the narrower `drive.metadata.readonly` scope.
6. **Sign out / revoke access:** Run `dazzle --google-revoke` (optionally with `--token-path`) to revoke the refresh token with Google and delete `.dazzle/google_token.json`:
   ```bash
   .venv/bin/dazzle --google-revoke
   ```
   *(For CI or temporary testing, you can also set `DAZZLE_GOOGLE_ACCESS_TOKEN` in `.env` instead of creating a token file. Inline `access_token:` keys in `dashboard.yaml` are rejected.)*

---

### `google_sheet`

Reads a cell range from a Google Sheet into tabular rows (use with `table`, `chart`, or `kpi` visuals). Numeric strings are automatically converted to numbers.

| Key | Required | Default | Description |
| :--- | :--- | :--- | :--- |
| `spreadsheet_id` (or `url`) | Yes | — | Full Google Sheets URL or bare spreadsheet ID. |
| `range` (or `sheet`) | No | `"Sheet1"` | A1 notation range such as `"Budget!A1:E50"` or a tab name. |
| `has_header` | No | `true` | Treat the first row as column names. If `false`, columns are named `col_0`, `col_1`, ... |
| `token_path` | No | `.dazzle/google_token.json` | Custom OAuth token file path. |

```yaml
sources:
  monthly_budget:
    type: google_sheet
    spreadsheet_id: "https://docs.google.com/spreadsheets/d/YOUR_SHEET_ID/edit"
    range: "Summary!A1:D50"
    interval: 15m
```

---

### `google_doc`

Reads a Google Doc (including headings, bullet lists, and tables) and renders it as a collapsible `markdown_card` panel. Text runs are HTML-escaped before Markdown rendering and sanitized via `nh3`, so any HTML-like text inside a shared Doc always renders safely as plain text.

| Key | Required | Default | Description |
| :--- | :--- | :--- | :--- |
| `document_id` (or `url`) | Yes | — | Full Google Docs URL or bare document ID. |
| `token_path` | No | `.dazzle/google_token.json` | Custom OAuth token file path. |

```yaml
sources:
  weekly_notes:
    type: google_doc
    document_id: "https://docs.google.com/document/d/YOUR_DOC_ID/edit"
    interval: 15m
```

---

### `google_drive`

Lists or searches Google Drive files into a searchable `table` with clickable `Open ↗` links.

| Key | Required | Default | Description |
| :--- | :--- | :--- | :--- |
| `folder_id` | No | `null` | Limit results to files inside a specific folder (full folder URL or bare Drive folder ID containing only letters, digits, `-`, and `_`). |
| `query` | No | `null` | Intentional raw [Google Drive search query](https://developers.google.com/drive/api/guides/search-files) passthrough (e.g., `"name contains 'Q4'"`). `trashed = false` is always applied. Note: with the default `drive.metadata.readonly` scope, metadata filters work while `fullText contains` requires content-read scope. |
| `limit` | No | `25` | Maximum number of files returned. |
| `order_by` | No | `"modifiedTime desc"` | Drive API `orderBy` expression. |
| `token_path` | No | `.dazzle/google_token.json` | Custom OAuth token file path. |

```yaml
sources:
  recent_drive_files:
    type: google_drive
    folder_id: "https://drive.google.com/drive/folders/YOUR_FOLDER_ID"
    limit: 20
    interval: 15m
```

---

## 4. Local & Shared-Drive Files

### `markdown_file`

Reads either a single `.md`/`.txt` file **or** a folder of Markdown files (great for monitored project status cards).

**Optional YAML frontmatter** at the top of any `.md` file automatically renders status pills:
```markdown
---
title: Project Atlas
status: On Track       # Green: On Track/OK | Amber: At Risk/Warn | Red: Blocked/Delayed
owner: Alex
priority: High
updated: 2026-12-10
---

## Current Milestone
- Shipped Phase 2 connectors

## Risks
- Waiting on SQL Server firewall approval
```
Level-2 headings (`## ...`) become collapsible sections when `visual: { type: markdown_card, collapsible: true }`. Rendered Markdown HTML is sanitized with `nh3` (standard Markdown formatting, tables, code blocks, and `http`/`https`/`mailto` links are preserved; raw `<script>`, `<iframe>`, event-handler attributes, `javascript:`/`data:` URLs, and inline `style` attributes are stripped). If you need custom styled HTML markup, use a `visual: { type: html }` panel instead.

| Key | Required | Default | Description |
| :--- | :--- | :--- | :--- |
| `path` | Yes | — | Path to a single `.md` file or a directory of files. |
| `glob` | No | `"*.md"` | Filename pattern used when `path` is a directory. |
| `watch` | No | `false` | Set `true` to live-reload when files are edited or added. |

```yaml
sources:
  projects:
    type: markdown_file
    path: sample_data/projects
    glob: "*.md"
    watch: true
```

---

### `file` (CSV, Excel, JSON, HTML, Text)

Reads a local or mounted network/OneDrive file and infers its format from the extension.

| Key | Required | Default | Description |
| :--- | :--- | :--- | :--- |
| `path` | Yes | — | File path (supports relative paths, `~`, Windows drive letters `Z:/Reports/kpi.xlsx`, or UNC paths `//fileserver/share/data.csv`). |
| `format` | No | file extension | Override auto-detection: `csv`, `xlsx`, `xlsm`, `json`, `md`, `html`, or `txt`. |
| `sheet` | No | active sheet | Excel worksheet name (for `.xlsx` / `.xlsm` files). |
| `watch` | No | `false` | Live-reload on save (with automatic retry for brief Windows/Excel/OneDrive file locks). |

```yaml
sources:
  quarterly_excel:
    type: file
    path: "C:/Users/you/OneDrive/Reports/service_metrics.xlsx"
    sheet: "Weekly"
    watch: true
```

---

## 5. SQL Databases (Including SQL Server & ODBC)

### `sql`

Runs any `SELECT` query through SQLAlchemy and returns tabular rows (or a single metric object when `shape: metric`).

#### Prerequisites by Database Engine

| Database | Python Driver Package | System Driver Required? |
| :--- | :--- | :--- |
| **SQLite** | Built into Python (none needed) | No |
| **SQL Server / ODBC** | `pyodbc` (`pip install pyodbc` or `pip install -e ".[mssql]"`) | **Yes** — [Microsoft ODBC Driver 17 or 18 for SQL Server](https://learn.microsoft.com/en-us/sql/connect/odbc/download-odbc-driver-for-sql-server) (usually pre-installed on Windows corporate laptops; on Linux install `msodbcsql18` + `unixodbc`) |
| **PostgreSQL** | `psycopg[binary]` (`pip install "psycopg[binary]"`) | No |
| **MySQL / MariaDB** | `pymysql` (`pip install pymysql`) | No |

> **Tip (Windows — check installed ODBC drivers):** Run `Get-OdbcDriver | Select-Object Name` in PowerShell or open **ODBC Data Sources (64-bit)** from the Start menu to see your exact driver name and any pre-configured System/User DSNs.

#### Parameters

Provide `query` plus **one** of the four connection styles below (`connection`, `odbc_connect`, `dsn`, or `server`):

| Key | Required | Default | Description |
| :--- | :--- | :--- | :--- |
| `query` | Yes | — | SQL query to execute. Supports named bind parameters like `:days`. |
| `params` | No | `{}` | Dictionary of named query parameters (safe against SQL injection). |
| `shape` | No | `"tabular"` | Set `"metric"` if the query returns a single summary row for a `kpi` panel. |
| `connection` | One of 4 | — | Either a standard SQLAlchemy URL (`sqlite:///...`, `postgresql+psycopg://...`, `mssql+pyodbc://...`) **or** a raw ODBC connection string (`Driver={...};Server=...;`). |
| `odbc_connect` | One of 4 | — | Explicit raw ODBC connection string (auto-URL-encoded for `pyodbc`). |
| `dsn` | One of 4 | — | Name of an existing Windows/Linux ODBC Data Source Name (DSN). |
| `server` (or `host`) | One of 4 | — | SQL Server hostname or instance (e.g., `sql01.corp.local` or `HOST\SQLEXPRESS`). |
| `port` | No | `null` | Optional SQL Server port (appended as `server,port` in ODBC format). |
| `database` | No | `null` | Database name (used with `server` or `dsn`). |
| `driver` | No | `"ODBC Driver 17 for SQL Server"` | ODBC driver name (used with `server`). |
| `trusted_connection` (or `windows_auth`) | No | `false` | Set `true` for Windows Integrated Authentication (SSPI / Active Directory). |
| `username` / `password` | No | `null` | SQL login credentials (always store in `.env` and pass via `${SQL_USER}` / `${SQL_PASS}`). |
| `encrypt` | No | `null` | ODBC `Encrypt` setting (`true`, `false`, `"optional"`, `"mandatory"`). |
| `trust_server_certificate` | No | `null` | Set `true` if using ODBC Driver 18 against an internal SQL Server with a self-signed certificate. |
| `dialect` | No | `"mssql"` | SQLAlchemy dialect used with `odbc_connect`, `dsn`, or `server` (change only if using ODBC for another database). |
| `timeout` | No | `null` | Optional ODBC `Connection Timeout` in seconds. |

#### Examples

**Option 1 — SQL Server via raw ODBC connection string (Windows Integrated Auth):**
```yaml
sources:
  sql_server_tickets:
    type: sql
    connection: "Driver={ODBC Driver 17 for SQL Server};Server=${SQL_SERVER_HOST};Database=OpsDB;Trusted_Connection=yes;"
    query: |
      SELECT CAST(created_at AS DATE) AS day, COUNT(*) AS open_tickets
      FROM dbo.tickets
      WHERE status = :status
      GROUP BY CAST(created_at AS DATE)
      ORDER BY day
    params:
      status: "Open"
    interval: 15m
```

**Option 2 — SQL Server via existing ODBC DSN (configured in Windows ODBC Data Sources):**
```yaml
sources:
  warehouse_dsn:
    type: sql
    dsn: "CorpAnalyticsDSN"
    # Omit username/password if the DSN uses Windows Integrated Auth:
    username: "${SQL_USER}"
    password: "${SQL_PASS}"
    query: "SELECT TOP 20 region, revenue FROM dbo.daily_sales ORDER BY revenue DESC"
    interval: 30m
```

**Option 3 — SQL Server via structured fields (easiest to read & maintain):**
```yaml
sources:
  sql_server_kpi:
    type: sql
    server: "${SQL_SERVER_HOST}"
    port: 1433
    database: "OpsDB"
    driver: "ODBC Driver 18 for SQL Server"
    trusted_connection: true
    trust_server_certificate: true
    shape: metric
    query: "SELECT COUNT(*) AS value FROM dbo.tickets WHERE status = 'Open'"
    interval: 10m
    record_history: true
```

**Option 4 — SQLite / PostgreSQL / MySQL via SQLAlchemy URL:**
```yaml
sources:
  local_sqlite:
    type: sql
    connection: "sqlite:///sample_data/demo.db"
    query: "SELECT date, count FROM metrics ORDER BY date"
    interval: 5m

  prod_postgres:
    type: sql
    connection: "postgresql+psycopg://${PG_USER}:${PG_PASS}@db.example.com:5432/analytics"
    query: "SELECT day, active_users FROM daily_stats ORDER BY day"
    interval: 15m
```

---

## 6. Web APIs, Feeds & Custom Code

### `http_json` / `http`

Fetches JSON from any REST API endpoint and optionally drills into a nested field with `json_path`.

| Key | Required | Default | Description |
| :--- | :--- | :--- | :--- |
| `url` | Yes | — | Full `http://` or `https://` endpoint URL. |
| `headers` | No | `User-Agent: DazzleDashboard/0.1` | Mapping of HTTP request headers (use `${ENV_VAR}` for API keys). |
| `params` | No | `null` | Query-string parameters dictionary. |
| `json_path` | No | `null` | Dot-separated path to extract a nested list or object (e.g., `"data.items"` or `"results.0"`). |
| `timeout` | No | `15` | HTTP request timeout in seconds. |

```yaml
sources:
  github_repo_stats:
    type: http_json
    url: "https://api.github.com/repos/org/project"
    headers:
      Authorization: "Bearer ${GITHUB_TOKEN}"
      Accept: "application/vnd.github+json"
    interval: 30m
```

---

### `rss`

Parses any RSS 2.0 or Atom news feed into a tabular list (`title`, `published`, `link`, `summary`) suitable for a `table` panel.

| Key | Required | Default | Description |
| :--- | :--- | :--- | :--- |
| `url` | Yes | — | RSS or Atom feed URL. |
| `limit` | No | `25` | Maximum feed entries to keep. |
| `headers` | No | `User-Agent: DazzleDashboard/0.1` | Optional HTTP headers. |
| `timeout` | No | `15` | Request timeout in seconds. |

```yaml
sources:
  tech_news:
    type: rss
    url: "https://hnrss.org/frontpage"
    limit: 15
    interval: 30m
```

---

### `shell` / `script`

Runs any local shell command and converts its stdout into a dashboard payload.

| Key | Required | Default | Description |
| :--- | :--- | :--- | :--- |
| `command` | Yes | — | Shell command to execute. |
| `cwd` | No | `dashboard.yaml` dir | Working directory for the command. |
| `format` | No | `"auto"` | `"auto"` (parses JSON if valid, else plain text), `"json"`, `"html"`, or `"text"`. |
| `timeout` | No | `30` | Command timeout in seconds. |

```yaml
sources:
  git_status:
    type: shell
    command: "git status -sb"
    cwd: "."
    format: text
    interval: 2m
```

---

### `python`

Calls any Python function in your repo (hot-reloaded when `watch: true`). Your function receives the source's extra YAML parameters as a `dict` and can return a `list[dict]` (tabular), `dict` (metric), `str` (text/markdown), or a `SourcePayload`.

| Key | Required | Default | Description |
| :--- | :--- | :--- | :--- |
| `module` (or `callable`) | Yes | — | Spec in `path/to/file.py:function_name` format (Windows drive letters like `C:\path\plugin.py:fetch` are supported). |
| *(any extra keys)* | No | — | Passed straight into your Python function's `params` dictionary. |

```yaml
sources:
  watchlist:
    type: python
    module: plugins/example_chart.py:fetch_watchlist
    interval: 5m
    watch: true
```

---

## 7. Visual Panel Reference

Each tab under `tabs:` has a `grid: { rows: 2, cols: 2 }` and a list of `panels:`. Every panel has `title`, optional `source`, optional `col_span` / `row_span`, optional `transform`, and `visual:`. All of these options—plus live field/column suggestions from your cached sources—can also be edited visually in the browser via **✎ Edit**.

| Visual `type` | Needs `source`? | Key Options |
| :--- | :--- | :--- |
| `checklist` | Yes | Interactive To-Do list (`todo_markdown` or `google_tasks`) with dedicated **Tag** and right-aligned **Due** columns sortable per heading. |
| `markdown_card` | Yes | `collapsible: true\|false` — renders frontmatter status pills & collapsible `##` sections. |
| `chart` | Yes | `chart_type: line\|bar\|area\|scatter\|sparkline`, `x`, `y` (string or list), `x_title`, `y_title`, `use_history`, `thresholds: { warn, alert, direction }`, or custom `python_chart: plugins/file.py:fn`. |
| `kpi` | Yes | `value_field`, `label`, `prefix`, `suffix`, `decimals`, `thresholds`. |
| `table` | Yes | `columns` (optional list), `max_rows` (default `200`). Searchable & sortable; HTTP(S) URLs auto-link. |
| `html` | Optional | Inline `html: "..."`, external `iframe_url: "https://..."`, or HTML returned by a source. |
| `agent` | No | Full interactive AI coding workspace (`agy` / `codex`): `default_provider: auto\|agy\|codex`, `default_cwd`, `default_mode: plan\|accept-edits\|auto`, `default_model`, `show_external_sessions`. Displays live `Working…` elapsed banners, mid-turn transcript streaming, Markdown-formatted replies, per-session token counts, and an on-demand **Quota** drawer (`agy usage --json`). |
| `agent_monitor` | No | **Read-only compact AI progress monitor** designed for a 1×1 Overview frame. Scans local `agy` CLI (`~/.gemini/antigravity-cli/brain` & `~/.gemini/antigravity/brain`) and Codex transcripts plus Dazzle-managed runs; shows live status dots, turn counts, per-session token totals, tool/assistant progress previews, clickable session cards that open the full conversation transcript in the `AI Agent` tab, and an `"Open AI Tab →"` button. Options: `show_external_sessions` (default `true`), `max_sessions` (default `8`), `agent_tab` (optional target tab name). *(You can also enable this mode on `type: agent` by setting `read_only: true`.)* |

### Custom Python Plotly Charts (`python_chart`)

Set `type: chart` with `python_chart: path/to/file.py:function_name` to build any custom Plotly figure in Python (hot-reloaded automatically when you save the file).

Dazzle always invokes your chart function with **two positional arguments**:

```python
def build_my_chart(data: Any, visual: dict[str, Any]) -> go.Figure | dict[str, Any]:
```

- **`data`**: The payload returned by the panel's `source:` (for tabular sources, a `list[dict]`).
- **`visual`**: A `dict` containing the panel's entire `visual:` block from `dashboard.yaml`—including both built-in fields (`x`, `y`, `x_title`, `y_title`, `color`, `thresholds`, etc.) and **any custom keys** you add under `visual:`. If your chart doesn't need YAML options, you can name the parameter `_visual` to mark it unused.

> **Passing options & lists from YAML:** Keep `python_chart:` strictly as `path/to/file.py:function_name` (do not append arguments to that line). Put options as normal YAML `key: value` pairs under `visual:`, and use standard YAML list syntax (`[NVDA, MSFT]` or `- NVDA` lines) so Python receives a real `list`. Note that unset built-in visual fields still exist in `visual` with `None` as their default value, so prefer `visual.get("y_title") or "Default Title"` for built-in keys.

#### Personal plugins (not committed)

Keep user-specific Python sources, transforms, charts, and their tests under
`local/`, which is gitignored. Shared examples remain in `plugins/`.
Reference personal plugins from the already-ignored `dashboard.local.yaml`:

```yaml
- title: My Custom Chart
  source: my_source
  visual:
    type: chart
    python_chart: local/plugins/my_chart.py:build_chart
```

Plugin paths resolve relative to the dashboard YAML file, so no loader changes
are needed. Personal tests can live in `local/tests/`; run them explicitly with
`python -m pytest local/tests` (the default shared suite only collects `tests/`).
Keep `.dazzle/` for runtime caches, not personal source code. Ignored files are
not backed up by Git; back them up separately. Ignore rules do not untrack files
that were already committed.

**Example `dashboard.yaml`:**

```yaml
- title: Watchlist Movers
  source: watchlist
  visual:
    type: chart
    python_chart: plugins/my_charts.py:build_watchlist_chart
    y_title: "Daily Move (%)"
    up_color: "#34d399"
    down_color: "#f87171"
    symbols: [NVDA, MSFT, GOOGL]   # or block list with `- NVDA`
```

**Matching Python function (`plugins/my_charts.py`):**

```python
from typing import Any
import plotly.graph_objects as go


def build_watchlist_chart(rows: list[dict[str, Any]], visual: dict[str, Any]) -> go.Figure:
    allowed = visual.get("symbols")  # ["NVDA", "MSFT", "GOOGL"] or None
    if allowed:
        rows = [r for r in rows if r["symbol"] in allowed]

    up_color = visual.get("up_color", "#34d399")
    down_color = visual.get("down_color", "#f87171")
    y_title = visual.get("y_title") or "Daily Change (%)"

    fig = go.Figure(
        data=[
            go.Bar(
                x=[r["symbol"] for r in rows],
                y=[r["change_pct"] for r in rows],
                marker_color=[up_color if r["change_pct"] >= 0 else down_color for r in rows],
            )
        ]
    )
    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        yaxis_title=y_title,
    )
    return fig
```

### Example: Adding the Read-Only AI Progress Monitor to Tab 1

```yaml
tabs:
  - name: Overview
    grid: { rows: 2, cols: 2 }
    panels:
      - title: AI Agent Progress
        visual:
          type: agent_monitor
          show_external_sessions: true
          max_sessions: 6
```
