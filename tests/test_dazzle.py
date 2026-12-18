"""End-to-end and unit tests for Dazzle Phase 1."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import stat
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from starlette.websockets import WebSocketDisconnect

from dazzle.agent import AgentManager, AgentSession, _extract_stream_events
from dazzle.app import _DazzleServer, create_app
from dazzle.charts import build_plotly_figure
from dazzle.config import SourceConfig, VisualConfig, load_config, parse_duration
from dazzle.engine import DashboardEngine
from dazzle.models import SourcePayload
from dazzle.sources import fetch_source, mutate_source
from dazzle.sources.google import extract_google_id, get_google_access_token
from dazzle.sources.http import fetch_http_json, fetch_rss
from dazzle.sources.script import split_python_spec
from dazzle.sources.sql import build_sql_connection_url
from dazzle.store import DashboardStore
from dazzle.yaml_editor import atomic_write_text, read_raw_yaml_file, update_dashboard_yaml


class _LocalTestClient(TestClient):
    """TestClient subclass that resolves relative WebSocket URLs against ``self.base_url``."""

    def websocket_connect(self, url: str, subprotocols=None, **kwargs):
        """Connect to *url*, using ``self.base_url`` host instead of Starlette's ``testserver``."""
        if url.startswith("/"):
            ws_base = str(self.base_url).replace("http://", "ws://", 1).replace("https://", "wss://", 1).rstrip("/")
            url = f"{ws_base}{url}"
        return super().websocket_connect(url, subprotocols=subprotocols, **kwargs)


def _make_client(
    app,
    *,
    base_url: str = "http://127.0.0.1:8000",
    csrf: bool = True,
) -> TestClient:
    """Create a FastAPI TestClient using an allowed localhost Host and optional X-Dazzle header."""
    headers = {"X-Dazzle": "1"} if csrf else {}
    return _LocalTestClient(app, base_url=base_url, headers=headers)


def test_parse_duration() -> None:
    assert parse_duration("30s") == 30.0
    assert parse_duration("5m") == 300.0
    assert parse_duration("2h") == 7200.0
    assert parse_duration("1d") == 86400.0
    assert parse_duration(45) == 45.0
    assert parse_duration(None) is None
    with pytest.raises(ValueError):
        parse_duration("0s")
    with pytest.raises(ValueError):
        parse_duration("invalid")


def test_config_env_expansion_and_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_TITLE", "My Custom Dazzle")
    cfg_file = tmp_path / "dashboard.yaml"
    cfg_file.write_text(
        """
server:
  title: "${TEST_TITLE}"
  port: 8123
sources:
  notes:
    type: file
    path: "${NOTES_PATH:-notes.txt}"
tabs:
  - name: Main
    grid: { rows: 2, cols: 2 }
    panels:
      - title: Notes
        source: notes
        visual: { type: markdown_card }
""",
        encoding="utf-8",
    )
    cfg, base_dir = load_config(cfg_file)
    assert base_dir == tmp_path.resolve()
    assert cfg.server.title == "My Custom Dazzle"
    assert cfg.server.effective_host == "127.0.0.1"
    assert cfg.sources["notes"].extra_params()["path"] == "notes.txt"
    assert cfg.tabs[0].panels[0].id == "t0_p0_notes"


def test_store_cache_offline_fallback_and_history(tmp_path: Path) -> None:
    store = DashboardStore(tmp_path / "cache.db")
    try:
        s1 = store.save_success(
            "tickets",
            SourcePayload(shape="metric", data={"count": 10}),
            record_history=True,
            history_limit=2,
        )
        assert s1.status == "ok"
        assert s1.history_count == 1

        store.save_success(
            "tickets",
            SourcePayload(shape="metric", data={"count": 14}),
            record_history=True,
            history_limit=2,
        )
        store.save_success(
            "tickets",
            SourcePayload(shape="metric", data={"count": 18}),
            record_history=True,
            history_limit=2,
        )

        # History limit trims oldest snapshot while preserving latest 2
        history = store.get_history("tickets")
        assert len(history) == 2
        assert [p["count"] for p in history] == [14, 18]
        assert "recorded_at" in history[0]

        # When VPN drops and query fails, cached data stays visible with status='stale'
        stale = store.save_error("tickets", "VPN unreachable")
        assert stale.status == "stale"
        assert stale.error == "VPN unreachable"
        assert stale.payload is not None
        assert stale.payload.data == {"count": 18}
    finally:
        store.close()


def test_todo_markdown_bidirectional(tmp_path: Path) -> None:
    """Verify Markdown To-Do parsing, bidirectional edits, prose preservation, and done:YYYY-MM-DD stamping."""
    today_iso = date.today().isoformat()
    todo_file = tmp_path / "TODO.md"
    todo_file.write_text(
        f"# Work\n\nSome intro note.\n\n## Today\n- [ ] Ship feature #eng @2026-12-05\n- [x] Sync with PM done:{today_iso}\n",
        encoding="utf-8",
    )
    cfg = SourceConfig(type="todo_markdown", path=str(todo_file))
    payload = fetch_source(cfg, tmp_path)
    assert payload.shape == "checklist"
    assert len(payload.data) == 2
    assert payload.data[0]["text"] == "Ship feature"
    assert payload.data[0]["tags"] == ["eng"]
    assert payload.data[0]["due"] == "2026-12-05"
    assert payload.data[0]["done"] is False
    assert payload.data[1]["completed_at"] == today_iso

    # Toggle first task -> stamps done:YYYY-MM-DD and stays visible today
    after_toggle = mutate_source(cfg, "toggle", {"line_no": payload.data[0]["line_no"]}, tmp_path)
    assert after_toggle.data[0]["done"] is True
    assert after_toggle.data[0]["completed_at"] == today_iso
    assert f"done:{today_iso}" in todo_file.read_text(encoding="utf-8")

    # Toggle it back to open -> removes the done: stamp cleanly
    after_uncheck = mutate_source(cfg, "toggle", {"line_no": payload.data[0]["line_no"]}, tmp_path)
    assert after_uncheck.data[0]["done"] is False
    assert after_uncheck.data[0]["completed_at"] is None
    assert f"Ship feature #eng @2026-12-05\n" in todo_file.read_text(encoding="utf-8")

    # Add a new task under Today (with #tag and due:YYYY-MM-DD stripped from display text, kept in file)
    after_add = mutate_source(
        cfg, "add", {"text": "Check SQL latency #ops due:2026-12-19", "section": "Today"}, tmp_path
    )
    assert len(after_add.data) == 3
    added_item = next(item for item in after_add.data if item["text"] == "Check SQL latency")
    assert added_item["tags"] == ["ops"]
    assert added_item["due"] == "2026-12-19"
    assert "#ops" not in added_item["text"]
    assert "due:2026-12-19" not in added_item["text"]
    assert "- [ ] Check SQL latency #ops due:2026-12-19" in todo_file.read_text(encoding="utf-8")

    # Prose preserved untouched
    content = todo_file.read_text(encoding="utf-8")
    assert "Some intro note." in content

    # Delete added task
    added_line = next(item["line_no"] for item in after_add.data if "Check SQL latency" in item["text"])
    after_del = mutate_source(cfg, "delete", {"line_no": added_line}, tmp_path)
    assert len(after_del.data) == 2


def test_todo_markdown_completed_aging_policies(tmp_path: Path) -> None:
    """Verify completed tasks stay crossed off on completion day and hide on subsequent days."""
    today = date.today()
    yesterday = (today - timedelta(days=1)).isoformat()
    three_days_ago = (today - timedelta(days=3)).isoformat()
    today_iso = today.isoformat()

    todo_file = tmp_path / "TODO.md"
    todo_file.write_text(
        "\n".join(
            [
                "# Tasks",
                "- [ ] Open task",
                f"- [x] Finished today done:{today_iso}",
                f"- [x] Finished yesterday done:{yesterday}",
                f"- [x] Finished earlier @done({three_days_ago})",
                "- [x] Legacy undated done task",
                "",
            ]
        ),
        encoding="utf-8",
    )

    # Default retention (0 days): show open + completed today; hide older & undated completed
    default_payload = fetch_source(SourceConfig(type="todo_markdown", path=str(todo_file)), tmp_path)
    texts = [item["text"] for item in default_payload.data]
    assert texts == ["Open task", "Finished today"]
    assert default_payload.meta["hidden_completed"] == 3

    # Keep completed tasks for 2 extra days: yesterday stays visible, 3-days-ago stays hidden
    keep2_payload = fetch_source(
        SourceConfig(type="todo_markdown", path=str(todo_file), completed_retention_days=2),
        tmp_path,
    )
    assert [item["text"] for item in keep2_payload.data] == ["Open task", "Finished today", "Finished yesterday"]
    assert keep2_payload.meta["hidden_completed"] == 2

    # Allow undated completed tasks when explicitly requested
    undated_payload = fetch_source(
        SourceConfig(
            type="todo_markdown",
            path=str(todo_file),
            completed_retention_days=0,
            hide_undated_completed=False,
        ),
        tmp_path,
    )
    assert "Legacy undated done task" in [item["text"] for item in undated_payload.data]

    # Disable aging completely with completed_retention_days: "all"
    all_payload = fetch_source(
        SourceConfig(type="todo_markdown", path=str(todo_file), completed_retention_days="all"),
        tmp_path,
    )
    assert len(all_payload.data) == 5
    assert all_payload.meta["hidden_completed"] == 0


def test_file_sources_csv_json_xlsx_and_markdown_dir(tmp_path: Path) -> None:
    # CSV
    csv_file = tmp_path / "sales.csv"
    csv_file.write_text("day,amount\nMon,12\nTue,19.5\n", encoding="utf-8")
    csv_payload = fetch_source(SourceConfig(type="file", path=str(csv_file)), tmp_path)
    assert csv_payload.shape == "tabular"
    assert csv_payload.data == [{"day": "Mon", "amount": 12}, {"day": "Tue", "amount": 19.5}]

    # JSON
    json_file = tmp_path / "kpi.json"
    json_file.write_text(json.dumps({"uptime": 99.9}), encoding="utf-8")
    json_payload = fetch_source(SourceConfig(type="file", path=str(json_file)), tmp_path)
    assert json_payload.shape == "metric"
    assert json_payload.data["uptime"] == 99.9

    # Excel (.xlsx)
    xlsx_file = tmp_path / "report.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.append(["region", "revenue"])
    ws.append(["West", 420])
    ws.append(["East", 510])
    wb.save(xlsx_file)
    xlsx_payload = fetch_source(SourceConfig(type="file", path=str(xlsx_file)), tmp_path)
    assert xlsx_payload.shape == "tabular"
    assert xlsx_payload.data == [{"region": "West", "revenue": 420}, {"region": "East", "revenue": 510}]

    # Markdown folder with frontmatter & collapsible sections
    proj_dir = tmp_path / "projects"
    proj_dir.mkdir()
    (proj_dir / "alpha.md").write_text(
        "---\ntitle: Alpha\nstatus: On Track\n---\nIntro\n\n## Milestones\n- Done\n",
        encoding="utf-8",
    )
    md_payload = fetch_source(SourceConfig(type="markdown_file", path=str(proj_dir)), tmp_path)
    assert md_payload.shape == "markdown"
    doc = md_payload.data["documents"][0]
    assert doc["name"] == "Alpha"
    assert doc["frontmatter"]["status"] == "On Track"
    assert any(s["title"] == "Milestones" for s in doc["sections"])


def test_sql_and_script_sources(tmp_path: Path) -> None:
    db_file = tmp_path / "app.db"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE bugs (id INTEGER, severity TEXT)")
    conn.executemany("INSERT INTO bugs VALUES (?, ?)", [(1, "high"), (2, "low"), (3, "high")])
    conn.commit()
    conn.close()

    sql_cfg = SourceConfig(
        type="sql",
        connection="sqlite:///app.db",
        query="SELECT severity, COUNT(*) AS cnt FROM bugs GROUP BY severity ORDER BY severity",
    )
    sql_payload = fetch_source(sql_cfg, tmp_path)
    assert sql_payload.shape == "tabular"
    assert sql_payload.data == [{"severity": "high", "cnt": 2}, {"severity": "low", "cnt": 1}]

    shell_cfg = SourceConfig(
        type="shell",
        command=f'"{sys.executable}" -c "import json; print(json.dumps(dict(ok=True)))"',
    )
    shell_payload = fetch_source(shell_cfg, tmp_path)
    assert shell_payload.shape == "metric"
    assert shell_payload.data == {"ok": True}


