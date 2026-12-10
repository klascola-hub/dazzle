"""Bidirectional Markdown To-Do source (compatible with OneDrive-synced .md files)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from dazzle.config import SourceConfig, resolve_path
from dazzle.models import SourcePayload

_TASK_RE = re.compile(r"^(\s*[-*]\s+)\[([ xX])\]\s+(.*)$")
_HEADING_RE = re.compile(r"^#{1,6}\s+(.*)$")
_TAG_RE = re.compile(r"(?:^|\s)#([A-Za-z0-9_-]+)")
_DUE_RE = re.compile(r"(?:due:|@)(\d{4}-\d{2}-\d{2})")


def _parse_markdown_todos(text: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    current_section = "General"
    for line_no, line in enumerate(text.splitlines()):
        heading_match = _HEADING_RE.match(line.strip())
        if heading_match:
            current_section = heading_match.group(1).strip()
            continue
        match = _TASK_RE.match(line)
        if not match:
            continue
        done = match.group(2).lower() == "x"
        raw_text = match.group(3).strip()
        tags = _TAG_RE.findall(raw_text)
        due_match = _DUE_RE.search(raw_text)
        items.append(
            {
                "id": f"line_{line_no}",
                "line_no": line_no,
                "text": raw_text,
                "done": done,
                "section": current_section,
                "tags": tags,
                "due": due_match.group(1) if due_match else None,
            }
        )
    return items


def fetch_todo_markdown(source_cfg: SourceConfig, base_dir: Path) -> SourcePayload:
    params = source_cfg.extra_params()
    raw_path = params.get("path")
    if not raw_path:
        raise ValueError("todo_markdown source requires a 'path' setting.")
    file_path = resolve_path(raw_path, base_dir)
    if not file_path.exists():
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text("# To-Do\n\n", encoding="utf-8")

    text = file_path.read_text(encoding="utf-8-sig")
    items = _parse_markdown_todos(text)
    open_count = sum(1 for item in items if not item["done"])
    return SourcePayload(
        shape="checklist",
        data=items,
        meta={
            "path": str(file_path),
            "editable": True,
            "total": len(items),
            "open": open_count,
            "done": len(items) - open_count,
        },
    )


def mutate_todo_markdown(
    source_cfg: SourceConfig,
    action: str,
    payload: dict[str, Any],
    base_dir: Path,
) -> SourcePayload:
    """Apply an interactive checklist edit directly to the Markdown file, preserving prose."""
    params = source_cfg.extra_params()
    file_path = resolve_path(params["path"], base_dir)
    if not file_path.exists():
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text("# To-Do\n\n", encoding="utf-8")

    raw_bytes = file_path.read_bytes()
    newline = "\r\n" if b"\r\n" in raw_bytes else "\n"
    lines = raw_bytes.decode("utf-8-sig").splitlines()

    if action == "toggle":
        line_no = int(payload["line_no"])
        if 0 <= line_no < len(lines):
            match = _TASK_RE.match(lines[line_no])
            if match:
                prefix, mark, text = match.groups()
                new_mark = " " if mark.lower() == "x" else "x"
                lines[line_no] = f"{prefix}[{new_mark}] {text}"
    elif action == "add":
        text = str(payload.get("text", "")).strip()
        if not text:
            raise ValueError("Task text cannot be empty.")
        section = str(payload.get("section", "")).strip()
        new_line = f"- [ ] {text}"
        inserted = False
        if section:
            for idx, line in enumerate(lines):
                hm = _HEADING_RE.match(line.strip())
                if hm and hm.group(1).strip().lower() == section.lower():
                    insert_at = idx + 1
                    while insert_at < len(lines) and not _HEADING_RE.match(lines[insert_at].strip()):
                        insert_at += 1
                    # Insert before trailing blank lines of that section
                    while insert_at > idx + 1 and lines[insert_at - 1].strip() == "":
                        insert_at -= 1
                    lines.insert(insert_at, new_line)
                    inserted = True
                    break
        if not inserted:
            if lines and lines[-1].strip() != "":
                lines.append(new_line)
            else:
                lines.append(new_line)
    elif action == "edit":
        line_no = int(payload["line_no"])
        new_text = str(payload.get("text", "")).strip()
        if not new_text:
            raise ValueError("Task text cannot be empty.")
        if 0 <= line_no < len(lines):
            match = _TASK_RE.match(lines[line_no])
            if match:
                prefix, mark, _ = match.groups()
                lines[line_no] = f"{prefix}[{mark}] {new_text}"
    elif action == "delete":
        line_no = int(payload["line_no"])
        if 0 <= line_no < len(lines) and _TASK_RE.match(lines[line_no]):
            lines.pop(line_no)
    else:
        raise ValueError(f"Unsupported todo_markdown action '{action}'.")

    content = newline.join(lines).rstrip("\r\n") + newline
    file_path.write_bytes(content.encode("utf-8"))
    return fetch_todo_markdown(source_cfg, base_dir)
