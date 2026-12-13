"""Bidirectional Markdown To-Do source (compatible with OneDrive-synced .md files).

Supports interactive add/toggle/edit/delete mutations directly against a plain
Markdown checklist while preserving surrounding prose, CRLF/LF line endings,
and UTF-8 BOM files. Completed tasks are automatically stamped with
``done:YYYY-MM-DD`` (matching ``due:YYYY-MM-DD``) so they remain visible and
crossed off on the day they are completed, then age out automatically on
subsequent days according to ``completed_retention_days``.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

from dazzle.config import SourceConfig, resolve_path
from dazzle.models import SourcePayload

# Matches Markdown checklist lines such as "- [ ] Buy milk" or "  * [x] Done".
_TASK_RE = re.compile(r"^(\s*[-*]\s+)\[([ xX])\]\s+(.*)$")

# Matches Markdown ATX headings (# .. ######) used to group tasks into sections.
_HEADING_RE = re.compile(r"^#{1,6}\s+(.*)$")

# Matches inline hashtags like "#planning" or "#tech-debt".
_TAG_RE = re.compile(r"(?:^|\s)#([A-Za-z0-9_-]+)")

# Matches standalone due dates written as "due:YYYY-MM-DD" or "@YYYY-MM-DD".
_DUE_RE = re.compile(r"(?:^|\s)(?:due:|@)(\d{4}-\d{2}-\d{2})\b")

# Matches completion dates written as "done:YYYY-MM-DD", "@done(YYYY-MM-DD)", or "✅ YYYY-MM-DD".
_COMPLETED_RE = re.compile(r"(?:^|\s)(?:done:|@done\(|✅\s*)(\d{4}-\d{2}-\d{2})\)?")


def parse_retention_days(params: dict[str, Any], default: int | None = 0) -> int | None:
    """Resolve ``completed_retention_days`` from source params into an integer or ``None``.

    Args:
        params: Extra YAML parameters configured on the checklist source.
        default: Default retention window in days when the key is omitted
            (``0`` means show completed tasks only on the day they were completed).

    Returns:
        Non-negative number of days after the completion date to keep completed
        tasks visible, or ``None`` if aging is disabled (show all completed tasks).
    """
    if "completed_retention_days" not in params:
        return default
    raw = params.get("completed_retention_days")
    if raw is None:
        return None
    if isinstance(raw, str):
        cleaned = raw.strip().lower()
        if cleaned in {"", "none", "all", "forever", "false"}:
            return None
        raw = int(cleaned)
    days = int(raw)
    return None if days < 0 else days


def should_show_completed_task(
    completed_at: str | None,
    *,
    retention_days: int | None,
    hide_undated: bool = True,
    today: date | None = None,
) -> bool:
    """Decide whether a completed task should still be displayed in the checklist.

    Args:
        completed_at: Completion date string (``YYYY-MM-DD`` or ISO-8601 timestamp),
            or ``None`` if the task has no recorded completion date.
        retention_days: Maximum age in calendar days past the completion date
            (``0`` = visible on the day completed, hidden starting the next day;
            ``None`` = always visible).
        hide_undated: Whether completed tasks lacking a completion date should be
            hidden whenever aging is enabled.
        today: Optional reference date override (defaults to local ``date.today()``).

    Returns:
        ``True`` if the completed task should appear in the checklist payload.
    """
    if retention_days is None:
        return True
    if not completed_at:
        return not hide_undated

    ref_today = today or date.today()
    completed_date = _parse_date_string(completed_at)
    if completed_date is None:
        return not hide_undated

    # Tasks completed today (age == 0) stay visible when retention_days == 0;
    # future-dated stamps (age < 0) are also kept visible.
    age_days = (ref_today - completed_date).days
    return age_days <= retention_days


def _parse_date_string(raw: str) -> date | None:
    """Parse a ``YYYY-MM-DD`` date or ISO-8601 timestamp into a local calendar ``date``.

    Args:
        raw: Date or RFC 3339 / ISO-8601 timestamp string.

    Returns:
        Parsed ``date`` object, or ``None`` if the string cannot be parsed.
    """
    text = raw.strip()
    if len(text) == 10:
        try:
            return date.fromisoformat(text)
        except ValueError:
            return None
    try:
        # Handle trailing "Z" (UTC) timestamps returned by APIs like Google Tasks,
        # converting to the user's local timezone so day boundaries match local midnight.
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            return dt.astimezone().date()
        return dt.date()
    except ValueError:
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None


def _strip_completion_stamp(text: str) -> str:
    """Remove any ``done:YYYY-MM-DD`` / ``@done(...)`` / ``✅ YYYY-MM-DD`` marker from task text.

    Args:
        text: Raw Markdown task text (after ``- [x] ``).

    Returns:
        Task text with completion date markers removed and outer whitespace trimmed.
    """
    cleaned = _COMPLETED_RE.sub("", text)
    # Collapse accidental double spaces left behind if the stamp was mid-line.
    return re.sub(r"\s{2,}", " ", cleaned).strip()


def strip_due_token(text: str) -> str:
    """Remove any ``due:YYYY-MM-DD`` or ``@YYYY-MM-DD`` token from task display text.

    Args:
        text: Raw task text that may contain an inline due-date token.

    Returns:
        Task text with inline due-date tokens removed and whitespace normalized.
    """
    cleaned = _DUE_RE.sub("", text)
    # Collapse accidental double spaces left behind if the token was mid-line.
    return re.sub(r"\s{2,}", " ", cleaned).strip()


def strip_tag_tokens(text: str) -> str:
    """Remove inline ``#tag`` tokens from task display text.

    Args:
        text: Raw task text that may contain inline hashtags.

    Returns:
        Task text with inline hashtags removed and whitespace normalized.
    """
    cleaned = _TAG_RE.sub("", text)
    # Collapse accidental double spaces left behind if a tag was mid-line.
    return re.sub(r"\s{2,}", " ", cleaned).strip()


def _extract_completion_date(text: str) -> str | None:
    """Extract the ``YYYY-MM-DD`` completion date from a Markdown task line, if present.

    Args:
        text: Raw Markdown task text (after ``- [x] ``).

    Returns:
        ISO date string ``YYYY-MM-DD`` or ``None``.
    """
    match = _COMPLETED_RE.search(text)
    return match.group(1) if match else None


def _parse_markdown_todos(text: str) -> list[dict[str, Any]]:
    """Parse all Markdown checklist items, sections, tags, due dates, and completion dates.

    Args:
        text: Full UTF-8 contents of the Markdown To-Do file.

    Returns:
        List of normalized checklist item dicts preserving each item's 0-based ``line_no``.
    """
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
        completed_at = _extract_completion_date(raw_text) if done else None
        display_text = _strip_completion_stamp(raw_text) if completed_at else raw_text
        due_match = _DUE_RE.search(display_text)
        due_date = due_match.group(1) if due_match else None
        if due_date:
            # Strip the raw due token from display text so the UI only shows the styled due badge.
            display_text = strip_due_token(display_text)
        tags = _TAG_RE.findall(display_text)
        if tags:
            # Strip inline #tags from display text so they render cleanly in the dedicated Tag column.
            display_text = strip_tag_tokens(display_text)
        items.append(
            {
                "id": f"line_{line_no}",
                "line_no": line_no,
                "text": display_text,
                "done": done,
                "section": current_section,
                "tags": tags,
                "due": due_date,
                "completed_at": completed_at,
            }
        )
    return items


def fetch_todo_markdown(source_cfg: SourceConfig, base_dir: Path) -> SourcePayload:
    """Read a Markdown To-Do file and filter aged completed tasks per retention settings.

    Args:
        source_cfg: Validated YAML source config (expects ``path``; optional
            ``completed_retention_days`` and ``hide_undated_completed``).
        base_dir: Directory containing ``dashboard.yaml`` for relative path resolution.

    Returns:
        A ``checklist`` :class:`SourcePayload` containing visible items and summary counts.
    """
    params = source_cfg.extra_params()
    raw_path = params.get("path")
    if not raw_path:
        raise ValueError("todo_markdown source requires a 'path' setting.")
    file_path = resolve_path(raw_path, base_dir)
    if not file_path.exists():
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text("# To-Do\n\n", encoding="utf-8")

    # Decode with utf-8-sig to tolerate UTF-8 BOM files commonly saved on Windows.
    text = file_path.read_text(encoding="utf-8-sig")
    all_items = _parse_markdown_todos(text)

    retention_days = parse_retention_days(params, default=0)
    hide_undated = bool(params.get("hide_undated_completed", True))
    today = date.today()

    visible_items: list[dict[str, Any]] = []
    hidden_completed = 0
    for item in all_items:
        if item["done"] and not should_show_completed_task(
            item.get("completed_at"),
            retention_days=retention_days,
            hide_undated=hide_undated,
            today=today,
        ):
            hidden_completed += 1
            continue
        visible_items.append(item)

    open_count = sum(1 for item in visible_items if not item["done"])
    return SourcePayload(
        shape="checklist",
        data=visible_items,
        meta={
            "path": str(file_path),
            "editable": True,
            "total": len(visible_items),
            "open": open_count,
            "done": len(visible_items) - open_count,
            "hidden_completed": hidden_completed,
            "completed_retention_days": retention_days,
        },
    )


def mutate_todo_markdown(
    source_cfg: SourceConfig,
    action: str,
    payload: dict[str, Any],
    base_dir: Path,
) -> SourcePayload:
    """Apply an interactive checklist edit directly to the Markdown file, preserving prose.

    Supported actions are ``toggle``, ``add``, ``edit``, and ``delete``. Toggling a
    task to completed automatically appends ``done:YYYY-MM-DD``; unchecking removes
    the stamp cleanly. Original CRLF vs. LF line endings are preserved on write.

    Args:
        source_cfg: Validated YAML source config for this Markdown file.
        action: Mutation name (``toggle`` | ``add`` | ``edit`` | ``delete``).
        payload: Action-specific arguments (such as ``line_no``, ``text``, ``section``).
        base_dir: Directory containing ``dashboard.yaml`` for relative path resolution.

    Returns:
        Refreshed ``checklist`` :class:`SourcePayload` reflecting the saved file.
    """
    params = source_cfg.extra_params()
    file_path = resolve_path(params["path"], base_dir)
    if not file_path.exists():
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text("# To-Do\n\n", encoding="utf-8")

    raw_bytes = file_path.read_bytes()
    # Preserve Windows CRLF line endings when present so OneDrive/Notepad diffs stay clean.
    newline = "\r\n" if b"\r\n" in raw_bytes else "\n"
    lines = raw_bytes.decode("utf-8-sig").splitlines()

    if action == "toggle":
        line_no = int(payload["line_no"])
        if 0 <= line_no < len(lines):
            match = _TASK_RE.match(lines[line_no])
            if match:
                prefix, mark, text = match.groups()
                was_done = mark.lower() == "x"
                # Respect an explicit target state if sent by the UI, otherwise invert.
                mark_done = bool(payload["done"]) if "done" in payload and payload["done"] is not None else not was_done
                clean_text = _strip_completion_stamp(text)
                if mark_done:
                    stamp = f"done:{date.today().isoformat()}"
                    lines[line_no] = f"{prefix}[x] {clean_text} {stamp}".rstrip()
                else:
                    lines[line_no] = f"{prefix}[ ] {clean_text}"
    elif action == "add":
        text = str(payload.get("text", "")).strip()
        if not text:
            raise ValueError("Task text cannot be empty.")
        section = str(payload.get("section", "")).strip()
        new_line = f"- [ ] {text}"
        inserted = False
        if section:
            # Locate the requested Markdown heading and append the task at the end
            # of that section, just before any trailing blank separator lines.
            for idx, line in enumerate(lines):
                hm = _HEADING_RE.match(line.strip())
                if hm and hm.group(1).strip().lower() == section.lower():
                    insert_at = idx + 1
                    while insert_at < len(lines) and not _HEADING_RE.match(lines[insert_at].strip()):
                        insert_at += 1
                    while insert_at > idx + 1 and lines[insert_at - 1].strip() == "":
                        insert_at -= 1
                    lines.insert(insert_at, new_line)
                    inserted = True
                    break
        if not inserted:
            lines.append(new_line)
    elif action == "edit":
        line_no = int(payload["line_no"])
        new_text = str(payload.get("text", "")).strip()
        if not new_text:
            raise ValueError("Task text cannot be empty.")
        if 0 <= line_no < len(lines):
            match = _TASK_RE.match(lines[line_no])
            if match:
                prefix, mark, old_text = match.groups()
                # Preserve an existing completion stamp when editing a completed task
                # unless the caller explicitly supplied a new one.
                if mark.lower() == "x" and not _extract_completion_date(new_text):
                    old_done = _extract_completion_date(old_text)
                    if old_done:
                        new_text = f"{new_text} done:{old_done}"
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
