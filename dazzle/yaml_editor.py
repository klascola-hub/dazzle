"""Comment- and placeholder-preserving round-trip YAML serialization and validation."""

from __future__ import annotations

import os
import re
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

from dazzle.config import AVAILABLE_THEMES, DashboardConfig, SourceConfig, expand_env_vars
from dazzle.models import SourceState
from dazzle.sources import SOURCE_FETCHERS

_TOP_KEY_RE = re.compile(r"^([A-Za-z0-9_-]+)\s*:(?:\s|$)")
_BLOCK_SCALAR_OPEN_RE = re.compile(r"(?:^|:\s+|-\s+)[|>][0-9+-]*(?:\s+#.*)?$")
_INLINE_COMMENT_RE = re.compile(r"^(\s*[A-Za-z0-9_.-]+\s*:\s*[^#\n]*?)(\s+#.*)$")

# Declarative metadata consumed by the browser Visual Editor UI.
EDITOR_SCHEMA: dict[str, Any] = {
    "source_types": [
        "todo_markdown",
        "google_tasks",
        "google_sheet",
        "google_doc",
        "google_drive",
        "markdown_file",
        "file",
        "sql",
        "http_json",
        "rss",
        "shell",
        "python",
    ],
    "visual_types": [
        "chart",
        "kpi",
        "table",
        "checklist",
        "markdown_card",
        "html",
        "agent",
        "agent_monitor",
    ],
    "chart_types": ["line", "bar", "area", "scatter", "sparkline"],
    "themes": list(AVAILABLE_THEMES),
}


class _FlowDict(dict):
    """Marker dict subclass serialized in YAML flow style (e.g., ``{ rows: 2, cols: 2 }``)."""


class _FlowList(list):
    """Marker list subclass serialized in YAML flow style (e.g., ``[a, b]``)."""


class _DazzleDumper(yaml.SafeDumper):
    """PyYAML dumper producing clean, readable Dazzle YAML with literal multiline blocks."""


def _represent_flow_dict(dumper: yaml.SafeDumper, data: _FlowDict) -> yaml.MappingNode:
    """Serialize ``_FlowDict`` instances using inline YAML mapping braces."""
    return dumper.represent_mapping("tag:yaml.org,2002:map", dict(data), flow_style=True)


def _represent_flow_list(dumper: yaml.SafeDumper, data: _FlowList) -> yaml.SequenceNode:
    """Serialize ``_FlowList`` instances using inline YAML sequence brackets."""
    return dumper.represent_sequence("tag:yaml.org,2002:seq", list(data), flow_style=True)


def _represent_str(dumper: yaml.SafeDumper, data: str) -> yaml.ScalarNode:
    """Emit multiline strings as YAML ``|`` literal blocks while keeping single lines plain."""
    if "\n" in data:
        # PyYAML refuses style='|' if any line ends with trailing whitespace before '\n'.
        normalized = "\n".join(line.rstrip(" \t") for line in data.splitlines())
        if data.endswith("\n"):
            normalized += "\n"
        return dumper.represent_scalar("tag:yaml.org,2002:str", normalized, style="|")
    return dumper.represent_scalar("tag:yaml.org,2002:str", data)


_DazzleDumper.add_representer(_FlowDict, _represent_flow_dict)
_DazzleDumper.add_representer(_FlowList, _represent_flow_list)
_DazzleDumper.add_representer(str, _represent_str)


def _prepare_for_dump(obj: Any, parent_key: str | None = None) -> Any:
    """Convert dicts/lists selectively into compact flow structures for readable YAML."""
    if isinstance(obj, dict):
        if parent_key == "grid" and all(not isinstance(v, (dict, list)) for v in obj.values()):
            return _FlowDict({k: _prepare_for_dump(v, k) for k, v in obj.items()})
        return {k: _prepare_for_dump(v, k) for k, v in obj.items()}
    if isinstance(obj, list):
        prepared = [_prepare_for_dump(item) for item in obj]
        is_short_scalar_list = (
            len(prepared) <= 8
            and all(isinstance(item, (str, int, float, bool)) and "\n" not in str(item) for item in prepared)
            and sum(len(str(item)) for item in prepared) <= 80
        )
        if is_short_scalar_list:
            return _FlowList(prepared)
        return prepared
    return obj


