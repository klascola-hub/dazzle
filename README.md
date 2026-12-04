# Dazzle

A lightweight, reconfigurable personal dashboard powered by **Python**, **YAML**, and **Plotly**.

- **Config-as-code first**: Define tabs, viewport-locked grids, data sources, schedules, and charts in `dashboard.yaml` (hot-reloaded on save).
- **Decoupled pipeline**: `Data Source → SQLite Cache/History → Optional Python Transform → Visualization`. One source can power multiple panels.
- **Offline & VPN friendly**: Latest data is always cached locally in SQLite; if a database or API is unreachable, Dazzle keeps displaying cached data with a subtle **Stale / Cached** badge.
- **Human-editable charts**: Standard charts take ~5 lines of YAML; custom charts take ~15 lines of standard Python Plotly—no TypeScript or Node.js required.

## Quick Start

```bash
uv pip install -e ".[dev]"
.venv/bin/dazzle --config dashboard.yaml --open
```

Then open `http://127.0.0.1:8000` in your browser.

## Project Layout

```text
dazzle/
├── dashboard.yaml           # Declarative dashboard layout & sources
├── plugins/                 # Drop-in Python sources, transforms, & custom Plotly charts
├── sample_data/             # Starter Markdown To-Do, project status cards, and CSV data
├── dazzle/
│   ├── app.py               # FastAPI server, REST API, WebSocket push, & CLI
│   ├── config.py            # YAML loader, ${ENV_VAR} expansion, & Pydantic schema
│   ├── engine.py            # Scheduler, file watcher, transform pipeline, & renderer
│   ├── store.py             # SQLite cache & opt-in historical snapshot recorder
│   ├── charts.py            # YAML-to-Plotly builder & custom Python chart loader
│   ├── sources/             # One small file per connector (todo_md, file, sql, http, script)
│   └── static/              # Minimal zero-build HTML/CSS/JS tabbed grid UI
└── tests/
```

## Built-in Data Sources (Phase 1)

| `type` | Purpose |
| :--- | :--- |
| `todo_markdown` | Bidirectional Markdown checklist (e.g., OneDrive-synced `TODO.md`) |
| `markdown_file` | Single `.md` file or folder of project `.md` files with YAML frontmatter |
| `file` | Local or shared-drive CSV, JSON, Excel (`.xlsx`), Markdown, or text |
| `sql` | SQLite, PostgreSQL, or MySQL queries via SQLAlchemy URLs |
| `http_json` / `http` | REST/JSON APIs with optional `json_path` extraction |
| `rss` | RSS 2.0 and Atom news feeds |
| `shell` | Any shell command (auto-parses JSON or renders text/HTML) |
| `python` | Drop-in Python function (`module: plugins/my_source.py:fetch`) |

## Running Tests

```bash
.venv/bin/pytest
```
