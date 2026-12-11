"""SQL database data source (SQLite, SQL Server / ODBC, PostgreSQL, MySQL via SQLAlchemy).

Supports four connection styles in ``dashboard.yaml``:
1. Standard SQLAlchemy URLs (``connection: sqlite:///...``, ``postgresql://...``,
   ``mssql+pyodbc://...``).
2. Raw ODBC connection strings via ``odbc_connect:`` (or auto-detected in
   ``connection:`` whenever a ``Key=Value;...`` string has no ``://`` scheme).
3. Named system/user ODBC DSNs via ``dsn:`` (with optional ``username``/``password``).
4. Structured SQL Server fields (``server``/``host``, ``database``, ``driver``,
   ``trusted_connection``, ``username``, ``password``, ``encrypt``,
   ``trust_server_certificate``).
"""

from __future__ import annotations

import urllib.parse
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text

from dazzle.config import SourceConfig, resolve_path
from dazzle.models import SourcePayload

DEFAULT_MSSQL_ODBC_DRIVER = "ODBC Driver 17 for SQL Server"


def _escape_odbc_value(value: str) -> str:
    """Wrap an ODBC connection-string value in braces if it contains special delimiters.

    Per the ODBC ``SQLDriverConnect`` specification, values containing ``;``,
    ``{``, ``}``, or leading/trailing whitespace must be enclosed in braces with
    any literal ``}`` doubled as ``}}``.

    Args:
        value: Raw parameter value (for example a password or driver name).

    Returns:
        ODBC-safe attribute value string.
    """
    text_val = str(value)
    needs_braces = (
        any(ch in text_val for ch in ";{}")
        or text_val != text_val.strip()
        or " " in text_val
    )
    if needs_braces:
        escaped = text_val.replace("}", "}}")
        return f"{{{escaped}}}"
    return text_val


def _looks_like_odbc_string(connection: str) -> bool:
    """Return ``True`` if *connection* looks like a raw ODBC ``Key=Value;...`` string.

    Args:
        connection: User-provided ``connection`` string from YAML.

    Returns:
        ``True`` when the string has no URI scheme (``://``) and contains ODBC
        ``key=value`` assignments such as ``Driver=``, ``DSN=``, or ``Server=``.
    """
    stripped = connection.strip()
    if "://" in stripped or "=" not in stripped:
        return False
    lowered = stripped.lower()
    return any(token in lowered for token in ("driver=", "dsn=", "server=", "database=", "trusted_connection="))


def _normalize_sqlite_url(connection: str, base_dir: Path) -> str:
    """Resolve relative ``sqlite:///`` file paths against the ``dashboard.yaml`` directory.

    Leaves ``sqlite:///:memory:``, POSIX absolute paths (``sqlite:////...``), and
    Windows drive-letter paths (``sqlite:///C:/...``) untouched.

    Args:
        connection: SQLAlchemy connection URL.
        base_dir: Directory containing ``dashboard.yaml``.

    Returns:
        Connection URL with relative SQLite paths expanded to POSIX absolute paths.
    """
    prefix = "sqlite:///"
    if (
        connection.startswith(prefix)
        and not connection.startswith("sqlite:////")
        and connection != "sqlite:///:memory:"
    ):
        rel_part = connection[len(prefix) :]
        # Keep Windows drive-letter absolute paths like C:/... untouched.
        if not (len(rel_part) >= 2 and rel_part[1] == ":"):
            resolved = resolve_path(rel_part, base_dir)
            return f"sqlite:///{resolved.as_posix()}"
    return connection


def _odbc_to_sqlalchemy_url(odbc_str: str, dialect: str = "mssql") -> str:
    """Encode an ODBC connection string into a SQLAlchemy ``<dialect>+pyodbc`` URL.

    Args:
        odbc_str: Raw ODBC connection string (for example ``Driver={...};Server=...;``).
        dialect: SQLAlchemy dialect name (defaults to ``"mssql"`` for SQL Server).

    Returns:
        SQLAlchemy URL using the ``odbc_connect`` query parameter.
    """
    # URL-encode the entire ODBC string so special characters in passwords,
    # instance names (HOST\SQLEXPRESS), and driver braces survive URL parsing intact.
    encoded = urllib.parse.quote_plus(odbc_str.strip())
    clean_dialect = dialect.strip().lower() or "mssql"
    return f"{clean_dialect}+pyodbc:///?odbc_connect={encoded}"