def _dump_yaml_lines(obj: Any, indent: int = 0) -> list[str]:
    """Dump *obj* into YAML lines indented by *indent* spaces."""
    prepared = _prepare_for_dump(obj)
    dumped = yaml.dump(
        prepared,
        Dumper=_DazzleDumper,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
        width=120,
    ).rstrip("\n")
    prefix = " " * indent
    return [f"{prefix}{line}" if line else "" for line in dumped.splitlines()]


def read_raw_yaml_file(path: Path) -> tuple[str, bool, str]:
    """Read a YAML file preserving knowledge of its UTF-8 BOM and line endings.

    Returns:
        Tuple of ``(normalized_lf_text, has_bom, eol)`` where *eol* is ``"\\r\\n"``
        if CRLF line endings were present, otherwise ``"\\n"``.
    """
    raw_bytes = path.read_bytes()
    has_bom = raw_bytes.startswith(b"\xef\xbb\xbf")
    text = raw_bytes.decode("utf-8-sig")
    eol = "\r\n" if "\r\n" in text else "\n"
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return normalized, has_bom, eol


def atomic_write_text(
    path: Path,
    text: str,
    *,
    has_bom: bool = False,
    eol: str = "\n",
) -> None:
    """Atomically write *text* to *path*, preserving BOM/EOL and retrying transient locks."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if eol != "\n":
        normalized = normalized.replace("\n", eol)
    encoding = "utf-8-sig" if has_bom else "utf-8"
    payload_bytes = normalized.encode(encoding)

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload_bytes)
            handle.flush()
            os.fsync(handle.fileno())

        # Retry briefly on PermissionError to survive transient Windows/OneDrive/AV locks.
        for attempt in range(3):
            try:
                os.replace(tmp_path, path)
                return
            except PermissionError:
                if attempt == 2:
                    raise
                time.sleep(0.15 * (attempt + 1))
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _update_block_scalar_state(line: str, active_indent: int | None) -> tuple[bool, int | None]:
    """Track YAML literal/folded block scalars so embedded lines are not split as keys.

    Returns:
        Tuple of ``(is_line_inside_block, next_active_indent)``.
    """
    if active_indent is not None:
        if line.strip() == "":
            return True, active_indent
        indent = len(line) - len(line.lstrip(" "))
        if indent >= active_indent:
            return True, active_indent
        # Dedented out of the block scalar; evaluate current line normally below.

    stripped = line.lstrip(" ")
    if stripped.startswith("#") or not stripped:
        return False, None

    if _BLOCK_SCALAR_OPEN_RE.search(line.rstrip()):
        # Content inside a block scalar must be indented deeper than its parent line.
        parent_indent = len(line) - len(stripped)
        return False, parent_indent + 1
    return False, None


@dataclass
class _Section:
    """Top-level YAML section (e.g., ``server``, ``sources``, ``tabs``) and its leading comments."""

    key: str
    lead_comments: list[str] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)


@dataclass
class _Entry:
    """Child mapping entry or list item with immediately preceding comment lines."""

    key: str
    lead_comments: list[str] = field(default_factory=list)
    raw_lines: list[str] = field(default_factory=list)


def _split_top_level_sections(lines: list[str]) -> tuple[list[str], list[_Section]]:
    """Split raw YAML lines into preamble comments and top-level key sections."""
    preamble: list[str] = []
    sections: list[_Section] = []
    pending_comments: list[str] = []
    current: _Section | None = None
    block_indent: int | None = None

    def _flush_pending_to_prev() -> None:
        """Append buffered comment lines to the preceding section or file preamble."""
        if not pending_comments:
            return
        if current is not None:
            current.lines.extend(pending_comments)
        else:
            preamble.extend(pending_comments)
        pending_comments.clear()

    for line in lines:
        in_block, block_indent = _update_block_scalar_state(line, block_indent)
        if in_block:
            if current is not None:
                current.lines.append(line)
            else:
                preamble.append(line)
            continue

        if line.startswith("#"):
            pending_comments.append(line)
            continue

        if line.strip() == "":
            _flush_pending_to_prev()
            if current is not None:
                current.lines.append(line)
            else:
                preamble.append(line)
            continue

        match = _TOP_KEY_RE.match(line)
        if match:
            current = _Section(key=match.group(1), lead_comments=list(pending_comments), lines=[line])
            pending_comments.clear()
            sections.append(current)
            continue

        _flush_pending_to_prev()
        if current is not None:
            current.lines.append(line)
        else:
            preamble.append(line)

    _flush_pending_to_prev()
    return preamble, sections


def _split_mapping_entries(
    body_lines: list[str],
    default_indent: int = 2,
) -> tuple[list[str], list[_Entry], list[str]]:
    """Split indented mapping entries while keeping attached comments and trailing examples."""
    leading_lines: list[str] = []
    entries: list[_Entry] = []
    pending_comments: list[str] = []
    entry_indent: int | None = None
    block_indent: int | None = None

    # Detect indentation from the first active child key when present.
    probe_indent: int | None = None
    for line in body_lines:
        in_block, probe_indent = _update_block_scalar_state(line, probe_indent)
        if in_block:
            continue
        stripped = line.lstrip(" ")
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(stripped)
        if indent > 0 and _TOP_KEY_RE.match(stripped):
            entry_indent = indent
            break
    if entry_indent is None:
        entry_indent = default_indent

    key_re = re.compile(rf"^ {{{entry_indent}}}([A-Za-z0-9_.-]+)\s*:(?:\s|$)")

    def _flush_pending_to_prev() -> None:
        """Append buffered comment lines to the preceding mapping entry or leading block."""
        if not pending_comments:
            return
        if entries:
            entries[-1].raw_lines.extend(pending_comments)
        else:
            leading_lines.extend(pending_comments)
        pending_comments.clear()

    for line in body_lines:
        in_block, block_indent = _update_block_scalar_state(line, block_indent)
        if in_block:
            if entries:
                entries[-1].raw_lines.append(line)
            else:
                leading_lines.append(line)
            continue

        stripped = line.lstrip(" ")
        if stripped.startswith("#"):
            pending_comments.append(line)
            continue

        if stripped == "":
            _flush_pending_to_prev()
            if entries:
                entries[-1].raw_lines.append(line)
            else:
                leading_lines.append(line)
            continue

        match = key_re.match(line)
        if match:
            entries.append(
                _Entry(
                    key=match.group(1),
                    lead_comments=list(pending_comments),
                    raw_lines=[line],
                )
            )
            pending_comments.clear()
            continue

        _flush_pending_to_prev()
        if entries:
            entries[-1].raw_lines.append(line)
        else:
            leading_lines.append(line)

    # Trailing comments (e.g., commented-out Phase 2 examples) belong at the end of the section.
    trailing_lines: list[str] = []
    if pending_comments:
        trailing_lines = list(pending_comments)
        pending_comments.clear()

    # Move trailing blank/comment tail out of the final active entry into trailing_lines.
    if entries:
        tail: list[str] = []
        raw = entries[-1].raw_lines
        while raw and (raw[-1].strip() == "" or raw[-1].lstrip(" ").startswith("#")):
            tail.append(raw.pop())
        tail.reverse()
        trailing_lines = tail + trailing_lines

    return leading_lines, entries, trailing_lines


def _split_list_items(
    body_lines: list[str],
    item_indent: int,
) -> tuple[list[str], list[_Entry], list[str]]:
    """Split a YAML sequence of mappings at *item_indent* while preserving comments."""
    leading_lines: list[str] = []
    items: list[_Entry] = []
    pending_comments: list[str] = []
    block_indent: int | None = None
    dash_prefix = " " * item_indent + "- "

    def _flush_pending_to_prev() -> None:
        """Append buffered comment lines to the preceding list item or leading block."""
        if not pending_comments:
            return
        if items:
            items[-1].raw_lines.extend(pending_comments)
        else:
            leading_lines.extend(pending_comments)
        pending_comments.clear()

    for line in body_lines:
        in_block, block_indent = _update_block_scalar_state(line, block_indent)
        if in_block:
            if items:
                items[-1].raw_lines.append(line)
            else:
                leading_lines.append(line)
            continue

        stripped = line.lstrip(" ")
        if stripped.startswith("#"):
            pending_comments.append(line)
            continue

        if stripped == "":
            _flush_pending_to_prev()
            if items:
                items[-1].raw_lines.append(line)
            else:
                leading_lines.append(line)
            continue

        if line.startswith(dash_prefix) or line == " " * item_indent + "-":
            items.append(
                _Entry(
                    key=str(len(items)),
                    lead_comments=list(pending_comments),
                    raw_lines=[line],
                )
            )
            pending_comments.clear()
            continue

        _flush_pending_to_prev()
        if items:
            items[-1].raw_lines.append(line)
        else:
            leading_lines.append(line)

    trailing_lines: list[str] = list(pending_comments)
    if items:
        tail: list[str] = []
        raw = items[-1].raw_lines
        while raw and (raw[-1].strip() == "" or raw[-1].lstrip(" ").startswith("#")):
            tail.append(raw.pop())
        tail.reverse()
        trailing_lines = tail + trailing_lines

    return leading_lines, items, trailing_lines


def _strip_outer_blank_lines(lines: list[str]) -> list[str]:
    """Remove leading and trailing empty lines from a block without altering interior lines."""
    start = 0
    end = len(lines)
    while start < end and lines[start].strip() == "":
        start += 1
    while end > start and lines[end - 1].strip() == "":
        end -= 1
    return lines[start:end]


def _format_scalar_value(val: Any) -> str:
    """Format a scalar Python value as a single-line YAML literal."""
    dumped = yaml.dump(
        val,
        Dumper=_DazzleDumper,
        allow_unicode=True,
        default_flow_style=True,
        width=120,
    ).strip()
    # PyYAML appends document-end '...' for bare top-level scalars in some versions.
    if dumped.endswith("\n..."):
        dumped = dumped[:-4].strip()
    return dumped


def _patch_server_section(
    section_lines: list[str],
    old_server: dict[str, Any],
    new_server: dict[str, Any],
) -> list[str]:
    """Patch the ``server:`` section while preserving existing inline and leading comments."""
    if old_server == new_server:
        return section_lines

    header = section_lines[0] if section_lines else "server:"
    if not new_server:
        return ["server: {}"]

    leading, entries, trailing = _split_mapping_entries(section_lines[1:], default_indent=2)
    entry_map = {entry.key: entry for entry in entries}
    out: list[str] = [header if ":" in header else "server:"]
    if out[0].strip().endswith("{}"):
        out[0] = "server:"
    out.extend(leading)

    for key, val in new_server.items():
        entry = entry_map.get(key)
        if entry is not None and key in old_server and old_server[key] == val:
            out.extend(entry.lead_comments)
            out.extend(entry.raw_lines)
            continue

        if entry is not None:
            out.extend(entry.lead_comments)
            if (
                len(entry.raw_lines) == 1
                and not isinstance(val, (dict, list))
                and "\n" not in str(val or "")
            ):
                comment_match = _INLINE_COMMENT_RE.match(entry.raw_lines[0])
                inline_comment = comment_match.group(2) if comment_match else ""
                out.append(f"  {key}: {_format_scalar_value(val)}{inline_comment}")
                continue

        out.extend(_dump_yaml_lines({key: val}, indent=2))

    out.extend(trailing)
    return out


def _patch_sources_section(
    section_lines: list[str],
    old_sources: dict[str, Any],
    new_sources: dict[str, Any],
) -> list[str]:
    """Patch the ``sources:`` section, keeping unchanged sources and trailing comments verbatim."""
    if old_sources == new_sources:
        return section_lines

    leading, entries, trailing = _split_mapping_entries(section_lines[1:], default_indent=2)
    entry_map = {entry.key: entry for entry in entries}

    if not new_sources:
        out = ["sources: {}"]
        if trailing:
            out.extend(trailing)
        return out

    out = ["sources:"]
    out.extend(leading)

    sids = list(new_sources.keys())
    for idx, sid in enumerate(sids):
        val = new_sources[sid]
        entry = entry_map.get(sid)
        is_last = idx == len(sids) - 1

        if entry is not None and sid in old_sources and old_sources[sid] == val:
            raw_block = _strip_outer_blank_lines(entry.raw_lines)
            out.extend(entry.lead_comments)
            out.extend(raw_block)
        else:
            if entry is not None:
                out.extend(entry.lead_comments)
            out.extend(_dump_yaml_lines({sid: val}, indent=2))

        if not is_last:
            out.append("")

    if trailing:
        if trailing[0].strip() != "":
            out.append("")
        out.extend(trailing)
    return out


def _render_tab_lines(tab: dict[str, Any]) -> list[str]:
    """Render a single tab dictionary in Dazzle's idiomatic ``dashboard.yaml`` layout."""
    lines: list[str] = []
    name_val = _format_scalar_value(tab.get("name", "Tab"))
    lines.append(f"  - name: {name_val}")

    if "grid" in tab and tab["grid"] is not None:
        grid_line = _dump_yaml_lines({"grid": tab["grid"]}, indent=4)[0]
        lines.append(grid_line)

    # Preserve any unexpected extra top-level keys on a tab.
    for extra_key, extra_val in tab.items():
        if extra_key in {"name", "grid", "panels"}:
            continue
        lines.extend(_dump_yaml_lines({extra_key: extra_val}, indent=4))

    panels = tab.get("panels") or []
    if not panels:
        lines.append("    panels: []")
        return lines

    lines.append("    panels:")
    for p_idx, panel in enumerate(panels):
        panel_lines = _dump_yaml_lines([panel], indent=6)
        lines.extend(panel_lines)
        if p_idx < len(panels) - 1:
            lines.append("")
    return lines


