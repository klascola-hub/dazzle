"""Local and mounted shared-drive file sources (Markdown, CSV, JSON, Excel, plain text)."""

from __future__ import annotations

import csv
import html
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import markdown
import nh3
import yaml
from openpyxl import load_workbook

from dazzle.config import SourceConfig, resolve_path
from dazzle.models import SourcePayload

# Matches leading YAML frontmatter delimited by "---" lines at the top of a Markdown file.
_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", re.DOTALL)

# Restrict Markdown links/images to safe web and email schemes; blocks javascript:, data:, etc.
_SAFE_MARKDOWN_URL_SCHEMES: set[str] = {"http", "https", "mailto"}


def sanitize_markdown_html(raw_html: str) -> str:
    """Sanitize Markdown-rendered HTML using an allowlist to prevent XSS.

    Strips raw ``<script>``/``<iframe>``/``<style>`` tags, inline event-handler
    attributes (e.g. ``onerror``), and unsafe URI schemes (e.g. ``javascript:``
    and ``data:``) while preserving standard Markdown formatting and tables.

    Args:
        raw_html: HTML string generated from Markdown text.

    Returns:
        Sanitized HTML safe to assign to ``innerHTML``.
    """
    return nh3.clean(
        raw_html,
        url_schemes=_SAFE_MARKDOWN_URL_SCHEMES,
        link_rel="noopener noreferrer",
    )


def render_markdown_html(md_text: str) -> str:
    """Convert Markdown text to sanitized HTML with tables, fenced code, and line breaks.

    Args:
        md_text: Raw Markdown text.

    Returns:
        Sanitized HTML output suitable for ``markdown_card`` panels.
    """
    raw_html = markdown.markdown(
        md_text,
        extensions=["tables", "fenced_code", "nl2br"],
    )
    return sanitize_markdown_html(raw_html)