def test_sql_server_and_odbc_connection_builders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify SQL Server raw ODBC strings, DSNs, structured fields, and missing-driver errors."""
    # 1. Auto-detected raw ODBC string in `connection:`
    url_raw = build_sql_connection_url(
        {
            "connection": "Driver={ODBC Driver 17 for SQL Server};Server=sql01.corp;Database=Ops;Trusted_Connection=yes;"
        },
        tmp_path,
    )
    assert url_raw.startswith("mssql+pyodbc:///?odbc_connect=")
    assert "ODBC+Driver+17+for+SQL+Server" in url_raw
    assert "Trusted_Connection%3Dyes" in url_raw

    # 2. Explicit `odbc_connect:` with custom dialect
    url_odbc = build_sql_connection_url(
        {"odbc_connect": "DSN=Warehouse;UID=reader;", "dialect": "mssql"},
        tmp_path,
    )
    assert url_odbc.startswith("mssql+pyodbc:///?odbc_connect=")
    assert "DSN%3DWarehouse" in url_odbc

    # 3. Named ODBC DSN with credentials containing special characters
    url_dsn = build_sql_connection_url(
        {"dsn": "CorpAnalytics", "username": "svc_dash", "password": "p;a}s s"},
        tmp_path,
    )
    assert url_dsn.startswith("mssql+pyodbc:///?odbc_connect=")
    assert "DSN%3DCorpAnalytics" in url_dsn
    # Special characters in PWD are wrapped in braces with `}` doubled as `}}`.
    assert "PWD%3D%7Bp%3Ba%7D%7Ds+s%7D" in url_dsn

    # 4. Structured SQL Server fields (server + port + Windows Auth + TLS flags)
    url_struct = build_sql_connection_url(
        {
            "server": "sql01.corp.local",
            "port": 1433,
            "database": "OpsDB",
            "driver": "ODBC Driver 18 for SQL Server",
            "trusted_connection": True,
            "encrypt": True,
            "trust_server_certificate": True,
            "timeout": 10,
        },
        tmp_path,
    )
    assert url_struct.startswith("mssql+pyodbc:///?odbc_connect=")
    assert "SERVER%3Dsql01.corp.local%2C1433" in url_struct
    assert "DATABASE%3DOpsDB" in url_struct
    assert "TrustServerCertificate%3Dyes" in url_struct
    assert "Connection+Timeout%3D10" in url_struct

    # 5. Helpful RuntimeError if `pyodbc` is not installed
    def _raise_missing_pyodbc(*_args, **_kwargs):
        raise ModuleNotFoundError("No module named 'pyodbc'", name="pyodbc")

    monkeypatch.setattr("dazzle.sources.sql.create_engine", _raise_missing_pyodbc)
    with pytest.raises(RuntimeError, match="pip install pyodbc"):
        fetch_source(
            SourceConfig(type="sql", dsn="CorpAnalytics", query="SELECT 1"),
            tmp_path,
        )


def test_http_json_and_rss_sources(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    class _FakeResp:
        def __init__(self, text: str = "", json_data: object = None) -> None:
            self.text = text
            self._json = json_data

        def raise_for_status(self) -> None:
            return None

        def json(self) -> object:
            return self._json

    class _FakeClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self) -> "_FakeClient":
            return self

        def __exit__(self, *args) -> None:
            return None

        def get(self, url: str, **_kwargs) -> _FakeResp:
            if "rss" in url:
                return _FakeResp(
                    text="""<?xml version="1.0"?>
                    <rss version="2.0"><channel>
                      <item><title>Market Opens Higher</title><link>https://example.com/1</link><pubDate>Thu, 03 Dec 2026</pubDate></item>
                    </channel></rss>"""
                )
            return _FakeResp(json_data={"data": {"quotes": [{"symbol": "NVDA", "price": 150.0}]}})

    monkeypatch.setattr(httpx, "Client", _FakeClient)

    api_payload = fetch_http_json(
        SourceConfig(type="http_json", url="https://api.example.com/stocks", json_path="data.quotes"),
        tmp_path,
    )
    assert api_payload.shape == "tabular"
    assert api_payload.data == [{"symbol": "NVDA", "price": 150.0}]

    rss_payload = fetch_rss(SourceConfig(type="rss", url="https://news.example.com/rss"), tmp_path)
    assert rss_payload.shape == "tabular"
    assert rss_payload.data[0]["title"] == "Market Opens Higher"


def test_yaml_and_python_plotly_charts(tmp_path: Path) -> None:
    rows = [{"date": "2026-12-01", "open": 20, "closed": 35}, {"date": "2026-12-02", "open": 28, "closed": 40}]
    visual = VisualConfig(
        type="chart",
        chart_type="line",
        x="date",
        y=["open", "closed"],
        thresholds={"warn": 25, "alert": 35},
    )
    fig = build_plotly_figure(rows, visual, tmp_path)
    assert len(fig["data"]) == 2
    assert fig["data"][0]["name"] == "open"
    # Threshold horizontal lines added to layout shapes
    assert len(fig["layout"].get("shapes", [])) == 2

    # Custom Python chart plugin
    repo_root = Path(__file__).resolve().parents[1]
    custom_visual = VisualConfig(
        type="chart",
        python_chart="plugins/example_chart.py:build_watchlist_chart",
    )
    custom_fig = build_plotly_figure(
        [{"symbol": "NVDA", "change_pct": 2.1}, {"symbol": "AAPL", "change_pct": -0.5}],
        custom_visual,
        repo_root,
    )
    assert custom_fig["data"][0]["type"] == "bar"


def test_fastapi_app_end_to_end(tmp_path: Path) -> None:
    """Verify the FastAPI app end-to-end using an isolated temporary SQLite cache."""
    repo_root = Path(__file__).resolve().parents[1]
    # Copy dashboard.yaml into tmp_path with an isolated db_path so running pytest
    # never overwrites a live Dazzle instance's .dazzle/cache.db.
    raw_cfg = (repo_root / "dashboard.yaml").read_text(encoding="utf-8")
    isolated_cfg = (
        raw_cfg.replace("db_path: .dazzle/cache.db", f"db_path: {(tmp_path / 'cache.db').as_posix()}")
        .replace("sample_data/", f"{(repo_root / 'sample_data').as_posix()}/")
        .replace("plugins/", f"{(repo_root / 'plugins').as_posix()}/")
    )
    cfg_path = tmp_path / "dashboard.yaml"
    cfg_path.write_text(isolated_cfg, encoding="utf-8")

    app = create_app(cfg_path)
    with _make_client(app) as client:
        # Homepage & offline bundled plotly.js
        home = client.get("/")
        assert home.status_code == 200
        assert "Dazzle" in home.text

        plotly_js = client.get("/vendor/plotly.min.js")
        assert plotly_js.status_code == 200
        assert len(plotly_js.content) > 100_000

        # Refresh all and inspect rendered dashboard snapshot
        r = client.post("/api/refresh")
        assert r.status_code == 200

        snap = client.get("/api/dashboard").json()
        assert snap["title"] == "Dazzle"
        assert len(snap["tabs"]) == 3
        assert snap["auth_enabled"] is False

        overview_panels = snap["tabs"][0]["panels"]
        assert len(overview_panels) == 4
        assert overview_panels[0]["visual_type"] == "checklist"
        assert len(overview_panels[0]["data"]["items"]) >= 4
        assert overview_panels[1]["visual_type"] == "markdown_card"
        assert len(overview_panels[1]["data"]["documents"]) == 2
        assert overview_panels[2]["visual_type"] == "chart"
        assert len(overview_panels[2]["figure"]["data"]) == 2
        assert overview_panels[3]["visual_type"] == "agent_monitor"
        assert overview_panels[3]["data"]["read_only"] is True
        assert "providers" in overview_panels[3]["data"]

        # Agent tab present and exposes interactive (non-read-only) status metadata
        agent_panel = snap["tabs"][2]["panels"][0]
        assert agent_panel["visual_type"] == "agent"
        assert agent_panel["data"]["read_only"] is False
        assert "available" in agent_panel["data"]

        # Verify AgentSession.to_summary() exposes live event progress preview for monitors
        demo_sess = AgentSession(id="s1", title="Run suite", cwd=str(repo_root))
        demo_sess.events.append({"kind": "tool_call", "name": "pytest"})
        summary = demo_sess.to_summary()
        assert summary["last_event_kind"] == "tool_call"
        assert "pytest" in summary["last_event_text"]

        # WebSocket connects cleanly
        with client.websocket_connect("/ws") as ws:
            msg = ws.receive_json()
            assert msg == {"type": "connected"}


def test_windows_bom_crlf_drive_letters_and_lock_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Windows drive-letter plugin spec parsing
    assert split_python_spec(r"C:\Users\dev\plugins\chart.py:build_fig") == (
        r"C:\Users\dev\plugins\chart.py",
        "build_fig",
    )
    assert split_python_spec(r"C:\Users\dev\plugins\chart.py") is None
    assert split_python_spec("plugins/example.py:fetch") == ("plugins/example.py", "fetch")

    # 2. UTF-8 BOM in dashboard.yaml, TODO.md (with CRLF), and Markdown frontmatter
    cfg_file = tmp_path / "dashboard.yaml"
    cfg_file.write_bytes(
        "\ufeffserver:\r\n  title: Windows Test\r\nsources:\r\n  todos:\r\n    type: todo_markdown\r\n    path: TODO.md\r\ntabs: []\r\n".encode(
            "utf-8"
        )
    )
    cfg, _ = load_config(cfg_file)
    assert cfg.server.title == "Windows Test"

    todo_file = tmp_path / "TODO.md"
    todo_file.write_bytes("\ufeff# Work\r\n- [ ] Check Excel report\r\n".encode("utf-8"))
    todo_cfg = SourceConfig(type="todo_markdown", path=str(todo_file))
    fetched = fetch_source(todo_cfg, tmp_path)
    assert fetched.data[0]["section"] == "Work"
    assert fetched.data[0]["text"] == "Check Excel report"

    mutate_source(todo_cfg, "toggle", {"line_no": 1}, tmp_path)
    raw_after = todo_file.read_bytes()
    assert b"\r\n" in raw_after
    assert b"- [x] Check Excel report" in raw_after

    md_file = tmp_path / "project.md"
    md_file.write_bytes("\ufeff---\r\ntitle: WinProj\r\nstatus: On Track\r\n---\r\n## Notes\r\nOK\r\n".encode("utf-8"))
    md_payload = fetch_source(SourceConfig(type="markdown_file", path=str(md_file)), tmp_path)
    assert md_payload.data["documents"][0]["name"] == "WinProj"
    assert md_payload.data["documents"][0]["frontmatter"]["status"] == "On Track"

    # 3. Transient PermissionError retry in engine.refresh_source
    attempts = {"count": 0}
    real_fetch = __import__("dazzle.engine", fromlist=["fetch_source"]).fetch_source

    def flaky_fetch(source_cfg: SourceConfig, base_dir: Path) -> SourcePayload:
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise PermissionError("Locked by OneDrive")
        return real_fetch(source_cfg, base_dir)

    monkeypatch.setattr("dazzle.engine.fetch_source", flaky_fetch)
    engine = DashboardEngine(cfg_file)
    try:
        state = asyncio.run(engine.refresh_source("todos"))
        assert state.status == "ok"
        assert attempts["count"] == 2
    finally:
        engine.store.close()


def test_agent_manager_graceful_degradation_streaming_and_transcripts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. NDJSON event extraction sanity checks (including agy's nested `result` object)
    evs, cid, attn = _extract_stream_events(
        json.dumps({"type": "tool_use", "name": "read_file", "input": {"path": "a.py"}, "conversation_id": "conv-1"})
    )
    assert cid == "conv-1"
    assert attn is False
    assert evs[0]["kind"] == "tool_call" and evs[0]["name"] == "read_file"

    res_evs, res_cid, _ = _extract_stream_events(
        json.dumps(
            {
                "type": "result",
                "result": {
                    "conversation_id": "conv-nested-99",
                    "status": "SUCCESS",
                    "response": "1. Updated **agent.py**\n2. Verified tests",
                    "num_turns": 4,
                    "duration_seconds": 12.5,
                },
            }
        )
    )
    assert res_cid == "conv-nested-99"
    assert len(res_evs) == 1
    assert res_evs[0]["kind"] == "result"
    assert res_evs[0]["text"] == "1. Updated **agent.py**\n2. Verified tests"
    assert res_evs[0]["meta"] == {"num_turns": 4, "duration_seconds": 12.5}

    err_evs, _, _ = _extract_stream_events(
        json.dumps({"type": "result", "result": {"status": "ERROR", "error": "Quota exceeded"}})
    )
    assert err_evs[0]["kind"] == "error"
    assert "Quota exceeded" in err_evs[0]["text"]

    # 2. Graceful degradation when neither agy nor codex is installed
    monkeypatch.setattr("dazzle.agent.find_agy_binary", lambda _p=None: None)
    monkeypatch.setattr("dazzle.agent.find_codex_binary", lambda _p=None: None)
    cfg_file = tmp_path / "dashboard.yaml"
    cfg_file.write_text(
        "tabs:\n  - name: Agent\n    panels:\n      - title: Agent\n        visual: { type: agent }\n",
        encoding="utf-8",
    )
    app = create_app(cfg_file)
    with _make_client(app) as client:
        st = client.get("/api/agent/status?include_external=false").json()
        assert st["available"] is False
        assert st["providers"]["agy"]["available"] is False
        assert st["providers"]["codex"]["available"] is False
        resp = client.post("/api/agent/sessions", json={"prompt": "Hello"})
        assert resp.status_code == 503

    # 3. Local transcript scanning with waiting-for-input attention detection
    brain_dir = tmp_path / "brain"
    log_dir = brain_dir / "conv-waiting-123" / ".system_generated" / "logs"
    log_dir.mkdir(parents=True)
    (log_dir / "transcript.jsonl").write_text(
        json.dumps({"role": "user", "text": "Deploy staging build"})
        + "\n"
        + json.dumps({"role": "assistant", "text": "Should I run database migrations now?"})
        + "\n",
        encoding="utf-8",
    )

    # 4. Simulated agy binary emitting stream-json events (cross-platform Linux + Windows)
    fake_script = tmp_path / "fake_agy_impl.py"
    fake_script.write_text(
        "import json, sys\n"
        "args = sys.argv[1:]\n"
        "assert '--output-format' in args and 'stream-json' in args, f'missing stream-json: {args}'\n"
        "print_args = [a for a in args if a.startswith('--print=')]\n"
        "assert len(print_args) == 1, f'expected --print=<prompt> flag: {args}'\n"
        "prompt = print_args[0].split('=', 1)[1]\n"
        "print(json.dumps({'type': 'init', 'conversation_id': 'conv-live-42'}), flush=True)\n"
        "print(json.dumps({'type': 'tool_use', 'name': 'run_tests', 'input': {'cmd': 'pytest'}}), flush=True)\n"
        "print(json.dumps({'type': 'tool_result', 'name': 'run_tests', 'output': '9 passed'}), flush=True)\n"
        "print(json.dumps({'type': 'assistant', 'text': f'Completed: {prompt}'}), flush=True)\n",
        encoding="utf-8",
    )
    if sys.platform == "win32":
        fake_agy = tmp_path / "fake_agy.bat"
        fake_agy.write_text(f'@echo off\r\n"{sys.executable}" "{fake_script}" %*\r\n', encoding="utf-8")
    else:
        fake_agy = tmp_path / "fake_agy"
        fake_agy.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{fake_script}" "$@"\n', encoding="utf-8")
        fake_agy.chmod(fake_agy.stat().st_mode | stat.S_IEXEC)

    # Restore find_agy_binary and use our fake executable directly
    monkeypatch.undo()
    events_seen: list[dict] = []

    async def _broadcast(ev: dict) -> None:
        events_seen.append(ev)

    async def _no_live_sessions(_self: AgentManager, limit: int = 20) -> list[dict]:
        """Isolate the unit test from any live local Antigravity ConversationService."""
        return []

    monkeypatch.setattr(AgentManager, "_fetch_conversation_service_sessions", _no_live_sessions)

    async def _run_agent_flow() -> None:
        mgr = AgentManager(
            tmp_path,
            _broadcast,
            agy_binary=str(fake_agy),
            brain_dir=brain_dir,
            codex_sessions_dir=tmp_path / "no_codex",
        )
        assert mgr.is_available is True

        ext = await mgr.list_external_sessions()
        assert len(ext) == 1
        assert ext[0]["id"] == "conv-waiting-123"
        assert ext[0]["needs_attention"] is True
        assert ext[0]["status"] == "waiting_input"

        sess = await mgr.start_session(prompt="Check tests", cwd=str(tmp_path))
        assert sess._task is not None
        await sess._task
        assert sess.status == "idle"
        assert sess.conversation_id == "conv-live-42"
        kinds = [e["kind"] for e in sess.events]
        assert "tool_call" in kinds
        assert "tool_result" in kinds
        assert "assistant" in kinds
        assert any("Completed: Check tests" in str(e.get("text", "")) for e in sess.events)

    asyncio.run(_run_agent_flow())


def test_codex_cli_provider_streaming_resume_and_session_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Codex NDJSON event extraction
    evs_start, tid, _ = _extract_stream_events(
        json.dumps({"type": "thread.started", "thread_id": "thr-001"})
    )
    assert tid == "thr-001"
    assert evs_start[0]["kind"] == "system"

    evs_cmd, _, _ = _extract_stream_events(
        json.dumps(
            {
                "type": "item.completed",
                "item": {
                    "type": "command_execution",
                    "command": "pytest -q",
                    "aggregated_output": "14 passed",
                    "exit_code": 0,
                },
            }
        )
    )
    assert evs_cmd[0]["kind"] == "tool_result"
    assert "14 passed" in evs_cmd[0]["text"]

    # 2. Local ~/.codex/sessions/**/*.jsonl scanning
    codex_dir = tmp_path / "codex_sessions" / "2026" / "12" / "10"
    codex_dir.mkdir(parents=True)
    (codex_dir / "rollout-abc.jsonl").write_text(
        json.dumps({"type": "session_meta", "payload": {"id": "thr-local-77", "cwd": str(tmp_path)}})
        + "\n"
        + json.dumps({"type": "response_item", "payload": {"role": "user", "content": [{"text": "Refactor SQL loader"}]}})
        + "\n"
        + json.dumps({"type": "response_item", "payload": {"role": "assistant", "content": [{"text": "Ready to proceed?"}]}})
        + "\n",
        encoding="utf-8",
    )

    # 3. Simulated `codex` CLI handling both `exec --json` and `exec ... resume <thread_id> --json`
    fake_codex_impl = tmp_path / "fake_codex_impl.py"
    fake_codex_impl.write_text(
        "import json, sys\n"
        "argv = sys.argv[1:]\n"
        "prompt = argv[-1]\n"
        "if 'resume' in argv:\n"
        "    idx = argv.index('resume')\n"
        "    tid = argv[idx + 1]\n"
        "    print(json.dumps({'type': 'thread.started', 'thread_id': tid}), flush=True)\n"
        "    print(json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': f'Resumed {tid}: {prompt}'}}), flush=True)\n"
        "else:\n"
        "    print(json.dumps({'type': 'thread.started', 'thread_id': 'thr-live-99'}), flush=True)\n"
        "    print(json.dumps({'type': 'item.started', 'item': {'type': 'command_execution', 'command': 'ls'}}), flush=True)\n"
        "    print(json.dumps({'type': 'item.completed', 'item': {'type': 'command_execution', 'command': 'ls', 'aggregated_output': 'app.py', 'exit_code': 0}}), flush=True)\n"
        "    print(json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': f'Codex handled: {prompt}'}}), flush=True)\n"
        "print(json.dumps({'type': 'turn.completed'}), flush=True)\n",
        encoding="utf-8",
    )
    if sys.platform == "win32":
        fake_codex = tmp_path / "fake_codex.bat"
        fake_codex.write_text(f'@echo off\r\n"{sys.executable}" "{fake_codex_impl}" %*\r\n', encoding="utf-8")
    else:
        fake_codex = tmp_path / "fake_codex"
        fake_codex.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{fake_codex_impl}" "$@"\n', encoding="utf-8")
        fake_codex.chmod(fake_codex.stat().st_mode | stat.S_IEXEC)

    async def _noop_broadcast(_ev: dict) -> None:
        return None

    async def _no_live_sessions(_self: AgentManager, limit: int = 20) -> list[dict]:
        """Isolate the unit test from any live local Antigravity ConversationService."""
        return []

    monkeypatch.setattr(AgentManager, "_fetch_conversation_service_sessions", _no_live_sessions)

    async def _run_codex_flow() -> None:
        mgr = AgentManager(
            tmp_path,
            _noop_broadcast,
            codex_binary=str(fake_codex),
            brain_dir=tmp_path / "no_brain",
            codex_sessions_dir=tmp_path / "codex_sessions",
        )
        assert mgr.provider_available("codex") is True

        ext = await mgr.list_external_sessions()
        assert len(ext) == 1
        assert ext[0]["provider"] == "codex"
        assert ext[0]["conversation_id"] == "thr-local-77"
        assert ext[0]["needs_attention"] is True

        sess = await mgr.start_session(provider="codex", prompt="Inspect repo", cwd=str(tmp_path), mode="plan")
        assert sess.provider == "codex"
        assert sess._task is not None
        await sess._task
        assert sess.status == "idle"
        assert sess.conversation_id == "thr-live-99"
        assert any("Codex handled: Inspect repo" in str(e.get("text", "")) for e in sess.events)

        # Follow-up turn resumes the exact Codex thread_id
        await mgr.send_message(sess.id, "Now add tests")
        assert sess._task is not None
        await sess._task
        assert any("Resumed thr-live-99: Now add tests" in str(e.get("text", "")) for e in sess.events)

    asyncio.run(_run_codex_flow())


def test_google_workspace_connectors_and_token_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert extract_google_id("https://docs.google.com/spreadsheets/d/SHEET_123/edit#gid=0") == "SHEET_123"
    assert extract_google_id("https://drive.google.com/drive/folders/FOLDER_99") == "FOLDER_99"

    # Expired token triggers automatic refresh
    token_file = tmp_path / "google_token.json"
    token_file.write_text(
        json.dumps(
            {
                "access_token": "old-token",
                "refresh_token": "ref-xyz",
                "expires_at": int(time.time()) - 100,
                "client_id": "cid-1",
                "client_secret": "csec-1",
            }
        ),
        encoding="utf-8",
    )

    today_iso = date.today().isoformat()
    old_iso = (date.today() - timedelta(days=5)).isoformat()
    tasks_state = [
        {"id": "t1", "title": "Buy groceries #home", "status": "needsAction", "due": "2026-12-15T00:00:00.000Z"},
        {"id": "t2", "title": "File taxes", "status": "completed", "completed": f"{today_iso}T12:00:00.000Z"},
        {"id": "t_old", "title": "Old completed task", "status": "completed", "completed": f"{old_iso}T12:00:00.000Z"},
    ]

    class _MockResp:
        def __init__(self, data: dict) -> None:
            self._data = data

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return self._data

    class _MockGoogleClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self) -> "_MockGoogleClient":
            return self

        def __exit__(self, *args) -> None:
            return None

        def post(self, url: str, data=None, json=None, headers=None):
            if "oauth2.googleapis.com/token" in url:
                return _MockResp({"access_token": "fresh-token", "expires_in": 3600})
            if "/tasks" in url:
                new_task = {"id": "t3", "title": json["title"], "status": "needsAction", "due": json.get("due")}
                tasks_state.append(new_task)
                return _MockResp(new_task)
            raise AssertionError(f"Unexpected POST {url}")

        def get(self, url: str, headers=None, params=None):
            assert headers["Authorization"] == "Bearer fresh-token"
            if "tasks.googleapis.com" in url:
                return _MockResp({"items": list(tasks_state)})
            if "sheets.googleapis.com" in url:
                return _MockResp({"values": [["month", "spend"], ["Nov", "1200"], ["Dec", "1450.5"]]})
            if "docs.googleapis.com" in url:
                return _MockResp(
                    {
                        "title": "Weekly Plan",
                        "body": {
                            "content": [
                                {
                                    "paragraph": {
                                        "paragraphStyle": {"namedStyleType": "HEADING_2"},
                                        "elements": [{"textRun": {"content": "Goals\n"}}],
                                    }
                                },
                                {
                                    "paragraph": {
                                        "bullet": {"listId": "l1"},
                                        "elements": [{"textRun": {"content": "Finish Phase 2\n"}}],
                                    }
                                },
                            ]
                        },
                    }
                )
            if "drive/v3/files" in url:
                return _MockResp(
                    {
                        "files": [
                            {
                                "id": "f1",
                                "name": "Roadmap",
                                "mimeType": "application/vnd.google-apps.document",
                                "modifiedTime": "2026-12-10T10:30:00Z",
                                "webViewLink": "https://docs.google.com/document/d/f1/edit",
                                "owners": [{"displayName": "Alex"}],
                            }
                        ]
                    }
                )
            raise AssertionError(f"Unexpected GET {url}")

        def patch(self, url: str, headers=None, json=None):
            for t in tasks_state:
                if url.endswith(f"/{t['id']}"):
                    t.update(json)
                    return _MockResp(t)
            raise AssertionError(f"Task not found for PATCH {url}")

        def delete(self, url: str, headers=None):
            tasks_state[:] = [t for t in tasks_state if not url.endswith(f"/{t['id']}")]
            return _MockResp({})

    monkeypatch.setattr(httpx, "Client", _MockGoogleClient)

    # Refresh works and persists fresh token
    tok = get_google_access_token({"token_path": str(token_file)}, tmp_path)
    assert tok == "fresh-token"
    assert json.loads(token_file.read_text(encoding="utf-8"))["access_token"] == "fresh-token"

    # Google Tasks fetch + aging + add + toggle + delete
    gt_cfg = SourceConfig(type="google_tasks", token_path=str(token_file))
    p = fetch_source(gt_cfg, tmp_path)
    assert p.shape == "checklist"
    # Open task + task completed today are visible; 5-day-old completed task is hidden
    assert len(p.data) == 2
    assert p.meta["hidden_completed"] == 1
    assert p.data[0]["text"] == "Buy groceries"
    assert p.data[0]["tags"] == ["home"]
    assert p.data[0]["due"] == "2026-12-15"

    p_added = mutate_source(gt_cfg, "add", {"text": "Book flights @2026-12-20"}, tmp_path)
    assert len(p_added.data) == 3
    added_gt = next(i for i in p_added.data if i["due"] == "2026-12-20")
    assert added_gt["text"] == "Book flights"

    p_toggled = mutate_source(gt_cfg, "toggle", {"id": "t1", "done": True}, tmp_path)
    assert next(i for i in p_toggled.data if i["id"] == "t1")["done"] is True

    p_deleted = mutate_source(gt_cfg, "delete", {"id": "t3"}, tmp_path)
    assert len(p_deleted.data) == 2

    # Google Sheet
    gs_payload = fetch_source(
        SourceConfig(
            type="google_sheet",
            spreadsheet_id="https://docs.google.com/spreadsheets/d/SHEET_123/edit",
            range="Sheet1!A1:B3",
            token_path=str(token_file),
        ),
        tmp_path,
    )
    assert gs_payload.shape == "tabular"
    assert gs_payload.data == [{"month": "Nov", "spend": 1200}, {"month": "Dec", "spend": 1450.5}]

    # Google Doc
    gd_payload = fetch_source(
        SourceConfig(type="google_doc", document_id="DOC_1", token_path=str(token_file)),
        tmp_path,
    )
    assert gd_payload.shape == "markdown"
    doc = gd_payload.data["documents"][0]
    assert doc["name"] == "Weekly Plan"
    assert any(s["title"] == "Goals" for s in doc["sections"])

    # Google Drive
    drv_payload = fetch_source(
        SourceConfig(type="google_drive", token_path=str(token_file)),
        tmp_path,
    )
    assert drv_payload.shape == "tabular"
    assert drv_payload.data[0]["type"] == "Google Doc"
    assert drv_payload.data[0]["owner"] == "Alex"


def test_network_hosting_password_auth(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg_file = tmp_path / "dashboard.yaml"
    cfg_file.write_text(
        """