def _patch_tab_panels_preserving_unchanged(
    old_tab_entry: _Entry,
    old_tab_dict: dict[str, Any],
    new_tab_dict: dict[str, Any],
) -> list[str] | None:
    """Attempt to patch a modified tab while preserving unchanged panel blocks verbatim."""
    # Only optimize when top-level keys of the tab other than 'panels' can be cleanly rewritten
    # and the existing tab had a block 'panels:' section.
    panels_idx: int | None = None
    for idx, line in enumerate(old_tab_entry.raw_lines):
        if re.match(r"^    panels\s*:\s*$", line):
            panels_idx = idx
            break
    if panels_idx is None:
        return None

    old_panels = old_tab_dict.get("panels") or []
    new_panels = new_tab_dict.get("panels") or []
    _, old_panel_entries, trailing = _split_list_items(
        old_tab_entry.raw_lines[panels_idx + 1 :],
        item_indent=6,
    )
    if len(old_panel_entries) != len(old_panels):
        return None

    used: set[int] = set()
    lines: list[str] = []
    lines.append(f"  - name: {_format_scalar_value(new_tab_dict.get('name', 'Tab'))}")
    if "grid" in new_tab_dict and new_tab_dict["grid"] is not None:
        lines.append(_dump_yaml_lines({"grid": new_tab_dict["grid"]}, indent=4)[0])
    for extra_key, extra_val in new_tab_dict.items():
        if extra_key in {"name", "grid", "panels"}:
            continue
        lines.extend(_dump_yaml_lines({extra_key: extra_val}, indent=4))

    if not new_panels:
        lines.append("    panels: []")
        if trailing:
            lines.extend(trailing)
        return lines

    lines.append("    panels:")
    for p_idx, new_panel in enumerate(new_panels):
        matched_idx: int | None = None
        if p_idx < len(old_panels) and p_idx not in used and old_panels[p_idx] == new_panel:
            matched_idx = p_idx
        else:
            for cand_idx, cand_panel in enumerate(old_panels):
                if cand_idx not in used and cand_panel == new_panel:
                    matched_idx = cand_idx
                    break

        if matched_idx is not None:
            used.add(matched_idx)
            entry = old_panel_entries[matched_idx]
            lines.extend(entry.lead_comments)
            lines.extend(_strip_outer_blank_lines(entry.raw_lines))
        else:
            lines.extend(_dump_yaml_lines([new_panel], indent=6))

        if p_idx < len(new_panels) - 1:
            lines.append("")

    if trailing:
        lines.extend(trailing)
    return lines


