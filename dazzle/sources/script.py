"""Shell command and drop-in Python plugin data sources (plus helper for loading callables)."""

from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path
from typing import Any, Callable

from dazzle.config import SourceConfig, resolve_path
from dazzle.models import SourcePayload


def split_python_spec(spec: str) -> tuple[str, str] | None:
    """Split 'path/to/file.py:func_name' safely, including Windows drive letters like C:\\..."""
    if ":" not in spec:
        return None
    raw_file, func_name = spec.rsplit(":", 1)
    if not raw_file.strip() or not func_name.isidentifier():
        return None
    return raw_file, func_name


def load_python_callable(spec: str, base_dir: Path) -> Callable[..., Any]:
    """Load a Python function from 'path/to/file.py:func_name' (freshly loaded for hot-reload)."""
    parts = split_python_spec(spec)
    if parts is None:
        raise ValueError(f"Python plugin spec '{spec}' must use format 'path/to/file.py:function_name'.")
    raw_file, func_name = parts
    file_path = resolve_path(raw_file, base_dir)
    if not file_path.exists():
        raise FileNotFoundError(f"Plugin file not found: {file_path}")

    module_name = f"dazzle_plugin_{abs(hash((str(file_path), file_path.stat().st_mtime_ns)))}"
    mod_spec = importlib.util.spec_from_file_location(module_name, str(file_path))
    if mod_spec is None or mod_spec.loader is None:
        raise ImportError(f"Could not load plugin module from {file_path}")
    module = importlib.util.module_from_spec(mod_spec)
    mod_spec.loader.exec_module(module)

    fn = getattr(module, func_name, None)
    if not callable(fn):
        raise AttributeError(f"Callable '{func_name}' not found in {file_path}")
    return fn


def coerce_to_payload(result: Any, default_meta: dict[str, Any] | None = None) -> SourcePayload:
    """Wrap raw Python return values (list, dict, str, SourcePayload) into a SourcePayload."""
    meta = dict(default_meta or {})
    if isinstance(result, SourcePayload):
        return result
    if isinstance(result, dict) and "shape" in result and "data" in result:
        return SourcePayload(
            shape=result["shape"],
            data=result["data"],
            meta={**meta, **result.get("meta", {})},
        )
    if isinstance(result, list):
        return SourcePayload(shape="tabular", data=result, meta={**meta, "rows": len(result)})
    if isinstance(result, dict):
        return SourcePayload(shape="metric", data=result, meta=meta)
    return SourcePayload(
        shape="markdown",
        data={
            "documents": [
                {
                    "name": meta.get("title", "Output"),
                    "frontmatter": {},
                    "markdown": str(result),
                    "html": f"<pre>{result}</pre>",
                    "sections": [{"title": None, "markdown": str(result), "html": f"<pre>{result}</pre>"}],
                }
            ]
        },
        meta=meta,
    )


def fetch_shell(source_cfg: SourceConfig, base_dir: Path) -> SourcePayload:
    """Execute a local shell command and wrap its stdout into a typed payload.

    In ``format: auto`` mode (default), valid JSON output is parsed into a
    ``tabular`` or ``metric`` payload; otherwise plain stdout is wrapped as a
    Markdown card.

    Args:
        source_cfg: Validated YAML source config (expects ``command``; optional
            ``cwd``, ``format``, and ``timeout``).
        base_dir: Directory containing ``dashboard.yaml``.

    Returns:
        Normalized :class:`SourcePayload` from the command output.

    Raises:
        RuntimeError: If the subprocess exits with a non-zero return code.
    """
    params = source_cfg.extra_params()
    command = params.get("command")
    if not command:
        raise ValueError("shell source requires a 'command' setting.")
    timeout = float(params.get("timeout", 30))
    cwd = resolve_path(params["cwd"], base_dir) if params.get("cwd") else base_dir

    proc = subprocess.run(
        str(command),
        shell=True,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
        raise RuntimeError(f"Command failed: {err}")

    output = proc.stdout.strip()
    fmt = str(params.get("format", "auto")).lower()

    if fmt in {"json", "auto"}:
        try:
            parsed = json.loads(output)
            return coerce_to_payload(parsed, {"command": str(command)})
        except json.JSONDecodeError:
            if fmt == "json":
                raise

    if fmt == "html":
        return SourcePayload(shape="html", data=output, meta={"command": str(command)})

    return coerce_to_payload(output, {"command": str(command)})


def fetch_python_plugin(source_cfg: SourceConfig, base_dir: Path) -> SourcePayload:
    """Load and execute a user-defined Python source function (``file.py:func``).

    Args:
        source_cfg: Validated YAML source config (expects ``module`` or ``callable``).
        base_dir: Directory containing ``dashboard.yaml``.

    Returns:
        Normalized :class:`SourcePayload` coerced from the plugin function's return value.
    """
    params = source_cfg.extra_params()
    spec = params.get("module") or params.get("callable")
    if not spec:
        raise ValueError("python source requires 'module: path/to/file.py:func' setting.")
    fn = load_python_callable(str(spec), base_dir)
    result = fn(params)
    return coerce_to_payload(result, {"module": str(spec)})