server:
  title: Home Dazzle
  network_access: true
  allowed_hosts: [127.0.0.1]
  db_path: .dazzle/cache.db
sources: {}
tabs:
  - name: Home
    panels:
      - title: Hello
        visual: { type: html, html: "<p>Secret Home View</p>" }
""",
        encoding="utf-8",
    )

    # Refuses to start unauthenticated when network_access: true and no password set
    monkeypatch.delenv("DAZZLE_PASSWORD", raising=False)
    with pytest.raises(ValueError, match="DAZZLE_PASSWORD"):
        create_app(cfg_file)

    # With DAZZLE_PASSWORD set in .env, enforces auth across HTTP & WebSocket
    (tmp_path / ".env").write_text("DAZZLE_PASSWORD=super-secret-lan-pw\n", encoding="utf-8")
    try:
        app = create_app(cfg_file)
        with _make_client(app) as client:
            # Unauthenticated browser request redirects to /login
            r_home = client.get("/", follow_redirects=False)
            assert r_home.status_code == 303
            assert r_home.headers["location"] == "/login"

            # Login page loads cleanly
            r_login_page = client.get("/login")
            assert r_login_page.status_code == 200
            assert "Home Dazzle" in r_login_page.text

            # Unauthenticated API returns 401
            assert client.get("/api/dashboard").status_code == 401

            # Unauthenticated WebSocket rejected
            with pytest.raises(WebSocketDisconnect):
                with client.websocket_connect("/ws"):
                    pass

            # Wrong password fails
            assert client.post("/api/auth/login", json={"password": "wrong"}).status_code == 401

            # Correct password sets HttpOnly session cookie
            r_ok = client.post("/api/auth/login", json={"password": "super-secret-lan-pw"})
            assert r_ok.status_code == 200

            # Now authenticated across UI, API, and WebSocket
            assert client.get("/").status_code == 200
            snap = client.get("/api/dashboard").json()
            assert snap["auth_enabled"] is True
            assert snap["title"] == "Home Dazzle"

            with client.websocket_connect("/ws") as ws:
                assert ws.receive_json() == {"type": "connected"}

            # Logout clears cookie and locks dashboard again
            assert client.post("/api/auth/logout").status_code == 200
            assert client.get("/api/dashboard").status_code == 401
    finally:
        monkeypatch.delenv("DAZZLE_PASSWORD", raising=False)


def test_graceful_exit_closes_open_websockets(tmp_path: Path) -> None:
    """Verify _DazzleServer.handle_exit closes active WebSocket subscribers before Uvicorn waits."""
    import signal
    import uvicorn

    cfg_file = tmp_path / "dashboard.yaml"
    cfg_file.write_text(
        """