def _patch_tabs_section(
    section_lines: list[str],
    old_tabs: list[dict[str, Any]],
    new_tabs: list[dict[str, Any]],
) -> list[str]:
    """Patch the ``tabs:`` section while keeping unchanged tabs and panels verbatim."""
    if old_tabs == new_tabs:
        return section_lines

    leading, entries, trailing = _split_list_items(section_lines[1:], item_indent=2)
    if not new_tabs:
        out = ["tabs: []"]
        if trailing:
            out.extend(trailing)
        return out

    out = ["tabs:"]
    out.extend(leading)
    used: set[int] = set()

    for idx, new_tab in enumerate(new_tabs):
        # First prefer an identical tab at the same index or anywhere unused.
        matched_exact: int | None = None
        if idx < len(old_tabs) and idx not in used and old_tabs[idx] == new_tab:
            matched_exact = idx
        else:
            for cand_idx, cand_tab in enumerate(old_tabs):
                if cand_idx not in used and cand_tab == new_tab:
                    matched_exact = cand_idx
                    break

        if matched_exact is not None and matched_exact < len(entries):
            used.add(matched_exact)
            entry = entries[matched_exact]
            out.extend(entry.lead_comments)
            out.extend(_strip_outer_blank_lines(entry.raw_lines))
        else:
            # Match by tab name (or same index if single-renamed) so unchanged panels stay verbatim.
            matched_by_name: int | None = None
            new_name = new_tab.get("name")
            for cand_idx, cand_tab in enumerate(old_tabs):
                if cand_idx not in used and cand_tab.get("name") == new_name:
                    matched_by_name = cand_idx
                    break
            if matched_by_name is None and idx < len(old_tabs) and idx not in used:
                matched_by_name = idx

            if matched_by_name is not None and matched_by_name < len(entries):
                used.add(matched_by_name)
                old_entry = entries[matched_by_name]
                out.extend(old_entry.lead_comments)
                patched = _patch_tab_panels_preserving_unchanged(
                    old_entry, old_tabs[matched_by_name], new_tab
                )
                if patched is not None:
                    out.extend(patched)
                else:
                    out.extend(_render_tab_lines(new_tab))
            else:
                out.extend(_render_tab_lines(new_tab))

        if idx < len(new_tabs) - 1:
            out.append("")

    if trailing:
        out.extend(trailing)
    return out


