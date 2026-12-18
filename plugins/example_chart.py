"""Example user plugins for Dazzle: custom source, transform, and Plotly chart.

Edit this file while Dazzle is running—the dashboard picks up changes automatically.
"""

from __future__ import annotations

from typing import Any

import plotly.graph_objects as go

from dazzle.charts import get_chart_theme_style


def fetch_watchlist(_params: dict[str, Any]) -> list[dict[str, Any]]:
    """Example custom Python data source returning a plain list of rows."""
    return [
        {"symbol": "NVDA", "price": 148.20, "change_pct": 2.45, "sector": "Semiconductors"},
        {"symbol": "MSFT", "price": 438.10, "change_pct": 0.82, "sector": "Software"},
        {"symbol": "GOOGL", "price": 182.65, "change_pct": 1.34, "sector": "Cloud/AI"},
        {"symbol": "AAPL", "price": 236.40, "change_pct": -0.41, "sector": "Hardware"},
    ]


def latest_open_tickets(rows: list[dict[str, Any]], _meta: dict[str, Any]) -> dict[str, Any]:
    """Example transform: turn a CSV/SQL history table into a single KPI metric with delta."""
    if not rows:
        return {"value": None}
    latest = rows[-1]["open_tickets"]
    prev = rows[-2]["open_tickets"] if len(rows) >= 2 else latest
    return {
        "value": latest,
        "delta": latest - prev,
    }


def build_watchlist_chart(rows: list[dict[str, Any]], visual: dict[str, Any]) -> go.Figure:
    """Example custom Plotly chart (~15 lines of standard Python, no JS/TS needed)."""
    style = get_chart_theme_style(visual.get("theme"))
    symbols = [r["symbol"] for r in rows]
    changes = [r["change_pct"] for r in rows]
    ok_color = style["palette"][1]
    alert_color = style["alert_color"]
    colors = [ok_color if c >= 0 else alert_color for c in changes]

    fig = go.Figure(
        data=[
            go.Bar(
                x=symbols,
                y=changes,
                marker_color=colors,
                text=[f"{c:+.2f}%" for c in changes],
                textposition="outside",
            )
        ]
    )
    fig.update_layout(
        template=style["template"],
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font=dict(color=style["font_color"]),
        margin=dict(l=40, r=16, t=18, b=32),
        yaxis_title="Daily Change (%)",
        showlegend=False,
    )
    return fig