server:
  title: Graceful Shutdown Test
  db_path: cache.db
sources: {}
tabs:
  - name: Main
    grid: { rows: 1, cols: 1 }
    panels:
      - title: Note
        visual: { type: html, html: "<p>ok</p>" }
""",
        encoding="utf-8",
    )
    app = create_app(cfg_file)
    server = _DazzleServer(uvicorn.Config(app), app.state.engine)
    with _make_client(app) as client:
        with client.websocket_connect("/ws") as ws:
            assert ws.receive_json() == {"type": "connected"}
            server.handle_exit(signal.SIGINT, None)
            assert server.should_exit is True
            assert app.state.engine.is_shutting_down is True
            # Server sends close frame (1001 Going Away) promptly instead of hanging until timeout.
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws.receive_json()
            assert exc_info.value.code == 1001


def test_yaml_editor_round_trip_preserves_comments_env_bom_crlf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify round-trip YAML patching preserves comments, ${ENV_VAR}, BOM, and CRLF."""
    import yaml

    monkeypatch.setenv("SECRET_TOKEN", "expanded-secret-value")
    (tmp_path / "metrics.csv").write_text("day,tickets\nMon,5\nTue,8\n", encoding="utf-8")
    (tmp_path / "notes.md").write_text("# Notes\nHello\n", encoding="utf-8")

    raw_crlf = (
        "# Top file header comment\r\n"
        "server:\r\n"
        "  title: Dazzle\r\n"
        "  network_access: false  # Keep private on localhost\r\n"
        "  db_path: cache.db\r\n"
        "\r\n"
        "sources:\r\n"
        "  # CSV metrics source\r\n"
        "  metrics:\r\n"
        "    type: file\r\n"
        "    path: metrics.csv\r\n"
        "    watch: true\r\n"
        "\r\n"
        "  # API source using env secret\r\n"
        "  api_feed:\r\n"
        "    type: http_json\r\n"
        "    url: \"https://example.com/data\"\r\n"
        "    headers:\r\n"
        "      Authorization: \"Bearer ${SECRET_TOKEN}\"\r\n"
        "\r\n"
        "  # --- Commented-out future examples ---\r\n"
        "  # future_sql:\r\n"
        "  #   type: sql\r\n"
        "\r\n"
        "tabs:\r\n"
        "  # Primary overview tab\r\n"
        "  - name: Overview\r\n"
        "    grid: { rows: 2, cols: 2 }\r\n"
        "    panels:\r\n"
        "      - title: Ticket Chart\r\n"
        "        source: metrics\r\n"
        "        visual:\r\n"
        "          type: chart\r\n"
        "          chart_type: line\r\n"
        "          x: day\r\n"
        "          y: [tickets]\r\n"
        "\r\n"
        "      - title: Quick HTML\r\n"
        "        visual:\r\n"
        "          type: html\r\n"
        "          html: |\r\n"
        "            <div>Line 1</div>\r\n"
        "            <div>Line 2</div>\r\n"
    )
    cfg_file = tmp_path / "dashboard.yaml"
    cfg_file.write_bytes(b"\xef\xbb\xbf" + raw_crlf.encode("utf-8"))

    loaded_raw, has_bom, eol = read_raw_yaml_file(cfg_file)
    assert has_bom is True
    assert eol == "\r\n"

    parsed = yaml.safe_load(loaded_raw)
    # Reorder panels and add a new source while leaving existing sources untouched.
    next_tabs = list(parsed["tabs"])
    next_tabs[0]["panels"] = list(reversed(next_tabs[0]["panels"]))
    next_sources = dict(parsed["sources"])
    next_sources["notes"] = {"type": "markdown_file", "path": "notes.md", "watch": True}

    updated = update_dashboard_yaml(loaded_raw, sources=next_sources, tabs=next_tabs)
    atomic_write_text(cfg_file, updated, has_bom=has_bom, eol=eol)

    final_bytes = cfg_file.read_bytes()
    assert final_bytes.startswith(b"\xef\xbb\xbf")
    final_text = final_bytes.decode("utf-8-sig")
    assert "\r\n" in final_text
    assert "# Top file header comment" in final_text
    assert "network_access: false  # Keep private on localhost" in final_text
    assert "# CSV metrics source" in final_text
    assert "# --- Commented-out future examples ---" in final_text
    assert "# Primary overview tab" in final_text
    assert "${SECRET_TOKEN}" in final_text
    assert "expanded-secret-value" not in final_text
    assert "grid: {rows: 2, cols: 2}" in final_text or "grid: { rows: 2, cols: 2 }" in final_text
    assert "html: |" in final_text

    reloaded_cfg, _ = load_config(cfg_file)
    assert reloaded_cfg.tabs[0].panels[0].title == "Quick HTML"
    assert reloaded_cfg.tabs[0].panels[1].title == "Ticket Chart"
    assert reloaded_cfg.sources["api_feed"].extra_params()["headers"]["Authorization"] == "Bearer expanded-secret-value"
    assert "notes" in reloaded_cfg.sources


def test_visual_editor_api_crud_validation_and_reload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise GET/PUT /api/config/editor, PUT /api/config/raw, and POST /api/config/test-source."""
    monkeypatch.setenv("MY_API_KEY", "secret-key-999")
    (tmp_path / "metrics.csv").write_text("date,open_tickets,closed_tickets\n2026-12-10,5,3\n", encoding="utf-8")
    (tmp_path / "extra.csv").write_text("item,qty\nServers,4\n", encoding="utf-8")

    cfg_file = tmp_path / "dashboard.yaml"
    cfg_file.write_text(
        """# Editor API test config
server:
  title: Editor Test
  db_path: cache.db

sources:
  # Primary CSV metrics
  metrics:
    type: file
    path: metrics.csv
    watch: true

  api_stub:
    type: http_json
    url: "https://example.invalid/${MY_API_KEY}"

tabs:
  - name: Main
    grid: { rows: 2, cols: 2 }
    panels:
      - title: Metrics Table
        source: metrics
        visual:
          type: table