def update_dashboard_yaml(
    raw_yaml: str,
    *,
    server: dict[str, Any] | None = None,
    sources: dict[str, Any] | None = None,
    tabs: list[dict[str, Any]] | None = None,
) -> str:
    """Apply partial updates to raw ``dashboard.yaml`` text without losing comments or ``${VAR}``.

    Only sections explicitly passed as non-``None`` are rewritten; untouched sections,
    file headers, inline comments, and commented-out examples are preserved verbatim.
    """
    normalized = raw_yaml.replace("\r\n", "\n").replace("\r", "\n")
    old_data = yaml.safe_load(normalized) or {}
    if not isinstance(old_data, dict):
        raise ValueError("dashboard.yaml root must be a YAML mapping.")

    old_server = old_data.get("server") if isinstance(old_data.get("server"), dict) else {}
    old_sources = old_data.get("sources") if isinstance(old_data.get("sources"), dict) else {}
    old_tabs = old_data.get("tabs") if isinstance(old_data.get("tabs"), list) else []

    lines = normalized.splitlines()
    preamble, sections = _split_top_level_sections(lines)

    seen_keys: set[str] = set()
    out_lines: list[str] = list(preamble)

    for sec in sections:
        seen_keys.add(sec.key)
        out_lines.extend(sec.lead_comments)
        if sec.key == "server" and server is not None:
            patched = _patch_server_section(sec.lines, old_server, server)
            out_lines.extend(patched)
        elif sec.key == "sources" and sources is not None:
            patched = _patch_sources_section(sec.lines, old_sources, sources)
            out_lines.extend(patched)
        elif sec.key == "tabs" and tabs is not None:
            patched = _patch_tabs_section(sec.lines, old_tabs, tabs)
            out_lines.extend(patched)
        else:
            out_lines.extend(sec.lines)

    # Append any newly introduced top-level sections that did not exist in the file.
    def _ensure_trailing_blank() -> None:
        """Insert a blank separator line before appending a new top-level section."""
        if out_lines and out_lines[-1].strip() != "":
            out_lines.append("")

    if server is not None and "server" not in seen_keys:
        _ensure_trailing_blank()
        out_lines.extend(_patch_server_section(["server:"], {}, server))
    if sources is not None and "sources" not in seen_keys:
        _ensure_trailing_blank()
        out_lines.extend(_patch_sources_section(["sources:"], {}, sources))
    if tabs is not None and "tabs" not in seen_keys:
        _ensure_trailing_blank()
        out_lines.extend(_patch_tabs_section(["tabs:"], [], tabs))

    result = "\n".join(out_lines).rstrip("\n")
    return f"{result}\n" if result else ""


