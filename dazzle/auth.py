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


# Per-theme palette tokens for the standalone /login HTML page (kept in sync with styles.css).
_LOGIN_THEME_PALETTES: dict[str, dict[str, str]] = {
    "midnight": {
        "scheme": "dark",
        "bg": "#0b1120",
        "surface": "#111827",
        "border": "#1f2937",
        "border_strong": "#334155",
        "text": "#e2e8f0",
        "muted": "#94a3b8",
        "accent": "#38bdf8",
        "btn_bg": "rgba(56, 189, 248, 0.16)",
        "btn_hover": "rgba(56, 189, 248, 0.24)",
        "btn_border": "rgba(56, 189, 248, 0.45)",
        "btn_text": "#38bdf8",
        "card_top": "none",
        "alert_bg": "rgba(248, 113, 113, 0.14)",
        "alert_border": "rgba(248, 113, 113, 0.4)",
        "alert_text": "#fecaca",
    },
    "paper": {
        "scheme": "light",
        "bg": "#f4f3ef",
        "surface": "#ffffff",
        "border": "#e5e2dc",
        "border_strong": "#cbc6bc",
        "text": "#1c1917",
        "muted": "#57534e",
        "accent": "#1d4ed8",
        "btn_bg": "rgba(29, 78, 216, 0.10)",
        "btn_hover": "rgba(29, 78, 216, 0.18)",
        "btn_border": "rgba(29, 78, 216, 0.35)",
        "btn_text": "#1d4ed8",
        "card_top": "none",
        "alert_bg": "rgba(185, 28, 28, 0.08)",
        "alert_border": "rgba(185, 28, 28, 0.32)",
        "alert_text": "#991b1b",
    },
    "crimson_teal": {
        "scheme": "light",
        "bg": "#f3f4f6",
        "surface": "#ffffff",
        "border": "#e5e7eb",
        "border_strong": "#d1d5db",
        "text": "#111827",
        "muted": "#4b5563",
        "accent": "#dc2626",
        "btn_bg": "#0d9488",
        "btn_hover": "#0f766e",
        "btn_border": "#0f766e",
        "btn_text": "#ffffff",
        "card_top": "4px solid #dc2626",
        "alert_bg": "rgba(185, 28, 28, 0.09)",
        "alert_border": "rgba(185, 28, 28, 0.36)",
        "alert_text": "#991b1b",
    },
    "crimson_cobalt": {
        "scheme": "light",
        "bg": "#f3f4f6",
        "surface": "#ffffff",
        "border": "#e5e7eb",
        "border_strong": "#d1d5db",
        "text": "#111827",
        "muted": "#4b5563",
        "accent": "#dc2626",
        "btn_bg": "#1d4ed8",
        "btn_hover": "#1e40af",
        "btn_border": "#1e40af",
        "btn_text": "#ffffff",
        "card_top": "4px solid #dc2626",
        "alert_bg": "rgba(185, 28, 28, 0.09)",
        "alert_border": "rgba(185, 28, 28, 0.36)",
        "alert_text": "#991b1b",
    },
    "cobalt_amber": {
        "scheme": "light",
        "bg": "#eef2f8",
        "surface": "#ffffff",
        "border": "#dbe3ef",
        "border_strong": "#bfcce0",
        "text": "#0f172a",
        "muted": "#475569",
        "accent": "#1d4ed8",
        "btn_bg": "#ea580c",
        "btn_hover": "#c2410c",
        "btn_border": "#c2410c",
        "btn_text": "#ffffff",
        "card_top": "4px solid #1d4ed8",
        "alert_bg": "rgba(220, 38, 38, 0.09)",
        "alert_border": "rgba(220, 38, 38, 0.36)",
        "alert_text": "#991b1b",
    },
    "emerald_rose": {
        "scheme": "light",
        "bg": "#eef5f1",
        "surface": "#ffffff",
        "border": "#d6e6dd",
        "border_strong": "#b6d2c3",
        "text": "#111a16",
        "muted": "#465e53",
        "accent": "#059669",
        "btn_bg": "#e11d48",
        "btn_hover": "#be123c",
        "btn_border": "#be123c",
        "btn_text": "#ffffff",
        "card_top": "4px solid #059669",
        "alert_bg": "rgba(220, 38, 38, 0.09)",
        "alert_border": "rgba(220, 38, 38, 0.36)",
        "alert_text": "#991b1b",
    },
}

_RAINBOW_DARK: tuple[str, ...] = ("#ff595e", "#ff924c", "#ffca3a", "#4ade80", "#38bdf8", "#c084fc")
_RAINBOW_LIGHT: tuple[str, ...] = ("#e11d48", "#f97316", "#eab308", "#16a34a", "#2563eb", "#9333ea")


def _render_rainbow_title_html(title: str, *, dark: bool) -> str:
    """Wrap each non-space character of *title* in a bright rainbow-colored ``<span>``."""
    colors = _RAINBOW_DARK if dark else _RAINBOW_LIGHT
    spans: list[str] = []
    letter_idx = 0
    for ch in title:
        if ch.isspace():
            spans.append(html.escape(ch))
        else:
            color = colors[letter_idx % len(colors)]
            spans.append(f'<span style="color:{color}">{html.escape(ch)}</span>')
            letter_idx += 1
    return "".join(spans)


def render_login_html(
    title: str = "Dazzle",
    error: str | None = None,
    theme: str = "midnight",
) -> str:
    """Render the standalone themed HTML password login page for LAN hosting mode."""
    safe_title = html.escape(title)
    palette = _LOGIN_THEME_PALETTES.get((theme or "midnight").lower(), _LOGIN_THEME_PALETTES["midnight"])
    rainbow_brand = _render_rainbow_title_html(title, dark=(palette["scheme"] == "dark"))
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
      color-scheme: {palette["scheme"]};
      --bg: {palette["bg"]};
      --surface: {palette["surface"]};
      --border: {palette["border"]};
      --border-strong: {palette["border_strong"]};
      --text: {palette["text"]};
      --muted: {palette["muted"]};
      --accent: {palette["accent"]};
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
      border-top: {palette["card_top"]};
      border-radius: 12px;
      padding: 24px;
      display: flex;
      flex-direction: column;
      gap: 14px;
    }}
    .brand {{ font-size: 26px; font-weight: 800; letter-spacing: -0.01em; }}
    .sub {{ font-size: 13px; color: var(--muted); line-height: 1.45; }}
    input[type="password"] {{
      width: 100%; padding: 9px 11px; border-radius: 7px;
      border: 1px solid var(--border-strong); background: var(--bg); color: var(--text);
      font-size: 14px;
    }}
    button {{
      width: 100%; padding: 9px 12px; border-radius: 7px; cursor: pointer;
      border: 1px solid {palette["btn_border"]};
      background: {palette["btn_bg"]}; color: {palette["btn_text"]};
      font-weight: 600; font-size: 14px;
    }}
    button:hover {{ background: {palette["btn_hover"]}; }}
    .login-error {{
      background: {palette["alert_bg"]};
      border: 1px solid {palette["alert_border"]};
      color: {palette["alert_text"]};
      padding: 8px 10px;
      border-radius: 7px;
      font-size: 12px;
    }}
  </style>
</head>
<body>
  <form class="login-card" method="post" action="/login">
    <div class="brand">{rainbow_brand}</div>
    <div class="sub">Network hosting mode is enabled. Enter your dashboard password to continue.</div>
    {err_block}
    <input type="password" name="password" placeholder="Dashboard password" autofocus required />
    <button type="submit">Unlock Dashboard</button>
  </form>
</body>
</html>
"""