""",
        encoding="utf-8",
    )

    app = create_app(cfg_file)
    with _make_client(app) as client:
        # Static editor assets & HTML hook
        html_resp = client.get("/")
        assert html_resp.status_code == 200
        assert "edit-mode-btn" in html_resp.text
        assert client.get("/static/editor.js").status_code == 200
        assert client.get("/static/editor.css").status_code == 200

        # GET /api/config/editor returns unexpanded ${ENV_VAR} and discovered fields
        ed = client.get("/api/config/editor")
        assert ed.status_code == 200
        ed_data = ed.json()
        assert ed_data["sources"]["api_stub"]["url"] == "https://example.invalid/${MY_API_KEY}"
        assert "secret-key-999" not in ed_data["raw_yaml"]
        assert set(ed_data["source_fields"]["metrics"]) == {"date", "open_tickets", "closed_tickets"}

        # POST /api/config/test-source (valid + invalid)
        test_ok = client.post(
            "/api/config/test-source",
            json={"config": {"type": "file", "path": "extra.csv"}},
        )
        assert test_ok.status_code == 200
        assert test_ok.json()["status"] == "ok"
        assert test_ok.json()["fields"] == ["item", "qty"]
        assert test_ok.json()["row_count"] == 1

        test_err = client.post(
            "/api/config/test-source",
            json={"config": {"type": "file", "path": "missing.csv"}},
        )
        assert test_err.status_code == 200
        assert test_err.json()["status"] == "error"

        # PUT /api/config/editor: add source, add tab, add panel, rename source
        next_sources = dict(ed_data["sources"])
        next_sources["inventory"] = {"type": "file", "path": "extra.csv"}
        next_tabs = list(ed_data["tabs"])
        next_tabs.append(
            {
                "name": "Inventory",
                "grid": {"rows": 1, "cols": 2},
                "panels": [
                    {"title": "Inventory Table", "source": "inventory", "visual": {"type": "table"}},
                    {"title": "Quick Note", "visual": {"type": "html", "html": "<p>Hi</p>"}},
                ],
            }
        )
        put_ok = client.put("/api/config/editor", json={"sources": next_sources, "tabs": next_tabs})
        assert put_ok.status_code == 200
        snap = put_ok.json()["snapshot"]
        assert [t["name"] for t in snap["tabs"]] == ["Main", "Inventory"]
        assert "# Editor API test config" in cfg_file.read_text(encoding="utf-8")
        assert "${MY_API_KEY}" in cfg_file.read_text(encoding="utf-8")

        # Invalid update (unknown source reference) returns 400 and leaves disk untouched
        before_bad = cfg_file.read_text(encoding="utf-8")
        bad_tabs = list(next_tabs)
        bad_tabs[0] = {
            "name": "Main",
            "grid": {"rows": 2, "cols": 2},
            "panels": [{"title": "Broken", "source": "does_not_exist", "visual": {"type": "table"}}],
        }
        put_bad = client.put("/api/config/editor", json={"tabs": bad_tabs})
        assert put_bad.status_code == 400
        assert cfg_file.read_text(encoding="utf-8") == before_bad

        # PUT /api/config/raw: invalid YAML rejected cleanly, valid YAML saved & reloaded
        raw_bad = client.put("/api/config/raw", json={"raw_yaml": "tabs: [unclosed"})
        assert raw_bad.status_code == 400
        assert cfg_file.read_text(encoding="utf-8") == before_bad

        updated_raw = before_bad.replace("title: Editor Test", "title: Editor Test Updated")
        raw_ok = client.put("/api/config/raw", json={"raw_yaml": updated_raw})
        assert raw_ok.status_code == 200
        assert client.get("/api/dashboard").json()["title"] == "Editor Test Updated"


def test_visual_editor_protected_in_network_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Confirm /api/config/* routes require session auth when network_access is true."""
    monkeypatch.setenv("DAZZLE_PASSWORD", "lan-editor-secret")
    cfg_file = tmp_path / "dashboard.yaml"
    cfg_file.write_text(
        """
server:
  title: Locked Editor
  network_access: true
  allowed_hosts: [127.0.0.1]
  db_path: cache.db
sources: {}
tabs:
  - name: Main
    grid: { rows: 1, cols: 1 }
    panels:
      - title: Note
        visual: { type: html, html: "<p>Locked</p>" }
""",
        encoding="utf-8",
    )
    app = create_app(cfg_file)
    try:
        with _make_client(app) as client:
            assert client.get("/api/config/editor").status_code == 401
            assert client.put("/api/config/editor", json={"tabs": []}).status_code == 401
            assert client.put("/api/config/raw", json={"raw_yaml": "server: {}"}).status_code == 401
            assert client.post("/api/config/test-source", json={"config": {"type": "shell", "command": "echo hi"}}).status_code == 401

            assert client.post("/api/auth/login", json={"password": "lan-editor-secret"}).status_code == 200
            assert client.get("/api/config/editor").status_code == 200
    finally:
        monkeypatch.delenv("DAZZLE_PASSWORD", raising=False)


def test_reload_config_skips_redundant_refetch_for_unchanged_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Confirm layout-only edits reload tabs immediately without re-fetching unchanged cached sources."""
    import dazzle.engine as engine_mod

    fetch_counts = {"s1": 0, "s2": 0}
    real_fetch = engine_mod.fetch_source

    def counted_fetch(source_cfg: SourceConfig, base_dir: Path) -> SourcePayload:
        path_name = str(source_cfg.extra_params().get("path", ""))
        if "s1.csv" in path_name:
            fetch_counts["s1"] += 1
        elif "s2.csv" in path_name:
            fetch_counts["s2"] += 1
        return real_fetch(source_cfg, base_dir)

    monkeypatch.setattr(engine_mod, "fetch_source", counted_fetch)

    (tmp_path / "s1.csv").write_text("k,v\na,1\n", encoding="utf-8")
    (tmp_path / "s2.csv").write_text("k,v\nb,2\n", encoding="utf-8")
    cfg_file = tmp_path / "dashboard.yaml"
    cfg_file.write_text(
        """
server:
  title: Smart Reload Test
  db_path: cache.db
sources:
  s1:
    type: file
    path: s1.csv
tabs:
  - name: Main
    grid: { rows: 1, cols: 2 }
    panels:
      - title: S1 Table
        source: s1
        visual: { type: table }