def validate_raw_yaml(raw_yaml: str, base_dir: Path) -> tuple[DashboardConfig, dict[str, Any]]:
    """Parse and validate raw YAML text against Dazzle's full config and connector schemas.

    Loads a sibling ``.env`` file (if present) before expanding ``${VAR}`` placeholders,
    validates ``DashboardConfig``, and checks every source's connector type and durations.
    """
    env_file = base_dir / ".env"
    if env_file.exists():
        load_dotenv(env_file, override=False)

    raw_data = yaml.safe_load(raw_yaml)
    if raw_data is None:
        raw_data = {}
    if not isinstance(raw_data, dict):
        raise ValueError("dashboard.yaml root must be a YAML mapping (dictionary).")

    expanded = expand_env_vars(raw_data)
    config = DashboardConfig.model_validate(expanded)

    for source_id, source_cfg in config.sources.items():
        if source_cfg.type not in SOURCE_FETCHERS:
            supported = ", ".join(sorted(SOURCE_FETCHERS))
            raise ValueError(
                f"Source '{source_id}' has unknown type '{source_cfg.type}'. Supported types: {supported}."
            )
        # Trigger duration parsing so malformed interval/stale_after strings fail before saving.
        _ = source_cfg.interval_seconds
        _ = source_cfg.stale_after_seconds

    return config, raw_data


