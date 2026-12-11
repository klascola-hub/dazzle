"""Lightweight password authentication and HMAC-signed session cookies for home-network hosting."""

from __future__ import annotations

import hashlib
import hmac
import html
import os
import secrets
import time
from pathlib import Path

SESSION_COOKIE_NAME = "dazzle_session"
SESSION_TTL_SECONDS = 7 * 24 * 3600  # 7 days


class AuthManager:
    """Manages optional password login when `server.network_access: true`."""

    def __init__(self, secret_dir: Path) -> None:
        """Initialize the auth manager and load/create a persistent local signing salt."""
        self._secret_file = secret_dir / "session_secret"
        self._salt = self._load_or_create_salt()

    def _load_or_create_salt(self) -> str:
        """Load the per-instance HMAC salt from disk or generate a new 256-bit hex salt."""
        try:
            if self._secret_file.is_file():
                existing = self._secret_file.read_text(encoding="utf-8").strip()
                if len(existing) >= 32:
                    return existing
            self._secret_file.parent.mkdir(parents=True, exist_ok=True)
            new_salt = secrets.token_hex(32)
            self._secret_file.write_text(new_salt, encoding="utf-8")
            if os.name != "nt":
                try:
                    os.chmod(self._secret_file, 0o600)
                except OSError:
                    pass
            return new_salt
        except OSError:
            return secrets.token_hex(32)

    @staticmethod
    def resolve_password(configured_password: str | None) -> str | None:
        """Return the effective password from config or DAZZLE_PASSWORD env var."""
        pw = configured_password or os.environ.get("DAZZLE_PASSWORD")
        if pw is None:
            return None
        cleaned = str(pw).strip()
        # Ignore unexpanded ${DAZZLE_PASSWORD} placeholder
        if not cleaned or (cleaned.startswith("${") and cleaned.endswith("}")):
            return None
        return cleaned

    def _signing_key(self, password: str) -> bytes:
        """Derive an HMAC signing key binding both the instance salt and current password.

        Changing ``DAZZLE_PASSWORD`` automatically invalidates all previously issued cookies.
        """
        return hashlib.sha256(f"dazzle-session:{self._salt}:{password}".encode("utf-8")).digest()

    def verify_password(self, candidate: str, expected_password: str) -> bool:
        """Perform a constant-time comparison between a submitted password and expected secret."""
        return hmac.compare_digest(candidate.encode("utf-8"), expected_password.encode("utf-8"))

    def create_session_token(self, password: str, *, ttl: int = SESSION_TTL_SECONDS) -> str:
        """Issue an HMAC-SHA256 signed ``<expires_at>.<hex_sig>`` session cookie token."""
        expires_at = int(time.time()) + ttl
        payload = f"{expires_at}"
        sig = hmac.new(self._signing_key(password), payload.encode("ascii"), hashlib.sha256).hexdigest()
        return f"{payload}.{sig}"

    def verify_session_token(self, token: str | None, expected_password: str) -> bool:
        """Validate a session cookie's expiry timestamp and HMAC signature in constant time."""
        if not token or "." not in token:
            return False
        payload, sig = token.split(".", 1)
        try:
            expires_at = int(payload)
        except ValueError:
            return False
        if expires_at < int(time.time()):
            return False
        expected_sig = hmac.new(
            self._signing_key(expected_password),
            payload.encode("ascii"),
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(sig, expected_sig)


def render_login_html(title: str = "Dazzle", error: str | None = None) -> str:
    """Render the standalone dark-mode HTML password login page for LAN hosting mode."""
    safe_title = html.escape(title)
    err_block = (
        f'<div class="login-error">{html.escape(error)}</div>' if error else ""
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{safe_title} — Sign In</title>
  <style>
    :root {{
      --bg: #0b1120;
      --surface: #111827;
      --border: #1f2937;
      --border-strong: #334155;
      --text: #e2e8f0;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --alert: #f87171;
    }}
    * {{ box-sizing: border-box; }}
    html, body {{
      margin: 0; height: 100%; background: var(--bg); color: var(--text);
      font-family: Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      display: grid; place-items: center;
    }}
    .login-card {{
      width: min(360px, 92vw);
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 24px;
      display: flex;
      flex-direction: column;
      gap: 14px;
    }}
    .brand {{ font-size: 20px; font-weight: 700; color: var(--accent); }}
    .sub {{ font-size: 13px; color: var(--muted); line-height: 1.45; }}
    input[type="password"] {{
      width: 100%; padding: 9px 11px; border-radius: 7px;
      border: 1px solid var(--border-strong); background: var(--bg); color: var(--text);
      font-size: 14px;
    }}
    button {{
      width: 100%; padding: 9px 12px; border-radius: 7px; cursor: pointer;
      border: 1px solid rgba(56, 189, 248, 0.45);
      background: rgba(56, 189, 248, 0.16); color: var(--accent);
      font-weight: 600; font-size: 14px;
    }}
    button:hover {{ background: rgba(56, 189, 248, 0.24); }}
    .login-error {{
      background: rgba(248, 113, 113, 0.14);
      border: 1px solid rgba(248, 113, 113, 0.4);
      color: #fecaca;
      padding: 8px 10px;
      border-radius: 7px;
      font-size: 12px;
    }}
  </style>
</head>
<body>
  <form class="login-card" method="post" action="/login">
    <div class="brand">{safe_title}</div>
    <div class="sub">Network hosting mode is enabled. Enter your dashboard password to continue.</div>
    {err_block}
    <input type="password" name="password" placeholder="Dashboard password" autofocus required />
    <button type="submit">Unlock Dashboard</button>
  </form>
</body>
</html>
"""