""",
        encoding="utf-8",
    )

    app = create_app(cfg_file)
    with _make_client(app) as client:
        assert fetch_counts["s1"] == 1
        assert fetch_counts["s2"] == 0

        # Layout-only change: rename tab and adjust grid without modifying s1.
        ed = client.get("/api/config/editor").json()
        tabs = list(ed["tabs"])
        tabs[0]["name"] = "Renamed Main"
        assert client.put("/api/config/editor", json={"tabs": tabs}).status_code == 200
        assert fetch_counts["s1"] == 1

        # Adding a brand-new source s2 fetches s2 immediately while still skipping s1.
        sources = dict(ed["sources"])
        sources["s2"] = {"type": "file", "path": "s2.csv"}
        tabs[0]["panels"].append({"title": "S2 Table", "source": "s2", "visual": {"type": "table"}})
        assert client.put("/api/config/editor", json={"sources": sources, "tabs": tabs}).status_code == 200
        time.sleep(0.1)
        assert fetch_counts["s1"] == 1
        assert fetch_counts["s2"] == 1


def test_agy_cli_transcript_parsing_multi_dir_and_external_detail_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify multi-dir agy transcript discovery, real JSONL parsing, and /api/agent/external."""
    cli_brain = tmp_path / "antigravity-cli" / "brain"
    legacy_brain = tmp_path / "antigravity" / "brain"

    # 1. Recent active CLI session mid-tool-call
    active_dir = cli_brain / "conv-cli-active" / ".system_generated" / "logs"
    active_dir.mkdir(parents=True)
    active_transcript = active_dir / "transcript.jsonl"
    active_transcript.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "step_index": 0,
                        "source": "USER_EXPLICIT",
                        "type": "USER_INPUT",
                        "status": "DONE",
                        "created_at": "2026-12-13T22:46:36Z",
                        "content": "<USER_REQUEST>\nFix the stock watchlist chart\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nignored\n</ADDITIONAL_METADATA>",
                    }
                ),
                json.dumps(
                    {
                        "step_index": 1,
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "status": "DONE",
                        "model": "gemini-4-neon-high",
                        "created_at": "2026-12-13T22:46:37Z",
                        "input_tokens": 12000,
                        "output_tokens": 850,
                        "cache_read_tokens": 90000,
                        "thinking": "Inspecting plugin code first.",
                        "tool_calls": [{"name": "read_file", "args": {"Path": "plugins/example_chart.py"}}],
                    }
                ),
                json.dumps(
                    {
                        "step_index": 2,
                        "source": "MODEL",
                        "type": "GENERIC",
                        "status": "DONE",
                        "created_at": "2026-12-13T22:46:38Z",
                        "content": "Created At: 2026-12-13T22:46:38Z\nCompleted At: 2026-12-13T22:46:39Z\nShowing lines 1-20",
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    # 2. Older legacy session with completed reply + trailing GENERIC noise earlier in the log
    old_dir = legacy_brain / "conv-legacy-old" / ".system_generated" / "logs"
    old_dir.mkdir(parents=True)
    old_transcript = old_dir / "transcript.jsonl"
    old_transcript.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "step_index": 0,
                        "source": "USER_EXPLICIT",
                        "type": "USER_INPUT",
                        "status": "DONE",
                        "content": "<USER_REQUEST>\nWhere is the SQLite DB stored?\n</USER_REQUEST>",
                    }
                ),
                json.dumps(
                    {
                        "step_index": 1,
                        "source": "MODEL",
                        "type": "GENERIC",
                        "status": "DONE",
                        "content": "Created At: 2026-11-30T03:33:20Z\nCompleted At: 2026-11-30T03:33:24Z\nraw output",
                    }
                ),
                json.dumps(
                    {
                        "step_index": 2,
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "status": "DONE",
                        "model": "gemini-4-neon-medium",
                        "content": "It is stored in .dazzle/cache.db. Would you like to move it?",
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    # Age the legacy file by 2 days so sorting and stale-status handling are exercised.
    old_mtime = time.time() - 172800
    os.utime(old_transcript, (old_mtime, old_mtime))

    async def _no_live_sessions(_self: AgentManager, limit: int = 20) -> list[dict]:
        """Isolate test from any live local Antigravity ConversationService."""
        return []

    monkeypatch.setattr(AgentManager, "_fetch_conversation_service_sessions", _no_live_sessions)

    cfg_file = tmp_path / "dashboard.yaml"
    cfg_file.write_text(
        "tabs:\n  - name: Overview\n    panels:\n      - title: AI Monitor\n        visual: { type: agent_monitor }\n",
        encoding="utf-8",
    )
    app = create_app(cfg_file)
    app.state.engine.agent_manager._brain_dirs = [cli_brain, legacy_brain]
    app.state.engine.agent_manager._codex_sessions_dir = tmp_path / "no_codex"

    with _make_client(app) as client:
        st = client.get("/api/agent/status?include_external=true").json()
        ext = st["external_sessions"]
        assert [s["id"] for s in ext] == ["conv-cli-active", "conv-legacy-old"]

        # Active CLI session: clean title, running status, tool progress preview (no Created At noise).
        s0 = ext[0]
        assert s0["title"] == "Fix the stock watchlist chart"
        assert s0["status"] == "running"
        assert s0["turn_count"] == 1
        assert s0["model"] == "gemini-4-neon-high"
        assert s0["preview"] == "Running tool: read_file"
        assert s0["usage"] == {
            "input_tokens": 12000,
            "output_tokens": 850,
            "cache_read_tokens": 90000,
            "total_tokens": 12850,
        }

        # Legacy session: clean title, waiting_input from trailing '?', assistant reply preview.
        s1 = ext[1]
        assert s1["title"] == "Where is the SQLite DB stored?"
        assert s1["status"] == "waiting_input"
        assert s1["needs_attention"] is True
        assert "cache.db" in s1["preview"]
        assert "Created At:" not in s1["preview"]

        # External detail API returns full normalized events and strips Created At headers.
        det = client.get("/api/agent/external/conv-cli-active").json()
        assert det["id"] == "conv-cli-active"
        assert [e["kind"] for e in det["events"]] == ["user", "thought", "tool_call", "tool_result"]
        assert det["events"][0]["text"] == "Fix the stock watchlist chart"
        assert det["events"][2]["name"] == "read_file"
        assert det["events"][3]["text"] == "Showing lines 1-20"
        assert det["truncated"] is False

        # max_events caps response cleanly and sets truncated=True.
        det_cap = client.get("/api/agent/external/conv-cli-active?max_events=2").json()
        assert len(det_cap["events"]) == 2
        assert det_cap["total_events"] == 4
        assert det_cap["truncated"] is True

        # Unknown or unsafe session IDs return 404.
        assert client.get("/api/agent/external/does-not-exist").status_code == 404
        assert client.get("/api/agent/external/..secret").status_code == 404


def test_agent_quota_usage_endpoint_and_midturn_transcript_tail(tmp_path: Path) -> None:
    """Verify `/api/agent/usage` quota endpoint and mid-turn `transcript.jsonl` streaming."""
    brain_dir = tmp_path / "brain"
    conv_id = "conv-tail-live"
    log_dir = brain_dir / conv_id / ".system_generated" / "logs"
    log_dir.mkdir(parents=True)
    transcript = log_dir / "transcript.jsonl"
    transcript.write_text("", encoding="utf-8")

    # Fake agy CLI supporting both `usage --json` and `--output-format stream-json --print=...`
    # where intermediate tool calls are written to transcript.jsonl before stdout emits `result`.
    fake_script = tmp_path / "fake_agy_usage.py"
    fake_script.write_text(
        "import json, pathlib, sys, time\n"
        "args = sys.argv[1:]\n"
        "if args and args[0] == 'usage':\n"
        "    print(json.dumps({'status': 'SUCCESS', 'command': {'name': 'usage', 'data': {\n"
        "        'description': 'Shared model limits',\n"
        "        'groups': [\n"
        "            {'name': 'Gemini Models', 'description': 'Gemini 4 family', 'buckets': [\n"
        "                {'id': 'gemini-weekly', 'name': 'Weekly Limit Remaining', 'window': 'weekly',\n"
        "                 'remaining_fraction': 0.8197, 'reset_time': '2026-12-15T03:43:12Z'},\n"
        "                {'id': 'gemini-5h', 'name': 'Five Hour Limit Remaining', 'window': '5h',\n"
        "                 'remaining_fraction': 0.7085, 'reset_time': '2026-12-14T03:16:30Z'},\n"
        "            ]},\n"
        "            {'name': 'Claude and GPT models', 'buckets': [\n"
        "                {'id': '3p-weekly', 'name': 'Weekly Limit Remaining', 'window': 'weekly', 'remaining_fraction': 1},\n"
        "            ]},\n"
        "        ],\n"
        "    }}}))\n"
        "    sys.exit(0)\n"
        "print(json.dumps({'type': 'init', 'conversation_id': 'conv-tail-live'}), flush=True)\n"
        f"tp = pathlib.Path({str(transcript)!r})\n"
        "tp.write_text(json.dumps({'type': 'PLANNER_RESPONSE', 'model': 'gemini-4-neon-high', "
        "'input_tokens': 500, 'output_tokens': 120, "
        "'tool_calls': [{'name': 'read_file', 'args': {'Path': 'README.md'}}]}) + '\\n', encoding='utf-8')\n"
        "time.sleep(1.6)\n"
        "print(json.dumps({'type': 'result', 'result': {'conversation_id': 'conv-tail-live', "
        "'status': 'SUCCESS', 'response': 'All done!', 'num_turns': 1, "
        "'usage': {'input_tokens': 500, 'output_tokens': 120, 'total_tokens': 620}}}), flush=True)\n",
        encoding="utf-8",
    )
    if sys.platform == "win32":
        fake_agy = tmp_path / "fake_agy_usage.bat"
        fake_agy.write_text(f'@echo off\r\n"{sys.executable}" "{fake_script}" %*\r\n', encoding="utf-8")
    else:
        fake_agy = tmp_path / "fake_agy_usage"
        fake_agy.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{fake_script}" "$@"\n', encoding="utf-8")
        fake_agy.chmod(fake_agy.stat().st_mode | stat.S_IEXEC)

    cfg_file = tmp_path / "dashboard.yaml"
    cfg_file.write_text(
        "tabs:\n  - name: Agent\n    panels:\n      - title: Agent\n        visual: { type: agent }\n",
        encoding="utf-8",
    )
    app = create_app(cfg_file)
    app.state.engine.agent_manager._explicit_binaries["agy"] = str(fake_agy)
    app.state.engine.agent_manager._brain_dirs = [brain_dir]

    with _make_client(app) as client:
        # 1. Account quota endpoint parses `command.data.groups` into clean bar-chart buckets.
        q = client.get("/api/agent/usage?refresh=true").json()
        assert q["available"] is True
        assert q["description"] == "Shared model limits"
        assert len(q["groups"]) == 2
        assert q["groups"][0]["name"] == "Gemini Models"
        assert q["groups"][0]["buckets"][0]["label"] == "Weekly"
        assert q["groups"][0]["buckets"][0]["remaining_pct"] == 82.0
        assert q["groups"][0]["buckets"][1]["label"] == "5-Hour"
        assert q["groups"][0]["buckets"][1]["remaining_pct"] == 70.9
        assert q["groups"][1]["buckets"][0]["remaining_pct"] == 100.0

    # 2. Managed turn streams mid-turn transcript tool_call BEFORE final stdout result arrives.
    seen_events: list[dict] = []

    async def _broadcast(ev: dict) -> None:
        if ev.get("type") == "agent_event":
            seen_events.append(ev["event"])

    async def _run() -> None:
        mgr = AgentManager(
            tmp_path,
            _broadcast,
            agy_binary=str(fake_agy),
            brain_dir=brain_dir,
            codex_sessions_dir=tmp_path / "no_codex",
        )
        sess = await mgr.start_session(prompt="Check README", cwd=str(tmp_path))
        assert sess._task is not None
        await sess._task
        kinds = [e["kind"] for e in seen_events]
        assert "tool_call" in kinds
        assert "result" in kinds
        assert kinds.index("tool_call") < kinds.index("result")
        assert sess.usage["total_tokens"] == 620
        assert sess.turn_started_at is None

    asyncio.run(_run())


def test_agent_permission_denial_surfaces_attention_banner_on_fast_exit(tmp_path: Path) -> None:
    """Verify headless permission denials in transcript.jsonl surface clearly instead of 'Turn completed.'."""
    brain_dir = tmp_path / "brain"
    conv_id = "conv-perm-denied"
    log_dir = brain_dir / conv_id / ".system_generated" / "logs"
    log_dir.mkdir(parents=True)
    transcript = log_dir / "transcript.jsonl"
    transcript.write_text("", encoding="utf-8")

    # Fake agy exits 0 quickly after recording a GENERIC ERROR with `"error": "permission check failed..."`
    # and no final `result` text on stdout (matching headless `git push` denial).
    fake_script = tmp_path / "fake_agy_denied.py"
    fake_script.write_text(
        "import json, pathlib, sys\n"
        "print(json.dumps({'type': 'init', 'conversation_id': 'conv-perm-denied'}), flush=True)\n"
        f"tp = pathlib.Path({str(transcript)!r})\n"
        "tp.write_text(json.dumps({'step_index': 2, 'type': 'GENERIC', 'status': 'ERROR', "
        "'error': 'permission check failed for unsandboxed \"git push\": user denied permission'}) + '\\n', encoding='utf-8')\n",
        encoding="utf-8",
    )
    if sys.platform == "win32":
        fake_agy = tmp_path / "fake_agy_denied.bat"
        fake_agy.write_text(f'@echo off\r\n"{sys.executable}" "{fake_script}" %*\r\n', encoding="utf-8")
    else:
        fake_agy = tmp_path / "fake_agy_denied"
        fake_agy.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{fake_script}" "$@"\n', encoding="utf-8")
        fake_agy.chmod(fake_agy.stat().st_mode | stat.S_IEXEC)

    async def _noop(_ev: dict) -> None:
        pass

    async def _run() -> None:
        mgr = AgentManager(
            tmp_path,
            _noop,
            agy_binary=str(fake_agy),
            brain_dir=brain_dir,
            codex_sessions_dir=tmp_path / "no_codex",
        )
        sess = await mgr.start_session(prompt="Push to GitHub", cwd=str(tmp_path))
        assert sess._task is not None
        await sess._task
        assert sess.status == "waiting_input"
        assert sess.needs_attention is True
        attention_evs = [e for e in sess.events if e["kind"] == "attention"]
        assert len(attention_evs) == 1
        assert "git push" in attention_evs[0]["text"]
        assert not any("Turn completed." in str(e.get("text", "")) for e in sess.events)

        # External transcript scanner also flags the session as waiting_input with a clear preview.
        ext = await mgr.list_external_sessions()
        assert ext[0]["status"] == "waiting_input"
        assert ext[0]["needs_attention"] is True
        assert "git push" in ext[0]["preview"]

    asyncio.run(_run())


def test_agent_deduplicates_reply_when_stdout_result_beats_transcript_drain(tmp_path: Path) -> None:
    """Verify final reply is not duplicated when stdout emits `result` before final transcript drain."""
    brain_dir = tmp_path / "brain"
    conv_id = "conv-dedup-race"
    log_dir = brain_dir / conv_id / ".system_generated" / "logs"
    log_dir.mkdir(parents=True)
    transcript = log_dir / "transcript.jsonl"
    transcript.write_text("", encoding="utf-8")

    # Fast-exiting fake agy writes the same final response to both stdout (`result`) and
    # transcript.jsonl (`PLANNER_RESPONSE`) so stdout finishes before the 1.25s tailer wakes up.
    fake_script = tmp_path / "fake_agy_dedup.py"
    fake_script.write_text(
        "import json, pathlib, sys\n"
        "reply = 'Awesome—everything is synced cleanly!'\n"
        "print(json.dumps({'type': 'init', 'conversation_id': 'conv-dedup-race'}), flush=True)\n"
        f"tp = pathlib.Path({str(transcript)!r})\n"
        "tp.write_text(json.dumps({'step_index': 1, 'type': 'PLANNER_RESPONSE', 'status': 'DONE', "
        "'content': reply}) + '\\n', encoding='utf-8')\n"
        "print(json.dumps({'type': 'result', 'result': {'conversation_id': 'conv-dedup-race', "
        "'status': 'SUCCESS', 'response': reply, 'num_turns': 1}}), flush=True)\n",
        encoding="utf-8",
    )
    if sys.platform == "win32":
        fake_agy = tmp_path / "fake_agy_dedup.bat"
        fake_agy.write_text(f'@echo off\r\n"{sys.executable}" "{fake_script}" %*\r\n', encoding="utf-8")
    else:
        fake_agy = tmp_path / "fake_agy_dedup"
        fake_agy.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{fake_script}" "$@"\n', encoding="utf-8")
        fake_agy.chmod(fake_agy.stat().st_mode | stat.S_IEXEC)

    async def _noop(_ev: dict) -> None:
        pass

    async def _run() -> None:
        mgr = AgentManager(
            tmp_path,
            _noop,
            agy_binary=str(fake_agy),
            brain_dir=brain_dir,
            codex_sessions_dir=tmp_path / "no_codex",
        )
        sess = await mgr.start_session(prompt="Say hello", cwd=str(tmp_path))
        assert sess._task is not None
        await sess._task
        replies = [e for e in sess.events if e["kind"] in {"assistant", "result"}]
        assert len(replies) == 1
        assert replies[0]["text"] == "Awesome—everything is synced cleanly!"

    asyncio.run(_run())


def test_google_doc_and_markdown_html_sanitization_and_csp(tmp_path: Path) -> None:
    """Verify Google Docs escape raw HTML, Markdown sanitizes unsafe markup, and CSP header is sent."""
    from dazzle.sources.file import render_markdown_html
    from dazzle.sources.google import _google_doc_to_markdown

    doc_json = {
        "body": {
            "content": [
                {
                    "paragraph": {
                        "elements": [
                            {"textRun": {"content": "Hello <img src=x onerror=alert(1)> & <script>alert(2)</script>\n"}}
                        ]
                    }
                },
                {
                    "table": {
                        "tableRows": [
                            {
                                "tableCells": [
                                    {"content": [{"paragraph": {"elements": [{"textRun": {"content": "Header"}}]}}]}
                                ]
                            },
                            {
                                "tableCells": [
                                    {
                                        "content": [
                                            {
                                                "paragraph": {
                                                    "elements": [
                                                        {"textRun": {"content": "<svg onload=alert(3)>"}}
                                                    ]
                                                }
                                            }
                                        ]
                                    }
                                ]
                            },
                        ]
                    }
                },
            ]
        }
    }
    md_text = _google_doc_to_markdown(doc_json)
    rendered = render_markdown_html(md_text)
    assert "<img" not in rendered
    assert "<script" not in rendered
    assert "<svg" not in rendered
    assert "&lt;img src=x onerror=alert(1)&gt;" in rendered
    assert "&lt;script&gt;alert(2)&lt;/script&gt;" in rendered
    assert "&lt;svg onload=alert(3)&gt;" in rendered

    # Local Markdown files are also sanitized via nh3 (strips scripts, event handlers, javascript:/data: links).
    md_file = tmp_path / "notes.md"
    md_file.write_text(
        "# Notes\n\n"
        "<script>alert(1)</script>\n"
        "<img src=\"x\" onerror=\"alert(2)\">\n"
        "[bad](javascript:alert(3)) [data](data:text/html,hi) [good](https://example.com)\n",
        encoding="utf-8",
    )
    md_payload = fetch_source(SourceConfig(type="markdown_file", path=str(md_file)), tmp_path)
    doc_html = md_payload.data["documents"][0]["html"]
    assert "<script" not in doc_html
    assert "onerror" not in doc_html
    assert "javascript:" not in doc_html
    assert "data:text/html" not in doc_html
    assert 'href="https://example.com"' in doc_html

    # Plain-text fallback escapes HTML inside <pre>.
    txt_file = tmp_path / "plain.txt"
    txt_file.write_text("<script>alert(4)</script>", encoding="utf-8")
    txt_payload = fetch_source(SourceConfig(type="file", path=str(txt_file)), tmp_path)
    assert "<script>" not in txt_payload.data["documents"][0]["html"]
    assert "&lt;script&gt;alert(4)&lt;/script&gt;" in txt_payload.data["documents"][0]["html"]

    # Responses carry strict script-src 'self' CSP and nosniff headers.
    cfg_file = tmp_path / "dashboard.yaml"
    cfg_file.write_text("server:\n  title: CSP Test\nsources: {}\ntabs: []\n", encoding="utf-8")
    app = create_app(cfg_file)
    with _make_client(app) as client:
        resp = client.get("/")
        assert resp.status_code == 200
        csp = resp.headers.get("content-security-policy", "")
        assert "script-src 'self'" in csp
        assert "object-src 'none'" in csp
        assert resp.headers.get("x-content-type-options") == "nosniff"


def test_google_oauth_scope_parsing_and_least_privilege_defaults() -> None:
    """Verify Google OAuth defaults to tasks only and uses drive.metadata.readonly for drive."""
    from dazzle.sources.google import DEFAULT_GOOGLE_SCOPES, GOOGLE_SCOPE_ALIASES, parse_google_scopes

    assert DEFAULT_GOOGLE_SCOPES == ["https://www.googleapis.com/auth/tasks"]
    assert parse_google_scopes(None) == ["https://www.googleapis.com/auth/tasks"]
    assert parse_google_scopes("drive") == ["https://www.googleapis.com/auth/drive.metadata.readonly"]
    assert "https://www.googleapis.com/auth/drive.readonly" not in GOOGLE_SCOPE_ALIASES.values()

    all_scopes = parse_google_scopes("all")
    assert all_scopes == [
        "https://www.googleapis.com/auth/tasks",
        "https://www.googleapis.com/auth/documents.readonly",
        "https://www.googleapis.com/auth/spreadsheets.readonly",
        "https://www.googleapis.com/auth/drive.metadata.readonly",
    ]
    assert parse_google_scopes("tasks,docs,tasks") == [
        "https://www.googleapis.com/auth/tasks",
        "https://www.googleapis.com/auth/documents.readonly",
    ]
    assert parse_google_scopes("tasks_readonly,https://www.googleapis.com/auth/calendar.readonly") == [
        "https://www.googleapis.com/auth/tasks.readonly",
        "https://www.googleapis.com/auth/calendar.readonly",
    ]
    with pytest.raises(ValueError, match="Unknown Google scope"):
        parse_google_scopes("bogus")


def test_host_origin_and_csrf_protections(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify TrustedHostMiddleware, WebSocket Origin validation, allowed_hosts, and X-Dazzle CSRF guard."""
    # 1. Localhost mode rejects foreign Host headers (DNS rebinding), foreign WS Origins,
    #    and mutating /api/* calls missing X-Dazzle: 1.
    cfg_file = tmp_path / "dashboard.yaml"
    cfg_file.write_text("server:\n  title: Host Guard\nsources: {}\ntabs: []\n", encoding="utf-8")
    app = create_app(cfg_file)

    with TestClient(app, base_url="http://evil.example:8000") as evil_client:
        resp = evil_client.get("/api/dashboard")
        assert resp.status_code == 400
        assert "Invalid host header" in resp.text

    with TestClient(app, base_url="http://127.0.0.1:8000") as no_csrf_client:
        # Read endpoints do not require X-Dazzle.
        assert no_csrf_client.get("/api/dashboard").status_code == 200
        # Mutating /api/* endpoints require X-Dazzle: 1.
        assert no_csrf_client.post("/api/refresh").status_code == 403
        assert no_csrf_client.put("/api/config/raw", json={"raw_yaml": "server: {}"}).status_code == 403
        # With X-Dazzle: 1, mutating call succeeds.
        assert no_csrf_client.post("/api/refresh", headers={"X-Dazzle": "1"}).status_code == 200

        # WebSocket accepts matching localhost Origin and rejects foreign Origin.
        with no_csrf_client.websocket_connect("ws://127.0.0.1:8000/ws", headers={"Origin": "http://127.0.0.1:8000"}) as ws:
            assert ws.receive_json() == {"type": "connected"}
        with pytest.raises(WebSocketDisconnect) as exc_info:
            with no_csrf_client.websocket_connect("ws://127.0.0.1:8000/ws", headers={"Origin": "http://evil.example"}):
                pass
        assert exc_info.value.code == 4403

    # 2. LAN mode requires server.allowed_hosts to be configured explicitly.
    monkeypatch.setenv("DAZZLE_PASSWORD", "lan-host-pw")
    lan_missing = tmp_path / "lan_missing.yaml"
    lan_missing.write_text(
        "server:\n  network_access: true\n  db_path: lan1.db\nsources: {}\ntabs: []\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="allowed_hosts"):
        create_app(lan_missing)

    # 3. LAN mode with explicit static IP accepts that IP and rejects unlisted hosts.
    lan_pinned = tmp_path / "lan_pinned.yaml"
    lan_pinned.write_text(
        "server:\n  network_access: true\n  allowed_hosts: ['192.168.1.50', '*.ts.net']\n  db_path: lan2.db\nsources: {}\ntabs: []\n",
        encoding="utf-8",
    )
    lan_app = create_app(lan_pinned)
    with TestClient(lan_app, base_url="http://192.168.1.50:8000") as lan_client:
        assert lan_client.get("/login").status_code == 200
    with TestClient(lan_app, base_url="http://mybox.ts.net:8000") as ts_client:
        assert ts_client.get("/login").status_code == 200
    with TestClient(lan_app, base_url="http://evil.example:8000") as bad_lan_client:
        assert bad_lan_client.get("/login").status_code == 400

    # 4. Even when allowed_hosts is ['*'], WebSocket still blocks cross-origin upgrades.
    lan_wild = tmp_path / "lan_wild.yaml"
    lan_wild.write_text(
        "server:\n  network_access: true\n  allowed_hosts: ['*']\n  db_path: lan3.db\nsources: {}\ntabs: []\n",
        encoding="utf-8",
    )
    wild_app = create_app(lan_wild)
    with TestClient(wild_app, base_url="http://192.168.1.50:8000") as wild_client:
        assert wild_client.post("/api/auth/login", json={"password": "lan-host-pw"}).status_code == 200
        with wild_client.websocket_connect("ws://192.168.1.50:8000/ws", headers={"Origin": "http://192.168.1.50:8000"}) as ws:
            assert ws.receive_json() == {"type": "connected"}
        with pytest.raises(WebSocketDisconnect) as exc_info:
            with wild_client.websocket_connect("ws://192.168.1.50:8000/ws", headers={"Origin": "http://evil.example"}):
                pass
        assert exc_info.value.code == 4403


def test_google_token_file_permissions_and_concurrent_refresh_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify atomic token writes set 0600/0700 perms on POSIX and concurrent refreshes serialize."""
    from concurrent.futures import ThreadPoolExecutor

    from dazzle.sources.google import _save_token_data

    token_dir = tmp_path / ".dazzle"
    token_file = token_dir / "google_token.json"
    _save_token_data(
        token_file,
        {
            "access_token": "expired-token",
            "refresh_token": "refresh-xyz",
            "expires_at": int(time.time()) - 10,
            "client_id": "cid-1",
            "client_secret": "csec-1",
        },
    )
    if os.name != "nt":
        assert stat.S_IMODE(token_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE(token_file.stat().st_mode) == 0o600

    refresh_calls = 0

    class _MockResp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"access_token": "refreshed-once", "expires_in": 3600}

    class _MockClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args) -> None:
            return None

        def post(self, url: str, data=None, **kwargs):
            nonlocal refresh_calls
            refresh_calls += 1
            time.sleep(0.05)
            return _MockResp()

    monkeypatch.setattr("dazzle.sources.google.httpx.Client", _MockClient)
    monkeypatch.delenv("DAZZLE_GOOGLE_ACCESS_TOKEN", raising=False)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(
            pool.map(lambda _: get_google_access_token({"token_path": str(token_file)}, tmp_path), range(4))
        )
    assert results == ["refreshed-once"] * 4
    assert refresh_calls == 1


def test_google_yaml_access_token_rejected_and_env_var_allowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify inline YAML access_token is rejected while DAZZLE_GOOGLE_ACCESS_TOKEN env var works."""
    monkeypatch.delenv("DAZZLE_GOOGLE_ACCESS_TOKEN", raising=False)
    with pytest.raises(ValueError, match="access_token"):
        get_google_access_token({"access_token": "ya29.inline-secret"}, tmp_path)

    monkeypatch.setenv("DAZZLE_GOOGLE_ACCESS_TOKEN", "ya29.env-token")
    assert get_google_access_token({}, tmp_path) == "ya29.env-token"


def test_test_source_blocks_sensitive_env_vars(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify /api/config/test-source blocks Google/auth env vars while allowing regular .env vars."""
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "super-secret-google")
    monkeypatch.setenv("DAZZLE_GOOGLE_ACCESS_TOKEN", "ya29.secret")
    monkeypatch.setenv("DAZZLE_PASSWORD", "top-secret-pw")
    monkeypatch.setenv("SAFE_TEST_GREETING", "hello-from-env")

    cfg_file = tmp_path / "dashboard.yaml"
    cfg_file.write_text("server:\n  title: Env Test\nsources: {}\ntabs: []\n", encoding="utf-8")
    app = create_app(cfg_file)

    with _make_client(app) as client:
        for var_name in ("GOOGLE_CLIENT_SECRET", "DAZZLE_GOOGLE_ACCESS_TOKEN", "DAZZLE_PASSWORD"):
            resp = client.post(
                "/api/config/test-source",
                json={"config": {"type": "http_json", "url": f"https://example.invalid/?s=${{{var_name}}}"}},
            )
            assert resp.status_code == 400
            assert var_name in resp.json()["detail"]

        # Non-sensitive env var still expands normally during preview tests.
        data_file = tmp_path / "hello-from-env.txt"
        data_file.write_text("preview ok", encoding="utf-8")
        ok = client.post(
            "/api/config/test-source",
            json={"config": {"type": "file", "path": "${SAFE_TEST_GREETING}.txt"}},
        )
        assert ok.status_code == 200
        assert ok.json()["status"] == "ok"


def test_oauth_loopback_listener_ignores_stray_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify run_google_oauth_setup ignores /favicon.ico and bad-state callbacks until valid callback arrives."""
    import threading
    import urllib.parse

    from dazzle.sources.google import run_google_oauth_setup

    monkeypatch.setenv("GOOGLE_CLIENT_ID", "cid-loop")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "csec-loop")

    captured_auth_url: dict[str, str] = {}
    stray_statuses: list[int] = []

    def _fake_browser_open(url: str) -> bool:
        captured_auth_url["url"] = url

        def _send_requests() -> None:
            parsed = urllib.parse.urlparse(url)
            qs = urllib.parse.parse_qs(parsed.query)
            redirect_uri = qs["redirect_uri"][0]
            state = qs["state"][0]
            base = redirect_uri.rsplit("/callback", 1)[0]
            with real_httpx_client(timeout=5.0) as client:
                # 1. Stray favicon request should get 404 without aborting setup.
                r1 = client.get(f"{base}/favicon.ico")
                stray_statuses.append(r1.status_code)
                # 2. Wrong state on /callback should get 400 without aborting setup.
                r2 = client.get(f"{redirect_uri}?state=wrong-state&code=fake")
                stray_statuses.append(r2.status_code)
                # 3. Legitimate callback with matching state succeeds.
                r3 = client.get(f"{redirect_uri}?state={state}&code=real-auth-code")
                stray_statuses.append(r3.status_code)

        threading.Thread(target=_send_requests, daemon=True).start()
        return True

    class _MockResp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"access_token": "tok-new", "refresh_token": "ref-new", "expires_in": 3600}

    real_httpx_client = httpx.Client

    class _TokenExchangeClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args) -> None:
            return None

        def post(self, url: str, data=None, **kwargs):
            assert data["code"] == "real-auth-code"
            return _MockResp()

    monkeypatch.setattr("dazzle.sources.google.webbrowser.open", _fake_browser_open)
    monkeypatch.setattr("dazzle.sources.google.httpx.Client", _TokenExchangeClient)
    # Keep real httpx.Client inside our background thread closure.
    _ = real_httpx_client

    token_file = tmp_path / ".dazzle" / "google_token.json"
    saved = run_google_oauth_setup(token_path=token_file, open_browser=True, timeout_seconds=5.0)
    assert saved["access_token"] == "tok-new"
    assert stray_statuses == [404, 400, 200]
    assert token_file.exists()


def test_google_drive_folder_id_validation_and_token_revocation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify Drive folder_id rejects invalid characters and --google-revoke revokes and deletes token."""
    from dazzle.sources.google import _save_token_data, fetch_google_drive, revoke_google_oauth_token

    monkeypatch.setenv("DAZZLE_GOOGLE_ACCESS_TOKEN", "ya29.drive-test")
    bad_cfg = SourceConfig(type="google_drive", folder_id="abc' or '1'='1")
    with pytest.raises(ValueError, match="Invalid Google Drive folder_id"):
        fetch_google_drive(bad_cfg, tmp_path)

    # Token revocation POSTs refresh_token to Google and deletes the local file.
    token_file = tmp_path / ".dazzle" / "google_token.json"
    _save_token_data(token_file, {"access_token": "a1", "refresh_token": "r1"})
    revoked_posts: list[tuple[str, dict]] = []

    class _MockResp:
        status_code = 200

    class _MockClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args) -> None:
            return None

        def post(self, url: str, data=None, **kwargs):
            revoked_posts.append((url, dict(data or {})))
            return _MockResp()

    monkeypatch.setattr("dazzle.sources.google.httpx.Client", _MockClient)
    res = revoke_google_oauth_token(token_path=token_file)
    assert res["existed"] is True
    assert res["revoked_remotely"] is True
    assert res["deleted_local"] is True
    assert not token_file.exists()
    assert revoked_posts == [("https://oauth2.googleapis.com/revoke", {"token": "r1"})]

    # Calling revoke again when no token exists is a clean no-op.
    res2 = revoke_google_oauth_token(token_path=token_file)
    assert res2["existed"] is False
    assert res2["deleted_local"] is False


