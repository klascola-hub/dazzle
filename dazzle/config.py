"""YAML configuration loader, environment variable expansion, and Pydantic schemas."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Callable, Literal

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

AVAILABLE_THEMES: tuple[str, ...] = (
    "midnight",
    "paper",
    "crimson_teal",
    "crimson_cobalt",
    "cobalt_amber",
    "emerald_rose",
)
ThemeName = Literal[
    "midnight",
    "paper",
    "crimson_teal",
    "crimson_cobalt",
    "cobalt_amber",
    "emerald_rose",
]

_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-(.*?))?\}")
_DURATION_PATTERN = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([smhd]?)\s*$", re.IGNORECASE)
_DURATION_MULTIPLIERS = {"": 1.0, "s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}


def parse_duration(value: str | int | float | None) -> float | None:
    """Parse a human duration like '30s', '5m', '1h', or numeric seconds."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        if value <= 0:
            raise ValueError(f"Interval must be positive, got {value}")
        return float(value)
    match = _DURATION_PATTERN.match(str(value))
    if not match:
        raise ValueError(f"Invalid duration '{value}'. Use formats like '30s', '5m', '1h'.")
    amount = float(match.group(1))
    unit = match.group(2).lower()
    if amount <= 0:
        raise ValueError(f"Interval must be positive, got '{value}'")
    return amount * _DURATION_MULTIPLIERS[unit]


# Sensitive environment variables blocked from expansion inside /api/config/test-source
# so preview requests cannot exfiltrate Google OAuth or dashboard login secrets.
_SENSITIVE_ENV_EXACT: frozenset[str] = frozenset({"DAZZLE_PASSWORD"})
_SENSITIVE_ENV_PREFIXES: tuple[str, ...] = ("GOOGLE_", "DAZZLE_GOOGLE_")


def is_sensitive_env_var(var_name: str) -> bool:
    """Return ``True`` if *var_name* holds Google OAuth or Dazzle auth credentials.

    Used to prevent ``/api/config/test-source`` preview requests from expanding and
    potentially exfiltrating sensitive environment variables to an external endpoint.
    """
    upper = var_name.upper()
    return upper in _SENSITIVE_ENV_EXACT or upper.startswith(_SENSITIVE_ENV_PREFIXES)


def expand_env_vars(
    value: Any,
    *,
    blocked_var_predicate: Callable[[str], bool] | None = None,
) -> Any:
    """Recursively expand ${VAR} and ${VAR:-default} placeholders in loaded YAML.

    Args:
        value: Arbitrary parsed YAML structure (str, list, dict, or scalar).
        blocked_var_predicate: Optional predicate returning ``True`` for env var names
            that must be rejected rather than expanded (raises ``ValueError``).

    Returns:
        Copy of *value* with allowed ``${VAR}`` placeholders expanded from ``os.environ``.
    """
    if isinstance(value, str):
        def _replace(match: re.Match[str]) -> str:
            """Substitute a single ${VAR} or ${VAR:-default} regex match from os.environ."""
            var_name = match.group(1)
            default = match.group(2)
            if blocked_var_predicate is not None and blocked_var_predicate(var_name):
                raise ValueError(
                    f"Environment variable '${{{var_name}}}' is restricted and cannot be expanded in test-source requests."
                )
            env_val = os.environ.get(var_name)
            if env_val is not None:
                return env_val
            return default if default is not None else match.group(0)

        return _ENV_PATTERN.sub(_replace, value)
    if isinstance(value, list):
        return [expand_env_vars(item, blocked_var_predicate=blocked_var_predicate) for item in value]
    if isinstance(value, dict):
        return {
            k: expand_env_vars(v, blocked_var_predicate=blocked_var_predicate)
            for k, v in value.items()
        }
    return value


def resolve_path(raw_path: str | Path, base_dir: Path) -> Path:
    """Resolve ~ and relative paths consistently across Linux and Windows."""
    expanded = Path(os.path.expandvars(str(raw_path))).expanduser()
    if expanded.is_absolute():
        return expanded
    return (base_dir / expanded).resolve()


