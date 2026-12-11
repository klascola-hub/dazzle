"""HTTP/JSON API and RSS/Atom feed data sources (stocks, news, REST endpoints)."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import httpx

from dazzle.config import SourceConfig
from dazzle.models import SourcePayload


def _extract_json_path(data: Any, path: str | None) -> Any:
    """Traverse a dot-separated path (supporting dict keys and numeric list indices).

    Args:
        data: Parsed JSON root value.
        path: Dot-delimited selector such as ``"data.quotes"`` or ``"results.0"``.

    Returns:
        The nested value at *path*, or *data* unchanged when *path* is empty.

    Raises:
        KeyError: If any segment cannot be resolved against the current node.
    """
    if not path:
        return data
    current = data
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.isdigit():
            current = current[int(part)]
        else:
            raise KeyError(f"JSON path segment '{part}' not found.")
    return current


def fetch_http_json(source_cfg: SourceConfig, _base_dir: Path) -> SourcePayload:
    """Fetch a JSON REST endpoint and normalize it into a tabular or metric payload.

    Args:
        source_cfg: Validated YAML source config (expects ``url``; optional
            ``headers``, ``params``, ``timeout``, and ``json_path``).
        _base_dir: Unused workspace directory parameter for uniform connector signature.

    Returns:
        A ``tabular`` payload when the extracted value is a JSON list, otherwise ``metric``.
    """
    params = source_cfg.extra_params()
    url = params.get("url")
    if not url:
        raise ValueError("http/http_json source requires a 'url' setting.")
    headers = params.get("headers") or {"User-Agent": "DazzleDashboard/0.1"}
    query_params = params.get("params") or None
    timeout = float(params.get("timeout", 15))
    json_path = params.get("json_path")

    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        resp = client.get(str(url), headers=headers, params=query_params)
        resp.raise_for_status()
        raw = resp.json()

    extracted = _extract_json_path(raw, json_path)
    if isinstance(extracted, list):
        rows = [item if isinstance(item, dict) else {"value": item} for item in extracted]
        return SourcePayload(shape="tabular", data=rows, meta={"url": str(url), "rows": len(rows)})
    if isinstance(extracted, dict):
        return SourcePayload(shape="metric", data=extracted, meta={"url": str(url)})
    return SourcePayload(shape="metric", data={"value": extracted}, meta={"url": str(url)})


def _strip_ns(tag: str) -> str:
    """Strip an XML namespace prefix (``{http://...}tag`` -> ``tag``) for RSS/Atom parsing."""
    return tag.split("}", 1)[-1] if "}" in tag else tag


def fetch_rss(source_cfg: SourceConfig, _base_dir: Path) -> SourcePayload:
    """Fetch an RSS 2.0 or Atom feed into a clean tabular list of items."""
    params = source_cfg.extra_params()
    url = params.get("url")
    if not url:
        raise ValueError("rss source requires a 'url' setting.")
    limit = int(params.get("limit", 25))
    timeout = float(params.get("timeout", 15))
    headers = params.get("headers") or {"User-Agent": "DazzleDashboard/0.1"}

    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        resp = client.get(str(url), headers=headers)
        resp.raise_for_status()
        root = ET.fromstring(resp.text)

    items: list[dict[str, Any]] = []
    root_name = _strip_ns(root.tag).lower()

    if root_name == "feed":
        # Atom feed
        for entry in root:
            if _strip_ns(entry.tag) != "entry":
                continue
            title = ""
            link = ""
            published = ""
            summary = ""
            for child in entry:
                cname = _strip_ns(child.tag)
                if cname == "title" and child.text:
                    title = child.text.strip()
                elif cname == "link":
                    link = child.attrib.get("href", link)
                elif cname in {"updated", "published"} and child.text:
                    published = child.text.strip()
                elif cname in {"summary", "content"} and child.text:
                    summary = child.text.strip()
            items.append({"title": title, "published": published, "link": link, "summary": summary})
    else:
        # RSS 2.0
        for item in root.iter():
            if _strip_ns(item.tag) != "item":
                continue
            row = {"title": "", "published": "", "link": "", "summary": ""}
            for child in item:
                cname = _strip_ns(child.tag)
                text_val = (child.text or "").strip()
                if cname == "title":
                    row["title"] = text_val
                elif cname == "link":
                    row["link"] = text_val
                elif cname in {"pubDate", "date"}:
                    row["published"] = text_val
                elif cname == "description":
                    row["summary"] = text_val
            items.append(row)

    items = items[:limit]
    return SourcePayload(shape="tabular", data=items, meta={"url": str(url), "rows": len(items)})