def test_todo_markdown_due_space_and_set_due(tmp_path: Path) -> None:
    """Verify spaced due:/done: tokens parse cleanly and set_due edits/clears due dates in-place."""
    from datetime import date

    from dazzle.sources.todo_md import fetch_todo_markdown, mutate_todo_markdown

    today = date.today().isoformat()
    todo_file = tmp_path / "TODO.md"
    # Use CRLF line endings to verify mutations preserve them cleanly.
    raw = (
        "# To-Do\r\n\r\n"
        "- [ ] Dry basement due: 2026-12-15 #home\r\n"
        "- [ ] Faculty search Due:  2026-12-16\r\n"
        "- [ ] No due date yet #planning\r\n"
        f"- [x] Finished task due: 2026-12-10 done: {today}\r\n"
    )
    todo_file.write_bytes(raw.encode("utf-8"))
    cfg = SourceConfig(type="todo_markdown", path=str(todo_file), completed_retention_days=0)

    payload = fetch_todo_markdown(cfg, tmp_path)
    items = payload.data
    assert len(items) == 4
    assert items[0]["text"] == "Dry basement"
    assert items[0]["due"] == "2026-12-15"
    assert items[0]["tags"] == ["home"]
    assert items[1]["text"] == "Faculty search"
    assert items[1]["due"] == "2026-12-16"
    assert items[2]["text"] == "No due date yet"
    assert items[2]["due"] is None
    assert items[3]["text"] == "Finished task"
    assert items[3]["due"] == "2026-12-10"
    assert items[3]["completed_at"] == today

    # 1. Update an existing spaced due date while preserving #home tag and CRLF endings.
    updated = mutate_todo_markdown(
        cfg, "set_due", {"line_no": items[0]["line_no"], "due": "2026-12-22"}, tmp_path
    )
    assert updated.data[0]["due"] == "2026-12-22"
    assert updated.data[0]["tags"] == ["home"]
    assert updated.data[0]["text"] == "Dry basement"
    assert b"\r\n" in todo_file.read_bytes()

    # 2. Assign a due date to an undated task.
    updated = mutate_todo_markdown(
        cfg, "set_due", {"line_no": items[2]["line_no"], "due": "2026-12-28"}, tmp_path
    )
    assert updated.data[2]["due"] == "2026-12-28"
    assert updated.data[2]["tags"] == ["planning"]

    # 3. Clear a due date cleanly.
    updated = mutate_todo_markdown(
        cfg, "set_due", {"line_no": items[1]["line_no"], "due": None}, tmp_path
    )
    assert updated.data[1]["due"] is None
    assert updated.data[1]["text"] == "Faculty search"

    # 4. Updating a completed task's due date preserves its done: stamp.
    updated = mutate_todo_markdown(
        cfg, "set_due", {"line_no": items[3]["line_no"], "due": "2026-12-19"}, tmp_path
    )
    assert updated.data[3]["due"] == "2026-12-19"
    assert updated.data[3]["completed_at"] == today

    # 5. Invalid due date strings are rejected clearly.
    with pytest.raises(ValueError, match="Invalid due date"):
        mutate_todo_markdown(cfg, "set_due", {"line_no": items[0]["line_no"], "due": "12/25/2026"}, tmp_path)

    # 6. Editing task text preserves existing #tags, due date, and done stamp.
    updated = mutate_todo_markdown(
        cfg, "edit", {"line_no": items[0]["line_no"], "text": "Dry basement floor"}, tmp_path
    )
    assert updated.data[0]["text"] == "Dry basement floor"
    assert updated.data[0]["tags"] == ["home"]
    assert updated.data[0]["due"] == "2026-12-22"

    # 7. Editing tags via set_tags updates/deduplicates tags without altering task text or due date.
    updated = mutate_todo_markdown(
        cfg, "set_tags", {"line_no": items[0]["line_no"], "tags": "#home, urgent #HOME"}, tmp_path
    )
    assert updated.data[0]["text"] == "Dry basement floor"
    assert updated.data[0]["tags"] == ["home", "urgent"]
    assert updated.data[0]["due"] == "2026-12-22"

    # Clearing tags removes all #tags cleanly while keeping due date intact.
    updated = mutate_todo_markdown(
        cfg, "set_tags", {"line_no": items[0]["line_no"], "tags": ""}, tmp_path
    )
    assert updated.data[0]["text"] == "Dry basement floor"
    assert updated.data[0]["tags"] == []
    assert updated.data[0]["due"] == "2026-12-22"

    # Invalid tag characters raise ValueError.
    with pytest.raises(ValueError, match="Invalid tag"):
        mutate_todo_markdown(cfg, "set_tags", {"line_no": items[0]["line_no"], "tags": "#bad!tag"}, tmp_path)