def _split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Extract optional leading YAML frontmatter metadata from a Markdown document.

    Args:
        text: Full UTF-8 Markdown document text.

    Returns:
        Tuple of ``(metadata_dict, markdown_body)``. Returns an empty dict if no
        valid YAML frontmatter block is present.
    """
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return {}, text
    try:
        meta = yaml.safe_load(match.group(1)) or {}
        if not isinstance(meta, dict):
            meta = {}
    except yaml.YAMLError:
        meta = {}
    return meta, match.group(2)


def _render_markdown_sections(body: str) -> list[dict[str, Any]]:
    """Split markdown on level-2 headings so project cards can render collapsible sections."""
    sections: list[dict[str, Any]] = []
    current_title: str | None = None
    buffer: list[str] = []

    def _flush() -> None:
        """Render the accumulated lines for the current section to HTML and append it."""
        raw = "\n".join(buffer).strip()
        if not raw and current_title is None:
            return
        rendered_html = render_markdown_html(raw)
        sections.append({"title": current_title, "markdown": raw, "html": rendered_html})

    for line in body.splitlines():
        if line.startswith("## "):
            _flush()
            current_title = line[3:].strip()
            buffer = []
        else:
            buffer.append(line)
    _flush()
    return sections


def _read_markdown_doc(file_path: Path) -> dict[str, Any]:
    """Read a single Markdown file, parse its frontmatter, and render HTML sections.

    Args:
        file_path: Path to the ``.md`` or text file on disk.

    Returns:
        Structured document dict ready for the ``markdown_card`` visual renderer.
    """
    # Use utf-8-sig to strip any UTF-8 BOM written by Windows editors like Notepad.
    raw_text = file_path.read_text(encoding="utf-8-sig")
    frontmatter, body = _split_frontmatter(raw_text)
    mtime = datetime.fromtimestamp(file_path.stat().st_mtime, tz=timezone.utc).isoformat()
    full_html = render_markdown_html(body)
    return {
        "name": frontmatter.get("title") or file_path.stem.replace("_", " ").replace("-", " ").title(),
        "file": str(file_path),
        "frontmatter": frontmatter,
        "markdown": body,
        "html": full_html,
        "sections": _render_markdown_sections(body),
        "modified_at": mtime,
    }


def fetch_markdown_file(source_cfg: SourceConfig, base_dir: Path) -> SourcePayload:
    """Read a single .md/.txt file OR a directory of project .md files."""
    params = source_cfg.extra_params()
    raw_path = params.get("path")
    if not raw_path:
        raise ValueError("markdown_file source requires a 'path' setting.")
    target = resolve_path(raw_path, base_dir)
    if not target.exists():
        raise FileNotFoundError(f"Path not found: {target}")

    if target.is_dir():
        pattern = params.get("glob", "*.md")
        docs = [_read_markdown_doc(p) for p in sorted(target.glob(pattern)) if p.is_file()]
        return SourcePayload(
            shape="markdown",
            data={"documents": docs},
            meta={"path": str(target), "count": len(docs)},
        )

    doc = _read_markdown_doc(target)
    return SourcePayload(
        shape="markdown",
        data={"documents": [doc]},
        meta={"path": str(target), "count": 1},
    )


def _coerce_value(val: str) -> Any:
    """Convert numeric string cells from CSV/Sheets into ``int`` or ``float`` when possible.

    Empty strings map to ``None`` so Plotly treats missing cells as gaps rather than zeros.
    """
    text = val.strip()
    if text == "":
        return None
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        return val


def fetch_file(source_cfg: SourceConfig, base_dir: Path) -> SourcePayload:
    """Read local or shared-drive files (CSV, JSON, Excel, Markdown, plain text)."""
    params = source_cfg.extra_params()
    raw_path = params.get("path")
    if not raw_path:
        raise ValueError("file source requires a 'path' setting.")
    file_path = resolve_path(raw_path, base_dir)
    if not file_path.exists():
        raise FileNotFoundError(f"File not found: {file_path}")

    fmt = (params.get("format") or file_path.suffix.lstrip(".")).lower()

    if fmt in {"md", "markdown"}:
        return fetch_markdown_file(source_cfg, base_dir)

    if fmt == "csv":
        with file_path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            rows = [{k: _coerce_value(v) for k, v in row.items()} for row in reader]
        return SourcePayload(shape="tabular", data=rows, meta={"path": str(file_path), "rows": len(rows)})

    if fmt == "json":
        parsed = json.loads(file_path.read_text(encoding="utf-8-sig"))
        if isinstance(parsed, list):
            return SourcePayload(shape="tabular", data=parsed, meta={"path": str(file_path), "rows": len(parsed)})
        if isinstance(parsed, dict):
            return SourcePayload(shape="metric", data=parsed, meta={"path": str(file_path)})
        return SourcePayload(shape="metric", data={"value": parsed}, meta={"path": str(file_path)})

    if fmt in {"xlsx", "xlsm"}:
        sheet_name = params.get("sheet")
        wb = load_workbook(filename=str(file_path), read_only=True, data_only=True)
        try:
            ws = wb[sheet_name] if sheet_name else wb.active
            row_iter = ws.iter_rows(values_only=True)
            headers = [str(h) if h is not None else f"col_{i}" for i, h in enumerate(next(row_iter, []))]
            rows = [dict(zip(headers, r)) for r in row_iter if any(cell is not None for cell in r)]
        finally:
            wb.close()
        return SourcePayload(shape="tabular", data=rows, meta={"path": str(file_path), "rows": len(rows)})

    if fmt in {"html", "htm"}:
        return SourcePayload(shape="html", data=file_path.read_text(encoding="utf-8-sig"), meta={"path": str(file_path)})

    # Plain text fallback rendered neatly as markdown card (HTML-escaped to prevent injection)
    text = file_path.read_text(encoding="utf-8-sig")
    escaped_pre = f"<pre>{html.escape(text)}</pre>"
    return SourcePayload(
        shape="markdown",
        data={
            "documents": [
                {
                    "name": file_path.name,
                    "file": str(file_path),
                    "frontmatter": {},
                    "markdown": text,
                    "html": escaped_pre,
                    "sections": [{"title": None, "markdown": text, "html": escaped_pre}],
                }
            ]
        },
        meta={"path": str(file_path)},
    )
