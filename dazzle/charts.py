"""Human-editable Plotly chart builder (YAML specs or drop-in Python Plotly functions)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import plotly.graph_objects as go

from dazzle.config import VisualConfig
from dazzle.sources.script import load_python_callable

# Clean dark-mode defaults that match the dashboard theme without overriding user tweaks.
DEFAULT_PALETTE = [
    "#38bdf8",  # sky
    "#34d399",  # emerald
    "#fbbf24",  # amber
    "#f472b6",  # pink
    "#a78bfa",  # violet
    "#fb7185",  # rose
]


def _apply_clean_theme(fig: go.Figure, visual: VisualConfig) -> go.Figure:
    """Apply Dazzle's transparent dark-mode layout and sparkline margins to a Plotly figure."""
    is_sparkline = visual.chart_type == "sparkline"
    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        autosize=True,
        margin=dict(l=8, r=8, t=8, b=8) if is_sparkline else dict(l=44, r=16, t=14, b=36),
        font=dict(family="Inter, system-ui, sans-serif", size=12, color="#cbd5e1"),
        hovermode="x unified",
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.02,
            xanchor="right",
            x=1,
            font=dict(size=11),
        ),
        xaxis=dict(
            showgrid=not is_sparkline,
            gridcolor="rgba(148,163,184,0.12)",
            visible=not is_sparkline,
            title=visual.x_title,
        ),
        yaxis=dict(
            showgrid=not is_sparkline,
            gridcolor="rgba(148,163,184,0.12)",
            visible=not is_sparkline,
            title=visual.y_title,
        ),
    )
    if is_sparkline:
        fig.update_layout(showlegend=False)
    return fig


def _add_threshold_lines(fig: go.Figure, visual: VisualConfig) -> None:
    """Draw horizontal dotted/dashed reference lines for configured warn and alert thresholds."""
    if not visual.thresholds:
        return
    if visual.thresholds.warn is not None:
        fig.add_hline(
            y=visual.thresholds.warn,
            line_dash="dot",
            line_color="#fbbf24",
            line_width=1.5,
            annotation_text="warn",
            annotation_font_color="#fbbf24",
            annotation_position="top right",
        )
    if visual.thresholds.alert is not None:
        fig.add_hline(
            y=visual.thresholds.alert,
            line_dash="dash",
            line_color="#f87171",
            line_width=1.5,
            annotation_text="alert",
            annotation_font_color="#f87171",
            annotation_position="top right",
        )


def _normalize_rows(data: Any) -> list[dict[str, Any]]:
    """Coerce tabular or single-dict payloads into a uniform list of row dictionaries."""
    if isinstance(data, list):
        return [row for row in data if isinstance(row, dict)]
    if isinstance(data, dict):
        return [data]
    return []


def build_plotly_figure(data: Any, visual: VisualConfig, base_dir: Path) -> dict[str, Any]:
    """Build a Plotly JSON spec from either a custom Python chart plugin or YAML settings."""
    if visual.python_chart:
        chart_fn = load_python_callable(visual.python_chart, base_dir)
        result = chart_fn(data, visual.model_dump())
        if isinstance(result, go.Figure):
            return json.loads(result.to_json())
        if isinstance(result, dict):
            return result
        raise TypeError(
            f"Custom chart '{visual.python_chart}' must return a plotly Figure or dict, got {type(result).__name__}."
        )

    rows = _normalize_rows(data)
    fig = go.Figure()

    if not rows:
        _apply_clean_theme(fig, visual)
        fig.add_annotation(
            text="No data points yet",
            xref="paper",
            yref="paper",
            x=0.5,
            y=0.5,
            showarrow=False,
            font=dict(color="#64748b", size=13),
        )
        return json.loads(fig.to_json())

    keys = list(rows[0].keys())
    x_col = visual.x or ("recorded_at" if "recorded_at" in keys else keys[0])
    if isinstance(visual.y, list):
        y_cols = visual.y
    elif isinstance(visual.y, str):
        y_cols = [visual.y]
    else:
        y_cols = [k for k in keys if k != x_col][:1] or [keys[0]]

    x_vals = [row.get(x_col) for row in rows]

    for idx, y_col in enumerate(y_cols):
        y_vals = [row.get(y_col) for row in rows]
        color = DEFAULT_PALETTE[idx % len(DEFAULT_PALETTE)]

        if visual.chart_type == "bar":
            fig.add_trace(go.Bar(x=x_vals, y=y_vals, name=y_col, marker_color=color))
        elif visual.chart_type == "scatter":
            fig.add_trace(
                go.Scatter(
                    x=x_vals,
                    y=y_vals,
                    name=y_col,
                    mode="markers",
                    marker=dict(color=color, size=8),
                )
            )
        elif visual.chart_type == "area":
            fig.add_trace(
                go.Scatter(
                    x=x_vals,
                    y=y_vals,
                    name=y_col,
                    mode="lines",
                    fill="tozeroy",
                    line=dict(color=color, width=2),
                )
            )
        else:
            # line or sparkline
            fig.add_trace(
                go.Scatter(
                    x=x_vals,
                    y=y_vals,
                    name=y_col,
                    mode="lines+markers" if len(rows) <= 30 and visual.chart_type != "sparkline" else "lines",
                    line=dict(color=color, width=2.2),
                    marker=dict(size=5),
                    fill="tozeroy" if visual.chart_type == "sparkline" else None,
                )
            )

    _apply_clean_theme(fig, visual)
    _add_threshold_lines(fig, visual)
    return json.loads(fig.to_json())