def clean_source_config(raw: dict[str, Any]) -> dict[str, Any]:
    """Strip ``None`` and empty optional values so serialized source YAML stays concise."""
    cleaned: dict[str, Any] = {}
    for key, val in raw.items():
        if val is None or val == "":
            continue
        if key in {"watch", "record_history"} and val is False:
            continue
        if key == "history_limit" and val == 500:
            continue
        if isinstance(val, dict) and not val:
            continue
        cleaned[key] = val
    return cleaned


def clean_panel_config(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize a panel dictionary for YAML serialization without injecting synthetic IDs."""
    cleaned: dict[str, Any] = {}
    if raw.get("id"):
        cleaned["id"] = raw["id"]
    cleaned["title"] = raw.get("title") or "Untitled Panel"
    if raw.get("source"):
        cleaned["source"] = raw["source"]
    if raw.get("col_span") and int(raw["col_span"]) > 1:
        cleaned["col_span"] = int(raw["col_span"])
    if raw.get("row_span") and int(raw["row_span"]) > 1:
        cleaned["row_span"] = int(raw["row_span"])
    if raw.get("transform"):
        cleaned["transform"] = raw["transform"]

    visual = dict(raw.get("visual") or {})
    cleaned_visual: dict[str, Any] = {}
    for k, v in visual.items():
        if v is None or v == "":
            continue
        if isinstance(v, list) and not v:
            continue
        if isinstance(v, dict) and not v:
            continue
        cleaned_visual[k] = v
    cleaned["visual"] = cleaned_visual
    return cleaned


def extract_source_fields(
    state: SourceState | None,
    source_cfg: SourceConfig | None = None,
) -> list[str]:
    """Discover column/metric field names from a cached source payload for UI autocomplete."""
    fields: list[str] = []
    seen: set[str] = set()

    def _add(name: str) -> None:
        """Record a non-empty field name once while preserving discovery order."""
        if name and name not in seen:
            seen.add(name)
            fields.append(name)

    if state is not None and state.payload is not None:
        data = state.payload.data
        if isinstance(data, list) and data:
            for row in data[:25]:
                if isinstance(row, dict):
                    for key in row.keys():
                        _add(str(key))
        elif isinstance(data, dict):
            for key in data.keys():
                _add(str(key))

    if source_cfg is not None and source_cfg.record_history:
        _add("recorded_at")

    return fields
