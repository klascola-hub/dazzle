"""End-to-end and unit tests for Dazzle Phase 1."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from dazzle.app import create_app
from dazzle.charts import build_plotly_figure
from dazzle.config import SourceConfig, VisualConfig, load_config, parse_duration
from dazzle.models import SourcePayload
from dazzle.sources import fetch_source, mutate_source
from dazzle.sources.http import fetch_http_json, fetch_rss
from dazzle.store import DashboardStore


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
    todo_file = tmp_path / "TODO.md"
    todo_file.write_text(
        "# Work\n\nSome intro note.\n\n## Today\n- [ ] Ship feature #eng @2026-12-05\n- [x] Sync with PM\n",
        encoding="utf-8",
    )
    cfg = SourceConfig(type="todo_markdown", path=str(todo_file))
    payload = fetch_source(cfg, tmp_path)
    assert payload.shape == "checklist"
    assert len(payload.data) == 2
    assert payload.data[0]["tags"] == ["eng"]
    assert payload.data[0]["due"] == "2026-12-05"
    assert payload.data[0]["done"] is False

    # Toggle first task
    after_toggle = mutate_source(cfg, "toggle", {"line_no": payload.data[0]["line_no"]}, tmp_path)
    assert after_toggle.data[0]["done"] is True

    # Add a new task under Today
    after_add = mutate_source(cfg, "add", {"text": "Check SQL latency #ops", "section": "Today"}, tmp_path)
    assert len(after_add.data) == 3
    assert any(item["text"] == "Check SQL latency #ops" for item in after_add.data)

    # Prose preserved untouched
    content = todo_file.read_text(encoding="utf-8")
    assert "Some intro note." in content

    # Delete added task
    added_line = next(item["line_no"] for item in after_add.data if "Check SQL latency" in item["text"])
    after_del = mutate_source(cfg, "delete", {"line_no": added_line}, tmp_path)
    assert len(after_del.data) == 2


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

    shell_cfg = SourceConfig(type="shell", command='python3 -c "import json; print(json.dumps({\'ok\': True}))"')
    shell_payload = fetch_source(shell_cfg, tmp_path)
    assert shell_payload.shape == "metric"
    assert shell_payload.data == {"ok": True}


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


def test_fastapi_app_end_to_end() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    app = create_app(repo_root / "dashboard.yaml")
    with TestClient(app) as client:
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
        assert len(snap["tabs"]) == 2

        overview_panels = snap["tabs"][0]["panels"]
        assert len(overview_panels) == 4
        assert overview_panels[0]["visual_type"] == "checklist"
        assert len(overview_panels[0]["data"]["items"]) >= 4
        assert overview_panels[1]["visual_type"] == "markdown_card"
        assert len(overview_panels[1]["data"]["documents"]) == 2
        assert overview_panels[2]["visual_type"] == "chart"
        assert len(overview_panels[2]["figure"]["data"]) == 2
        assert overview_panels[3]["visual_type"] == "kpi"
        assert overview_panels[3]["kpi"]["value"] == 19

        # WebSocket connects cleanly
        with client.websocket_connect("/ws") as ws:
            msg = ws.receive_json()
            assert msg == {"type": "connected"}