def _normalize_host_entry(raw: str) -> str:
    """Normalize a single ``server.allowed_hosts`` entry for Starlette TrustedHostMiddleware.

    Strips whitespace, lowercases hostnames, wraps bare IPv6 literals (such as ``::1``)
    in square brackets, and validates wildcard syntax (only ``*`` or ``*.domain``).

    Args:
        raw: Raw hostname, IP address, or wildcard pattern from config/CLI.

    Returns:
        Normalized host pattern accepted by ``TrustedHostMiddleware``.

    Raises:
        ValueError: If the entry is empty or uses an unsupported wildcard pattern.
    """
    entry = raw.strip().lower()
    if not entry:
        raise ValueError("server.allowed_hosts entries cannot be empty.")
    if entry == "*":
        return "*"
    if "*" in entry:
        if not entry.startswith("*.") or "*" in entry[1:]:
            raise ValueError(
                f"Invalid server.allowed_hosts pattern '{raw}'. Use exact hostnames/IPs, '*', or '*.example.com'."
            )
        return entry
    # Wrap bare IPv6 literals like '::1' so they match Starlette's parse_host_header('[::1]:8000').
    if ":" in entry and not (entry.startswith("[") and entry.endswith("]")):
        return f"[{entry}]"
    return entry


class ServerConfig(BaseModel):
    """HTTP server binding, title, color theme, storage, Host allowlist, and optional LAN auth."""

    title: str = "Dazzle"
    theme: ThemeName = "midnight"
    host: str = "127.0.0.1"
    port: int = 8000
    network_access: bool = False
    password: str | None = None
    allowed_hosts: list[str] = Field(default_factory=list)
    db_path: str = ".dazzle/cache.db"

    @field_validator("theme", mode="before")
    @classmethod
    def _normalize_theme(cls, value: Any) -> str:
        """Normalize theme names case-insensitively and provide a helpful error on unknown names."""
        if value is None or str(value).strip() == "":
            return "midnight"
        cleaned = str(value).strip().lower()
        if cleaned not in AVAILABLE_THEMES:
            valid = ", ".join(AVAILABLE_THEMES)
            raise ValueError(f"Unknown server.theme '{value}'. Valid themes: {valid}.")
        return cleaned

    @property
    def effective_host(self) -> str:
        """Return ``0.0.0.0`` when home-network access is enabled, otherwise ``self.host``."""
        return "0.0.0.0" if self.network_access else self.host

    def effective_allowed_hosts(self, *, extra_hosts: list[str] | None = None) -> list[str]:
        """Compute the validated list of allowed HTTP ``Host`` header values.

        Always includes loopback addresses (``127.0.0.1``, ``localhost``, ``[::1]``)
        plus any non-wildcard ``server.host``. When ``network_access: true``, requires
        ``server.allowed_hosts`` to be configured explicitly (or ``["*"]`` as an
        explicit opt-out).

        Args:
            extra_hosts: Optional additional hostnames (e.g. from ``--host`` CLI override).

        Returns:
            Deduplicated list of normalized host patterns (or ``["*"]`` if wildcarded).

        Raises:
            ValueError: If ``network_access: true`` and ``allowed_hosts`` is empty,
                or if any entry has invalid wildcard syntax.
        """
        configured = [_normalize_host_entry(h) for h in self.allowed_hosts]
        extras = [
            _normalize_host_entry(h)
            for h in (extra_hosts or [])
            if h and h.strip() not in {"0.0.0.0", "::", "[::]"}
        ]
        if self.network_access and not configured:
            raise ValueError(
                "server.network_access is true, but server.allowed_hosts is not set. "
                "Add your server's LAN IP or hostname to server.allowed_hosts in dashboard.yaml "
                "(e.g. allowed_hosts: ['192.168.1.50']), or set allowed_hosts: ['*'] to opt out."
            )
        if "*" in configured or "*" in extras:
            return ["*"]

        allowed: list[str] = ["127.0.0.1", "localhost", "[::1]"]
        if self.host and self.host.strip() not in {"0.0.0.0", "::", "[::]"}:
            norm_host = _normalize_host_entry(self.host)
            if norm_host not in allowed:
                allowed.append(norm_host)
        for item in (*configured, *extras):
            if item not in allowed:
                allowed.append(item)
        return allowed


class SourceConfig(BaseModel):
    """Configuration for a single data source. Extra keys are passed to the connector."""

    model_config = ConfigDict(extra="allow")

    type: str
    interval: str | int | float | None = None
    watch: bool = False
    record_history: bool = False
    history_limit: int = 500
    transform: str | None = None
    stale_after: str | int | float | None = None

    @property
    def interval_seconds(self) -> float | None:
        """Return the polling interval converted to seconds, or ``None`` if disabled."""
        return parse_duration(self.interval)

    @property
    def stale_after_seconds(self) -> float | None:
        """Return the age threshold in seconds after which cached data is marked stale.

        Defaults to 2.5x the polling interval when ``stale_after`` is not explicitly set.
        """
        if self.stale_after is not None:
            return parse_duration(self.stale_after)
        interval = self.interval_seconds
        return interval * 2.5 if interval is not None else None

    def extra_params(self) -> dict[str, Any]:
        """Return connector-specific YAML keys not declared on the base schema."""
        return dict(self.model_extra or {})