def _build_structured_odbc_string(params: dict[str, Any]) -> str:
    """Assemble an ODBC connection string from structured YAML SQL Server / DSN fields.

    Args:
        params: Source YAML extra parameters containing ``dsn`` or ``server``/``host``.

    Returns:
        Semicolon-delimited ODBC connection string ready for ``pyodbc``.
    """
    parts: list[str] = []

    if params.get("dsn"):
        parts.append(f"DSN={_escape_odbc_value(str(params['dsn']))}")
        if params.get("database"):
            parts.append(f"DATABASE={_escape_odbc_value(str(params['database']))}")
    else:
        driver = str(params.get("driver") or DEFAULT_MSSQL_ODBC_DRIVER).strip()
        # Strip outer braces if the user already wrote "{ODBC Driver 17 for SQL Server}"
        # so _escape_odbc_value wraps them cleanly once.
        if driver.startswith("{") and driver.endswith("}"):
            driver = driver[1:-1]
        parts.append(f"DRIVER={{{driver}}}")

        server = str(params.get("server") or params.get("host") or "").strip()
        port = params.get("port")
        # ODBC SQL Server syntax uses "host,port" (comma-separated, not colon).
        if port is not None and "," not in server:
            server = f"{server},{port}"
        parts.append(f"SERVER={_escape_odbc_value(server)}")

        if params.get("database"):
            parts.append(f"DATABASE={_escape_odbc_value(str(params['database']))}")

    trusted = params.get("trusted_connection")
    if trusted is None:
        trusted = params.get("windows_auth")
    username = params.get("username") or params.get("user")
    password = params.get("password")

    if trusted:
        parts.append("Trusted_Connection=yes")
    elif username:
        parts.append(f"UID={_escape_odbc_value(str(username))}")
        if password is not None:
            parts.append(f"PWD={_escape_odbc_value(str(password))}")

    if "encrypt" in params and params["encrypt"] is not None:
        enc = params["encrypt"]
        enc_val = "yes" if enc is True else "no" if enc is False else str(enc)
        parts.append(f"Encrypt={enc_val}")

    if "trust_server_certificate" in params and params["trust_server_certificate"] is not None:
        tsc = params["trust_server_certificate"]
        tsc_val = "yes" if tsc is True else "no" if tsc is False else str(tsc)
        parts.append(f"TrustServerCertificate={tsc_val}")

    if params.get("timeout") is not None:
        parts.append(f"Connection Timeout={int(params['timeout'])}")

    return ";".join(parts) + ";"


def build_sql_connection_url(params: dict[str, Any], base_dir: Path) -> str:
    """Resolve SQL source parameters into a SQLAlchemy connection URL.

    Accepts ``odbc_connect``, ``dsn``, structured ``server``/``host`` fields,
    or a ``connection`` string (either a SQLAlchemy URL or an auto-detected
    raw ODBC connection string).

    Args:
        params: Extra YAML parameters from :class:`SourceConfig`.
        base_dir: Directory containing ``dashboard.yaml`` for relative SQLite paths.

    Returns:
        A valid SQLAlchemy connection URL string.

    Raises:
        ValueError: If no connection information was provided.
    """
    dialect = str(params.get("dialect") or "mssql")

    if params.get("odbc_connect"):
        return _odbc_to_sqlalchemy_url(str(params["odbc_connect"]), dialect=dialect)

    if params.get("dsn") or params.get("server") or params.get("host"):
        odbc_str = _build_structured_odbc_string(params)
        return _odbc_to_sqlalchemy_url(odbc_str, dialect=dialect)

    connection = params.get("connection")
    if not connection:
        raise ValueError(
            "sql source requires 'connection', 'odbc_connect', 'dsn', or 'server' settings."
        )

    conn_str = str(connection).strip()
    if _looks_like_odbc_string(conn_str):
        return _odbc_to_sqlalchemy_url(conn_str, dialect=dialect)

    return _normalize_sqlite_url(conn_str, base_dir)


def fetch_sql(source_cfg: SourceConfig, base_dir: Path) -> SourcePayload:
    """Execute a SQL query via SQLAlchemy/ODBC and return tabular or metric data.

    Args:
        source_cfg: Validated YAML source config (expects ``query`` plus one of
            ``connection``, ``odbc_connect``, ``dsn``, or ``server``).
        base_dir: Directory containing ``dashboard.yaml``.

    Returns:
        A ``tabular`` (default) or ``metric`` (when ``shape: metric``)
        :class:`SourcePayload`.

    Raises:
        ValueError: If ``query`` or connection details are missing.
        RuntimeError: If a required DBAPI driver such as ``pyodbc`` is not installed.
    """
    params = source_cfg.extra_params()
    query = params.get("query")
    if not query:
        raise ValueError("sql source requires a 'query' setting.")

    url = build_sql_connection_url(params, base_dir)
    query_params: dict[str, Any] = params.get("params") or {}

    try:
        # pool_pre_ping validates dropped connections (helpful across corporate VPN reconnects).
        engine = create_engine(url, pool_pre_ping=True)
    except ModuleNotFoundError as exc:
        if exc.name == "pyodbc":
            raise RuntimeError(
                "SQL Server / ODBC connections require the 'pyodbc' package. "
                "Install it with `pip install pyodbc` (or `pip install -e \".[mssql]\"`) "
                "and ensure the Microsoft ODBC Driver for SQL Server is installed."
            ) from exc
        raise RuntimeError(
            f"Missing database driver package '{exc.name}' for SQL connection. "
            f"Install it into your Dazzle virtual environment (e.g., `pip install {exc.name}`)."
        ) from exc

    try:
        with engine.connect() as conn:
            result = conn.execute(text(str(query)), query_params)
            columns = list(result.keys())
            rows = [dict(zip(columns, row)) for row in result.fetchall()]
    finally:
        engine.dispose()

    requested_shape = params.get("shape")
    if requested_shape == "metric":
        data = rows[0] if rows else {}
        return SourcePayload(shape="metric", data=data, meta={"rows": len(rows), "columns": columns})

    return SourcePayload(
        shape="tabular",
        data=rows,
        meta={"rows": len(rows), "columns": columns},
    )