def test_google_tasks_set_due_and_spaced_due_add(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify google_tasks parses spaced due: on add and updates/clears due via set_due."""
    from dazzle.sources.google import mutate_google_tasks

    monkeypatch.setenv("DAZZLE_GOOGLE_ACCESS_TOKEN", "ya29.tasks-due-test")
    calls: list[tuple[str, str, dict]] = []

    class _MockResp:
        def __init__(self, payload: dict) -> None:
            self._payload = payload

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return self._payload

    class _MockClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args) -> None:
            return None

        def get(self, url: str, **kwargs):
            if url.endswith("/t1"):
                return _MockResp({"id": "t1", "title": "Book flights #travel"})
            return _MockResp({"items": []})

        def post(self, url: str, json=None, **kwargs):
            calls.append(("POST", url, dict(json or {})))
            return _MockResp({"id": "t1"})

        def patch(self, url: str, json=None, **kwargs):
            calls.append(("PATCH", url, dict(json or {})))
            return _MockResp({"id": "t1"})

    monkeypatch.setattr("dazzle.sources.google.httpx.Client", _MockClient)
    cfg = SourceConfig(type="google_tasks", tasklist="@default")

    mutate_google_tasks(cfg, "add", {"text": "Book flights due: 2026-12-20"}, tmp_path)
    mutate_google_tasks(cfg, "set_due", {"id": "t1", "due": "2026-12-24"}, tmp_path)
    mutate_google_tasks(cfg, "set_due", {"id": "t1", "due": None}, tmp_path)
    mutate_google_tasks(cfg, "edit", {"id": "t1", "text": "Book direct flights"}, tmp_path)
    mutate_google_tasks(cfg, "set_tags", {"id": "t1", "tags": "#travel #urgent"}, tmp_path)

    assert calls[0][0] == "POST"
    assert calls[0][2] == {"title": "Book flights", "due": "2026-12-20T00:00:00.000Z"}
    assert calls[1][0] == "PATCH"
    assert calls[1][2] == {"due": "2026-12-24T00:00:00.000Z"}
    assert calls[2][0] == "PATCH"
    assert calls[2][2] == {"due": None}
    assert calls[3][0] == "PATCH"
    assert calls[3][2] == {"title": "Book direct flights #travel"}
    assert calls[4][0] == "PATCH"
    assert calls[4][2] == {"title": "Book flights #travel #urgent"}


def test_dashboard_themes_config_snapshot_plotly_and_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify server.theme validation, live switching, Plotly theme templates, and login page styling."""
    from dazzle.auth import render_login_html
    from dazzle.config import AVAILABLE_THEMES, ServerConfig

    # Case-insensitive normalization and helpful validation error (including removed themes).
    assert ServerConfig().theme == "midnight"
    assert ServerConfig(theme=" Paper ").theme == "paper"
    assert ServerConfig(theme="CRIMSON_TEAL").theme == "crimson_teal"
    assert ServerConfig(theme="crimson_cobalt").theme == "crimson_cobalt"
    assert ServerConfig(theme="cobalt_amber").theme == "cobalt_amber"
    assert ServerConfig(theme="emerald_rose").theme == "emerald_rose"
    for invalid_name in ("neon-vaporwave", "parchment", "espresso", "forest", "crimson"):
        with pytest.raises(ValueError, match="Unknown server.theme"):
            ServerConfig(theme=invalid_name)

    # Login page renders theme-appropriate color scheme, rainbow title, and complementary button color.
    paper_login = render_login_html(title="My Dash", theme="paper")
    assert "color-scheme: light;" in paper_login
    assert "--bg: #f4f3ef;" in paper_login
    crimson_login = render_login_html(title="Dazzle", theme="crimson_teal")
    assert "color-scheme: light;" in crimson_login
    assert "--accent: #dc2626;" in crimson_login
    assert "4px solid #dc2626" in crimson_login
    assert "background: #0d9488;" in crimson_login
    assert '<span style="color:#e11d48">D</span>' in crimson_login

    # End-to-end dashboard snapshot + Plotly theme + editor round-trip theme switch.
    csv_file = tmp_path / "metrics.csv"
    csv_file.write_text("date,val\n2026-12-01,10\n2026-12-02,15\n", encoding="utf-8")
    cfg_file = tmp_path / "dashboard.yaml"
    cfg_file.write_text(
        "# Keep my comment\n"
        "server:\n"
        "  title: Theme Test\n"
        "  theme: paper  # light mode\n"
        "sources:\n"
        "  m:\n"
        "    type: file\n"
        f"    path: {csv_file.name}\n"
        "tabs:\n"
        "  - name: Main\n"
        "    panels:\n"
        "      - title: Trend\n"
        "        source: m\n"
        "        visual:\n"
        "          type: chart\n"
        "          x: date\n"
        "          y: val\n",
        encoding="utf-8",
    )

    app = create_app(cfg_file)
    with _make_client(app) as client:
        client.post("/api/refresh")
        snap = client.get("/api/dashboard").json()
        assert snap["theme"] == "paper"
        fig = snap["tabs"][0]["panels"][0]["figure"]
        assert fig["layout"]["font"]["color"] == "#44403c"
        assert fig["data"][0]["line"]["color"] == "#1d4ed8"

        # Editor payload advertises all themes, and updating server.theme preserves comments.
        ed = client.get("/api/config/editor").json()
        assert ed["schema"]["themes"] == list(AVAILABLE_THEMES)
        assert set(AVAILABLE_THEMES) == {
            "midnight",
            "paper",
            "crimson_teal",
            "crimson_cobalt",
            "cobalt_amber",
            "emerald_rose",
        }
        updated_server = {**ed["server"], "theme": "crimson_teal"}
        resp = client.put("/api/config/editor", json={"server": updated_server})
        assert resp.status_code == 200
        body = resp.json()
        assert body["snapshot"]["theme"] == "crimson_teal"
        fig2 = body["snapshot"]["tabs"][0]["panels"][0]["figure"]
        assert fig2["layout"]["font"]["color"] == "#1f2937"
        assert fig2["data"][0]["line"]["color"] == "#dc2626"

        saved_yaml = cfg_file.read_text(encoding="utf-8")
        assert "# Keep my comment" in saved_yaml
        assert "theme: crimson_teal  # light mode" in saved_yaml


def test_version_exposed_in_cli_and_dashboard_snapshot(tmp_path: Path) -> None:
    """Verify __version__ is surfaced via --version, FastAPI app metadata, and /api/dashboard."""
    import subprocess

    from dazzle import __version__

    assert __version__ == "1.0.0"

    proc = subprocess.run(
        [sys.executable, "-m", "dazzle.app", "--version"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert __version__ in proc.stdout

    cfg_file = tmp_path / "dashboard.yaml"
    cfg_file.write_text("tabs: []\n", encoding="utf-8")
    app = create_app(cfg_file)
    assert app.version == __version__
    with _make_client(app) as client:
        snap = client.get("/api/dashboard").json()
        assert snap["version"] == __version__