class ThresholdConfig(BaseModel):
    """Warning and alert thresholds used to highlight KPIs, charts, and tabs."""

    warn: float | None = None
    alert: float | None = None
    direction: Literal["above", "below"] = "above"

    def evaluate(self, value: float | int | None) -> Literal["normal", "warn", "alert"]:
        """Evaluate a numeric value against configured ``warn`` and ``alert`` thresholds."""
        if value is None:
            return "normal"
        try:
            num = float(value)
        except (TypeError, ValueError):
            return "normal"
        if self.direction == "above":
            if self.alert is not None and num >= self.alert:
                return "alert"
            if self.warn is not None and num >= self.warn:
                return "warn"
        else:
            if self.alert is not None and num <= self.alert:
                return "alert"
            if self.warn is not None and num <= self.warn:
                return "warn"
        return "normal"


class VisualConfig(BaseModel):
    """Configuration for how a panel visualizes its data source."""

    model_config = ConfigDict(extra="allow")

    type: Literal["chart", "kpi", "table", "checklist", "markdown_card", "html", "agent", "agent_monitor"]
    # Chart options
    chart_type: Literal["line", "bar", "area", "scatter", "sparkline"] = "line"
    x: str | None = None
    y: str | list[str] | None = None
    color: str | None = None
    use_history: bool = False
    python_chart: str | None = None
    x_title: str | None = None
    y_title: str | None = None
    # KPI options
    value_field: str | None = None
    label: str | None = None
    prefix: str = ""
    suffix: str = ""
    decimals: int | None = None
    thresholds: ThresholdConfig | None = None
    # Table options
    columns: list[str] | None = None
    max_rows: int = 200
    # Markdown options
    collapsible: bool = True
    # HTML / iframe options
    iframe_url: str | None = None
    html: str | None = None
    # AI Agent & Monitor panel options (Antigravity `agy` and OpenAI `codex`)
    default_provider: Literal["auto", "agy", "codex"] = "auto"
    default_cwd: str | None = None
    default_mode: Literal["plan", "accept-edits", "auto"] = "accept-edits"
    default_model: str | None = None
    show_external_sessions: bool = True
    read_only: bool = False
    max_sessions: int = Field(default=8, ge=1, le=50)
    agent_tab: str | None = None


class PanelConfig(BaseModel):
    """Single grid card binding an optional data source to a visual renderer."""

    id: str | None = None
    title: str
    source: str | None = None
    visual: VisualConfig
    col_span: int = Field(default=1, ge=1)
    row_span: int = Field(default=1, ge=1)
    transform: str | None = None


class GridConfig(BaseModel):
    """Viewport-locked grid dimensions (rows x cols) for a dashboard tab."""

    rows: int = Field(default=2, ge=1, le=6)
    cols: int = Field(default=2, ge=1, le=6)


class TabConfig(BaseModel):
    """Named dashboard tab containing a grid definition and ordered list of panels."""

    name: str
    grid: GridConfig = Field(default_factory=GridConfig)
    panels: list[PanelConfig] = Field(default_factory=list)


class DashboardConfig(BaseModel):
    """Top-level validated schema for ``dashboard.yaml``."""

    server: ServerConfig = Field(default_factory=ServerConfig)
    sources: dict[str, SourceConfig] = Field(default_factory=dict)
    tabs: list[TabConfig] = Field(default_factory=list)

    @model_validator(mode="after")
    def _finalize_panels(self) -> "DashboardConfig":
        """Auto-generate deterministic panel IDs and verify all panel source references exist."""
        for tab_idx, tab in enumerate(self.tabs):
            for panel_idx, panel in enumerate(tab.panels):
                if not panel.id:
                    slug = re.sub(r"[^a-z0-9]+", "_", panel.title.lower()).strip("_") or "panel"
                    panel.id = f"t{tab_idx}_p{panel_idx}_{slug}"
                if panel.source and panel.source not in self.sources:
                    raise ValueError(
                        f"Panel '{panel.title}' references unknown source '{panel.source}'."
                    )
        return self


def load_config(config_path: str | Path) -> tuple[DashboardConfig, Path]:
    """Load dashboard.yaml (and sibling .env if present) into a validated DashboardConfig."""
    path = Path(config_path).expanduser().resolve()
    base_dir = path.parent
    env_file = base_dir / ".env"
    if env_file.exists():
        load_dotenv(env_file, override=False)

    raw_text = path.read_text(encoding="utf-8-sig")
    raw_data = yaml.safe_load(raw_text) or {}
    expanded = expand_env_vars(raw_data)
    config = DashboardConfig.model_validate(expanded)
    return config, base_dir
