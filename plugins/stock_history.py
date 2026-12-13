"""Example user plugins for Dazzle: custom source, transform, and Plotly chart.

Edit this file while Dazzle is running—the dashboard picks up changes automatically.
"""

from __future__ import annotations

from typing import Any

import plotly.graph_objects as go

import yfinance as yf
import pandas as pd

def fetch_watchlist(_params: dict[str, Any]) -> list[dict[str, Any]]:
    """Fetching recent data for some example stocks.  Incomplete."""
    symbols = ["AAPL", "MSFT", "NVDA"]
    tickers = []
    tickers.append(yf.ticker(symbol) for symbol in symbols)

    for ticker in tickers:
    	recent_intraday = ticker.history(period="3d", interval="5m")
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


def build_watchlist_chart(rows: list[dict[str, Any]], _visual: dict[str, Any]) -> go.Figure:
    """Example custom Plotly chart (~15 lines of standard Python, no JS/TS needed)."""
    symbols = [r["symbol"] for r in rows]
    changes = [r["change_pct"] for r in rows]
    colors = ["#34d399" if c >= 0 else "#f87171" for c in changes]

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
        template="plotly_dark",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        margin=dict(l=40, r=16, t=18, b=32),
        yaxis_title="Daily Change (%)",
        showlegend=False,
    )
    return fig
