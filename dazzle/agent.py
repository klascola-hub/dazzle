"""Multi-provider CLI agent manager (`agy` and OpenAI `codex`) with live NDJSON streaming and session discovery."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx

from dazzle.models import utc_now_iso

BroadcastFn = Callable[[dict[str, Any]], Awaitable[None]]

SUPPORTED_PROVIDERS = ("agy", "codex")

# Treat a transcript whose last step looks in-flight (e.g. USER_INPUT or tool call)
# as actively "running" only if the file was written recently, so abandoned sessions
# from days ago don't stay permanently marked as running.
ACTIVE_TRANSCRIPT_WINDOW_SECONDS = 300.0

_USER_REQUEST_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
_TRAILING_META_RE = re.compile(
    r"\s*<(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)>.*",
    re.DOTALL,
)
_GENERIC_TIMESTAMP_LINE_RE = re.compile(r"^(?:Created At|Completed At):\s+\S+\s*$")
_PERMISSION_DENIED_CMD_RE = re.compile(
    r'permission check failed(?:\s+for\s+unsandboxed)?\s+"([^"]+)"',
    re.IGNORECASE,
)


def find_agy_binary(explicit_path: str | None = None) -> str | None:
    """Locate the `agy` executable on Linux, macOS, or Windows without failing if absent."""
    if explicit_path:
        candidate = Path(explicit_path).expanduser()
        if candidate.is_file():
            return str(candidate)
        found = shutil.which(explicit_path)
        if found:
            return found

    found = shutil.which("agy")
    if found:
        return found

    home = Path.home()
    fallbacks = [
        home / ".local" / "bin" / "agy",
        home / ".local" / "bin" / "agy.exe",
        home / "AppData" / "Local" / "Programs" / "Antigravity" / "agy.exe",
    ]
    for path in fallbacks:
        if path.is_file():
            return str(path)
    return None


def find_codex_binary(explicit_path: str | None = None) -> str | None:
    """Locate the OpenAI `codex` CLI executable on Linux, macOS, or Windows."""
    if explicit_path:
        candidate = Path(explicit_path).expanduser()
        if candidate.is_file():
            return str(candidate)
        found = shutil.which(explicit_path)
        if found:
            return found

    found = shutil.which("codex")
    if found:
        return found

    home = Path.home()
    appdata = os.environ.get("APPDATA")
    fallbacks = [
        home / ".local" / "bin" / "codex",
        home / ".local" / "bin" / "codex.exe",
        home / ".npm-global" / "bin" / "codex",
    ]
    if appdata:
        fallbacks.extend(
            [
                Path(appdata) / "npm" / "codex.cmd",
                Path(appdata) / "npm" / "codex.exe",
            ]
        )
    for path in fallbacks:
        if path.is_file():
            return str(path)
    return None


@dataclass
class AgentSession:
    """In-memory state and event log for an interactive CLI agent session managed by Dazzle."""

    id: str
    title: str
    cwd: str
    provider: str = "agy"  # agy | codex
    mode: str = "accept-edits"
    model: str | None = None
    conversation_id: str | None = None  # agy conversation_id or codex thread_id
    status: str = "idle"  # running | waiting_input | idle | error | stopped
    needs_attention: bool = False
    error: str | None = None
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)
    turn_started_at: str | None = None
    usage: dict[str, int] = field(default_factory=dict)
    events: list[dict[str, Any]] = field(default_factory=list)
    _process: asyncio.subprocess.Process | None = field(default=None, repr=False)
    _task: asyncio.Task[Any] | None = field(default=None, repr=False)

    def _latest_event_preview(self) -> tuple[str | None, str]:
        """Extract a short summary of the most recent meaningful event for monitor panels."""
        for ev in reversed(self.events):
            kind = str(ev.get("kind") or "")
            if kind == "tool_call":
                name = ev.get("name") or "tool"
                return kind, f"Running tool: {name}"
            if kind == "tool_result":
                name = ev.get("name") or "tool"
                snippet = str(ev.get("text") or "").strip().splitlines()
                tail = snippet[0][:120] if snippet else ""
                return kind, f"Tool {name}: {tail}" if tail else f"Finished tool: {name}"
            text = str(ev.get("text") or "").strip()
            if text:
                return kind or "assistant", text[:180]
        return None, ""

    def to_summary(self) -> dict[str, Any]:
        """Serialize compact session metadata (including latest progress preview) for list views."""
        last_kind, last_text = self._latest_event_preview()
        return {
            "id": self.id,
            "provider": self.provider,
            "title": self.title,
            "cwd": self.cwd,
            "mode": self.mode,
            "model": self.model,
            "conversation_id": self.conversation_id,
            "status": self.status,
            "needs_attention": self.needs_attention,
            "error": self.error,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "turn_started_at": self.turn_started_at,
            "usage": dict(self.usage),
            "event_count": len(self.events),
            "last_event_kind": last_kind,
            "last_event_text": last_text,
            "source": "managed",
        }

    def to_detail(self) -> dict[str, Any]:
        """Serialize full session metadata plus the complete ordered stream of events."""
        return {
            **self.to_summary(),
            "events": list(self.events),
        }


def _extract_codex_item_events(ev_type: str, item: dict[str, Any], ts: str) -> list[dict[str, Any]]:
    """Convert Codex `item.started` / `item.completed` payloads into Dazzle stream events."""
    itype = str(item.get("type") or "").lower()
    events: list[dict[str, Any]] = []

    if itype == "agent_message":
        text = item.get("text") or ""
        if not text and isinstance(item.get("content"), list):
            text = "\n".join(
                str(c.get("text", "")) for c in item["content"] if isinstance(c, dict) and c.get("text")
            )
        if text and ev_type == "item.completed":
            events.append({"kind": "assistant", "text": str(text), "ts": ts})
        return events

    if itype == "reasoning":
        text = item.get("text") or ""
        if text and ev_type == "item.completed":
            events.append({"kind": "thought", "text": str(text), "ts": ts})
        return events

    if itype == "command_execution":
        cmd = item.get("command") or ""
        if ev_type == "item.started":
            events.append({"kind": "tool_call", "name": "shell", "args": {"command": cmd}, "ts": ts})
        elif ev_type == "item.completed":
            output = item.get("aggregated_output") or item.get("output") or ""
            exit_code = item.get("exit_code")
            header = f"$ {cmd}\n" if cmd else ""
            footer = f"\n[exit {exit_code}]" if exit_code is not None else ""
            events.append(
                {
                    "kind": "tool_result",
                    "name": "shell",
                    "text": f"{header}{output}{footer}".strip()[:2000],
                    "ts": ts,
                }
            )
        return events

    if itype == "file_change":
        changes = item.get("changes") or []
        summary = "\n".join(
            f"{c.get('kind', 'edit')}: {c.get('path', '')}" for c in changes if isinstance(c, dict)
        )
        if ev_type == "item.completed" and summary:
            events.append({"kind": "tool_result", "name": "file_change", "text": summary[:2000], "ts": ts})
        return events

    if itype == "mcp_tool_call":
        name = item.get("tool") or item.get("name") or "mcp_tool"
        if ev_type == "item.started":
            events.append({"kind": "tool_call", "name": str(name), "args": item.get("arguments"), "ts": ts})
        elif ev_type == "item.completed":
            res = item.get("result") or item.get("error") or ""
            if isinstance(res, (dict, list)):
                res = json.dumps(res, indent=2)
            events.append({"kind": "tool_result", "name": str(name), "text": str(res)[:2000], "ts": ts})
        return events

    return events


def _extract_stream_events(raw_line: str) -> tuple[list[dict[str, Any]], str | None, bool]:
    """
    Parse one stdout NDJSON line from `agy --print --output-format stream-json` or `codex exec --json`.
    Returns (events, discovered_conversation_or_thread_id, needs_attention_hint).
    Falls back cleanly to plain assistant text if a line is not JSON.
    """
    line = raw_line.strip()
    if not line:
        return [], None, False

    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        return [{"kind": "assistant", "text": line, "ts": utc_now_iso()}], None, False

    if not isinstance(obj, dict):
        return [{"kind": "assistant", "text": str(obj), "ts": utc_now_iso()}], None, False

    conv_id: str | None = (
        obj.get("conversation_id")
        or obj.get("conversationId")
        or obj.get("thread_id")
        or obj.get("threadId")
        or obj.get("session_id")
        or obj.get("sessionId")
    )
    if not conv_id and isinstance(obj.get("conversation"), dict):
        conv_id = obj["conversation"].get("id")

    ev_type = str(obj.get("type") or obj.get("event") or "").lower()
    ts = utc_now_iso()
    events: list[dict[str, Any]] = []
    attention = False

    # --- OpenAI Codex CLI (`codex exec --json`) events ---
    if ev_type == "thread.started":
        events.append({"kind": "system", "text": f"Codex thread started ({conv_id or 'new'})", "ts": ts})
        return events, conv_id, False

    if ev_type in {"item.started", "item.updated", "item.completed"} and isinstance(obj.get("item"), dict):
        return _extract_codex_item_events(ev_type, obj["item"], ts), conv_id, False

    if ev_type == "turn.failed":
        err = obj.get("error")
        msg = err.get("message") if isinstance(err, dict) else (err or obj.get("message") or "Turn failed")
        events.append({"kind": "error", "text": str(msg), "ts": ts})
        return events, conv_id, True

    if ev_type in {"turn.started", "turn.completed"}:
        return [], conv_id, False

    # --- Antigravity (`agy`) / generic stream-json events ---
    if ev_type in {"tool_use", "tool_call", "function_call"}:
        name = obj.get("name") or obj.get("tool") or (obj.get("tool_call") or {}).get("name") or "tool"
        args = obj.get("input") or obj.get("args") or obj.get("arguments") or (obj.get("tool_call") or {}).get("args")
        events.append({"kind": "tool_call", "name": str(name), "args": args, "ts": ts})
        return events, conv_id, False

    if ev_type in {"tool_result", "function_response"}:
        name = obj.get("name") or obj.get("tool") or "tool"
        output = obj.get("output") or obj.get("result") or obj.get("content") or ""
        if isinstance(output, (dict, list)):
            output = json.dumps(output, indent=2)
        events.append({"kind": "tool_result", "name": str(name), "text": str(output)[:2000], "ts": ts})
        return events, conv_id, False

    if ev_type in {"permission_request", "approval_required", "input_required", "question"}:
        text = obj.get("message") or obj.get("prompt") or obj.get("question") or json.dumps(obj)
        events.append({"kind": "attention", "text": str(text), "ts": ts})
        return events, conv_id, True

    if ev_type in {"assistant", "message", "content_block_delta", "text", "delta"}:
        message_obj = obj.get("message") if isinstance(obj.get("message"), dict) else obj
        content = message_obj.get("content")
        if isinstance(content, list):
            for block in content:
                if not isinstance(block, dict):
                    continue
                btype = str(block.get("type") or "").lower()
                if btype in {"tool_use", "tool_call"}:
                    events.append(
                        {
                            "kind": "tool_call",
                            "name": str(block.get("name") or "tool"),
                            "args": block.get("input") or block.get("args"),
                            "ts": ts,
                        }
                    )
                elif btype == "thinking":
                    thought = block.get("thinking") or block.get("text") or ""
                    if thought:
                        events.append({"kind": "thought", "text": str(thought), "ts": ts})
                else:
                    text = block.get("text") or ""
                    if text:
                        events.append({"kind": "assistant", "text": str(text), "ts": ts})
        else:
            text = (
                (obj.get("delta") or {}).get("text")
                if isinstance(obj.get("delta"), dict)
                else None
            ) or message_obj.get("text") or (content if isinstance(content, str) else None)
            if text:
                events.append({"kind": "assistant", "text": str(text), "ts": ts})
        return events, conv_id, attention

    if ev_type == "result":
        raw_res = obj.get("result")
        is_error = bool(obj.get("is_error"))
        meta: dict[str, Any] = {}
        if isinstance(raw_res, dict):
            # `agy --output-format stream-json` wraps the final reply inside a nested `result` dict.
            if not conv_id:
                conv_id = raw_res.get("conversation_id") or raw_res.get("conversationId")
            res_status = str(raw_res.get("status") or "").upper()
            if res_status in {"ERROR", "FAILED"}:
                is_error = True
            text = (
                raw_res.get("response")
                or raw_res.get("text")
                or raw_res.get("output")
                or raw_res.get("error")
                or raw_res.get("message")
                or ""
            )
            if raw_res.get("num_turns") is not None:
                meta["num_turns"] = raw_res["num_turns"]
            if raw_res.get("duration_seconds") is not None:
                meta["duration_seconds"] = raw_res["duration_seconds"]
            if isinstance(raw_res.get("usage"), dict):
                meta["usage"] = _normalize_usage_dict(raw_res["usage"])
        else:
            text = raw_res or obj.get("response") or obj.get("text") or obj.get("error") or ""

        if is_error:
            events.append({"kind": "error", "text": str(text or "Agent turn failed"), "ts": ts})
        elif text:
            ev: dict[str, Any] = {"kind": "result", "text": str(text), "ts": ts}
            if meta:
                ev["meta"] = meta
            events.append(ev)
        return events, conv_id, False

    if ev_type == "error":
        err_text = obj.get("error") or obj.get("message") or json.dumps(obj)
        events.append({"kind": "error", "text": str(err_text), "ts": ts})
        return events, conv_id, False

    if ev_type in {"system", "init"}:
        subtype = obj.get("subtype") or ev_type
        events.append({"kind": "system", "text": f"Session initialized ({subtype})", "ts": ts})
        return events, conv_id, False

    fallback_text = obj.get("text") or obj.get("message")
    if fallback_text:
        events.append({"kind": "assistant", "text": str(fallback_text), "ts": ts})
    return events, conv_id, False


class AgentManager:
    """Coordinates `agy` & `codex` interactive sessions and discovers local terminal sessions."""

    def __init__(
        self,
        base_dir: Path,
        broadcast: BroadcastFn,
        *,
        agy_binary: str | None = None,
        codex_binary: str | None = None,
        brain_dir: Path | None = None,
        brain_dirs: list[Path] | None = None,
        codex_sessions_dir: Path | None = None,
    ) -> None:
        """Initialize the agent manager with optional binary and transcript-dir overrides."""
        self.base_dir = base_dir
        self._broadcast = broadcast
        self._explicit_binaries: dict[str, str | None] = {
            "agy": agy_binary,
            "codex": codex_binary,
        }
        if brain_dirs is not None:
            self._brain_dirs = list(brain_dirs)
        elif brain_dir is not None:
            self._brain_dirs = [brain_dir]
        else:
            # Antigravity CLI writes to ~/.gemini/antigravity-cli/brain while older
            # standalone/IDE builds use ~/.gemini/antigravity/brain; scan both.
            home = Path.home()
            self._brain_dirs = [
                home / ".gemini" / "antigravity-cli" / "brain",
                home / ".gemini" / "antigravity" / "brain",
            ]
        self._brain_dir = self._brain_dirs[0]
        self._codex_sessions_dir = codex_sessions_dir or (Path.home() / ".codex" / "sessions")
        self._sessions: dict[str, AgentSession] = {}
        self._quota_cache: tuple[float, dict[str, Any]] | None = None

    def provider_binary(self, provider: str) -> str | None:
        """Resolve the executable path for ``agy`` or ``codex``, or ``None`` if absent."""
        if provider == "agy":
            return find_agy_binary(self._explicit_binaries.get("agy"))
        if provider == "codex":
            return find_codex_binary(self._explicit_binaries.get("codex"))
        return None

    def provider_available(self, provider: str) -> bool:
        """Return ``True`` when the requested CLI provider binary is installed locally."""
        return self.provider_binary(provider) is not None

    def providers_info(self) -> dict[str, dict[str, Any]]:
        """Return availability metadata and resolved paths for all supported CLI providers."""
        return {
            "agy": {
                "label": "Antigravity (agy)",
                "available": self.provider_available("agy"),
                "binary": self.provider_binary("agy"),
            },
            "codex": {
                "label": "OpenAI Codex (codex)",
                "available": self.provider_available("codex"),
                "binary": self.provider_binary("codex"),
            },
        }

    @property
    def binary_path(self) -> str | None:
        """Return the first detected agent CLI executable path (``agy`` preferred)."""
        return self.provider_binary("agy") or self.provider_binary("codex")

    @property
    def is_available(self) -> bool:
        """Return ``True`` if at least one supported CLI provider is installed."""
        return any(self.provider_available(p) for p in SUPPORTED_PROVIDERS)

    def resolve_provider(self, requested: str | None = None) -> str:
        """Pick an explicit provider or auto-select the first available one."""
        if requested and requested != "auto":
            if requested not in SUPPORTED_PROVIDERS:
                raise ValueError(
                    f"Unsupported agent provider '{requested}'. Choose from: {', '.join(SUPPORTED_PROVIDERS)}."
                )
            return requested
        for p in SUPPORTED_PROVIDERS:
            if self.provider_available(p):
                return p
        return "agy"

    async def stop_all(self) -> None:
        """Terminate any active subprocesses cleanly on server shutdown."""
        for session_id in list(self._sessions):
            await self.stop_session(session_id, broadcast=False)

    def get_session(self, session_id: str) -> AgentSession | None:
        """Look up a managed :class:`AgentSession` by ID, or return ``None``."""
        return self._sessions.get(session_id)

    def delete_session(self, session_id: str) -> bool:
        """Cancel/terminate a managed session if still active and remove it from memory."""
        session = self._sessions.get(session_id)
        if session is None:
            return False
        if session._task and not session._task.done():
            session._task.cancel()
        if session._process and session._process.returncode is None:
            try:
                session._process.terminate()
            except ProcessLookupError:
                pass
        del self._sessions[session_id]
        return True

    async def start_session(
        self,
        *,
        prompt: str,
        provider: str | None = None,
        cwd: str | None = None,
        mode: str = "accept-edits",
        model: str | None = None,
        title: str | None = None,
        conversation_id: str | None = None,
    ) -> AgentSession:
        """Create a managed agent session and launch its first turn."""
        chosen_provider = self.resolve_provider(provider)
        if not self.provider_available(chosen_provider):
            raise RuntimeError(
                f"The `{chosen_provider}` CLI is not installed on this machine. "
                f"Install `{chosen_provider}` or select another available provider."
            )

        clean_prompt = prompt.strip()
        if not clean_prompt:
            raise ValueError("Prompt cannot be empty.")

        resolved_cwd = Path(os.path.expandvars(cwd)).expanduser() if cwd else self.base_dir
        if not resolved_cwd.is_absolute():
            resolved_cwd = (self.base_dir / resolved_cwd).resolve()
        if not resolved_cwd.exists() or not resolved_cwd.is_dir():
            raise ValueError(f"Working directory does not exist: {resolved_cwd}")

        session_id = uuid.uuid4().hex[:10]
        short_title = (title or clean_prompt.splitlines()[0]).strip()[:60] or "Agent Session"
        session = AgentSession(
            id=session_id,
            provider=chosen_provider,
            title=short_title,
            cwd=str(resolved_cwd),
            mode=mode or "accept-edits",
            model=model or None,
            conversation_id=conversation_id or None,
        )
        self._sessions[session_id] = session
        await self.send_message(session_id, clean_prompt)
        return session

    async def send_message(self, session_id: str, prompt: str) -> AgentSession:
        """Send a prompt (initial or follow-up/approval) to an existing managed session."""
        session = self._sessions.get(session_id)
        if session is None:
            raise KeyError(f"Unknown agent session '{session_id}'")
        if not self.provider_available(session.provider):
            raise RuntimeError(f"The `{session.provider}` CLI is not installed on this machine.")
        if session.status == "running":
            raise RuntimeError("Session is already running a turn. Wait or stop it first.")

        clean_prompt = prompt.strip()
        if not clean_prompt:
            raise ValueError("Message cannot be empty.")

        user_event = {"kind": "user", "text": clean_prompt, "ts": utc_now_iso()}
        session.events.append(user_event)
        session.status = "running"
        session.needs_attention = False
        session.error = None
        now_iso = utc_now_iso()
        session.turn_started_at = now_iso
        session.updated_at = now_iso

        await self._broadcast({"type": "agent_event", "session_id": session.id, "event": user_event})
        await self._broadcast({"type": "agent_sessions_updated"})

        session._task = asyncio.create_task(
            self._run_turn(session, clean_prompt),
            name=f"dazzle-{session.provider}-{session.id}",
        )
        return session

    async def stop_session(self, session_id: str, *, broadcast: bool = True) -> bool:
        """Gracefully terminate a running session subprocess (falling back to SIGKILL)."""
        session = self._sessions.get(session_id)
        if session is None:
            return False

        proc = session._process
        if proc is not None and proc.returncode is None:
            try:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                except asyncio.TimeoutError:
                    proc.kill()
            except ProcessLookupError:
                pass

        if session._task and not session._task.done():
            session._task.cancel()
            try:
                await session._task
            except asyncio.CancelledError:
                pass

        if session.status == "running":
            session.status = "stopped"
            session.updated_at = utc_now_iso()
            stop_ev = {"kind": "system", "text": "Session stopped by user.", "ts": session.updated_at}
            session.events.append(stop_ev)
            if broadcast:
                await self._broadcast({"type": "agent_event", "session_id": session.id, "event": stop_ev})
                await self._broadcast({"type": "agent_sessions_updated"})
        return True

    def _build_command(self, session: AgentSession, prompt: str) -> list[str]:
        """Build the provider-specific CLI argv list for starting or resuming a turn.

        Maps Dazzle's unified ``mode`` (``plan`` vs. ``accept-edits``/``auto``) to
        each CLI's native flags and preserves ``conversation_id`` / ``thread_id``
        for multi-turn continuity.
        """
        binary = self.provider_binary(session.provider)
        assert binary is not None

        if session.provider == "codex":
            sandbox = "read-only" if session.mode == "plan" else "workspace-write"
            if session.conversation_id:
                # `codex exec resume <thread_id> --json <prompt>` continues an existing thread.
                cmd = [binary, "exec", "--skip-git-repo-check"]
                if session.model:
                    cmd.extend(["-m", session.model])
                cmd.extend(["resume", session.conversation_id, "--json", prompt])
                return cmd

            cmd = [binary, "exec", "--json", "--skip-git-repo-check", "--sandbox", sandbox]
            if session.model:
                cmd.extend(["-m", session.model])
            cmd.append(prompt)
            return cmd

        # Default: Antigravity (`agy`) non-interactive NDJSON streaming mode.
        # Attach the prompt directly to `--print=<prompt>` so agy never mistakes
        # another flag (like `--output-format`) or a leading `-` in the prompt as a flag.
        cmd = [binary, "--output-format", "stream-json"]
        if session.mode in {"plan", "accept-edits", "auto"}:
            cmd.extend(["--mode", session.mode])
        if session.model:
            cmd.extend(["--model", session.model])
        if session.conversation_id:
            cmd.extend(["--conversation", session.conversation_id])
        cmd.append(f"--print={prompt}")
        return cmd

    def _find_agy_transcript_path(self, conv_id: str | None) -> Path | None:
        """Locate the ``transcript.jsonl`` file for an Antigravity conversation ID, if present."""
        if not conv_id:
            return None
        for brain_root in self._brain_dirs:
            candidate = brain_root / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
            if candidate.is_file():
                return candidate
        return None

    async def _run_turn(self, session: AgentSession, prompt: str) -> None:
        """Spawn the provider CLI subprocess, stream NDJSON events, and update final status."""
        cmd = self._build_command(session, prompt)
        # On Windows, npm-installed .cmd/.bat shims (like codex.cmd) need cmd.exe /c.
        if sys.platform == "win32" and cmd[0].lower().endswith((".cmd", ".bat")):
            cmd = ["cmd.exe", "/c", *cmd]

        # Record how many transcript lines already existed before this turn so live tailing
        # only broadcasts newly written steps for resumed agy conversations.
        baseline_lines = 0
        if session.provider == "agy" and session.conversation_id:
            existing_path = self._find_agy_transcript_path(session.conversation_id)
            if existing_path is not None:
                try:
                    baseline_lines = len(
                        existing_path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
                    )
                except OSError:
                    baseline_lines = 0

        saw_result_event = False
        saw_turn_error = False
        turn_start_ev_count = len(session.events)
        tail_task: asyncio.Task[Any] | None = None
        seen_lines = baseline_lines
        transcript_path: Path | None = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=session.cwd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            session._process = proc

            async def _drain_agy_transcript() -> None:
                """Read and broadcast any newly appended Antigravity ``transcript.jsonl`` lines."""
                nonlocal seen_lines, transcript_path, saw_turn_error
                if not session.conversation_id:
                    return
                if transcript_path is None:
                    transcript_path = self._find_agy_transcript_path(session.conversation_id)
                    if transcript_path is None:
                        return
                try:
                    lines = await asyncio.to_thread(
                        lambda p=transcript_path: p.read_text(
                            encoding="utf-8-sig", errors="replace"
                        ).splitlines()
                    )
                except OSError:
                    return
                if len(lines) <= seen_lines:
                    return
                new_lines = lines[seen_lines:]
                seen_lines = len(lines)
                broadcast_summary = False
                for raw in new_lines:
                    if not raw.strip():
                        continue
                    try:
                        entry = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(entry, dict):
                        continue
                    etype = str(entry.get("type") or "").upper()
                    if etype in {"USER_INPUT", "SYSTEM_MESSAGE"}:
                        continue
                    if etype == "PLANNER_RESPONSE":
                        _accumulate_transcript_usage(session.usage, entry)
                    parsed = _parse_agy_transcript_entry(entry)
                    for ev in parsed:
                        if ev["kind"] == "user":
                            continue
                        if ev["kind"] == "assistant":
                            # Avoid duplicating a final reply that stdout already emitted as `result`
                            # (or an identical assistant block already drained in this turn).
                            ev_text = str(ev.get("text") or "").strip()
                            if ev_text and any(
                                e["kind"] in {"assistant", "result"}
                                and str(e.get("text") or "").strip() == ev_text
                                for e in session.events[turn_start_ev_count:]
                            ):
                                continue
                        if ev["kind"] == "attention":
                            session.needs_attention = True
                        elif ev["kind"] == "error":
                            saw_turn_error = True
                        session.events.append(ev)
                        session.updated_at = utc_now_iso()
                        await self._broadcast(
                            {"type": "agent_event", "session_id": session.id, "event": ev}
                        )
                        if ev["kind"] in {"tool_call", "error", "attention", "assistant"}:
                            broadcast_summary = True
                if broadcast_summary:
                    await self._broadcast({"type": "agent_sessions_updated"})

            async def _tail_agy_transcript() -> None:
                """Poll ``transcript.jsonl`` mid-turn so agy tool calls and reasoning stream live.

                ``agy --output-format stream-json`` emits ``init`` up front and waits until the
                final ``result`` line on stdout, while writing step-by-step tool calls, thoughts,
                and errors directly to ``transcript.jsonl`` as they happen.
                """
                while True:
                    await asyncio.sleep(1.25)
                    await _drain_agy_transcript()

            async def _read_stdout() -> None:
                """Parse NDJSON lines from stdout incrementally and broadcast live events."""
                nonlocal saw_result_event, saw_turn_error
                assert proc.stdout is not None
                while True:
                    raw = await proc.stdout.readline()
                    if not raw:
                        break
                    line = raw.decode("utf-8", errors="replace")
                    parsed_events, conv_id, attention = _extract_stream_events(line)
                    if conv_id:
                        session.conversation_id = conv_id
                    if attention:
                        session.needs_attention = True
                    for ev in parsed_events:
                        if ev["kind"] == "error":
                            saw_turn_error = True
                        if ev["kind"] == "result":
                            saw_result_event = True
                            meta = ev.get("meta")
                            if isinstance(meta, dict) and isinstance(meta.get("usage"), dict):
                                session.usage = dict(meta["usage"])
                            # Avoid duplicating the final summary when it identically repeats
                            # the last streamed assistant message.
                            last_assistant = next(
                                (e.get("text", "") for e in reversed(session.events) if e["kind"] == "assistant"),
                                "",
                            )
                            if last_assistant and ev.get("text", "").strip() == last_assistant.strip():
                                continue
                        session.events.append(ev)
                        session.updated_at = utc_now_iso()
                        await self._broadcast(
                            {"type": "agent_event", "session_id": session.id, "event": ev}
                        )

            stderr_chunks: list[str] = []

            async def _read_stderr() -> None:
                """Collect stderr output concurrently to prevent subprocess pipe deadlocks."""
                assert proc.stderr is not None
                while True:
                    raw = await proc.stderr.readline()
                    if not raw:
                        break
                    stderr_chunks.append(raw.decode("utf-8", errors="replace"))

            if session.provider == "agy":
                tail_task = asyncio.create_task(_tail_agy_transcript())

            await asyncio.gather(_read_stdout(), _read_stderr())
            if tail_task is not None:
                tail_task.cancel()
                try:
                    await tail_task
                except asyncio.CancelledError:
                    pass
                tail_task = None
            rc = await proc.wait()

            # Flush any final transcript lines written right before the subprocess exited
            # (such as permission denials or final tool errors).
            if session.provider == "agy":
                await _drain_agy_transcript()

            if rc != 0:
                err_msg = "".join(stderr_chunks).strip() or f"{session.provider} exited with status {rc}"
                session.status = "error"
                session.error = err_msg
                session.needs_attention = True
                ev = {"kind": "error", "text": err_msg, "ts": utc_now_iso()}
                session.events.append(ev)
                await self._broadcast({"type": "agent_event", "session_id": session.id, "event": ev})
            else:
                turn_events = session.events[turn_start_ev_count:]
                if session.needs_attention:
                    session.status = "waiting_input"
                else:
                    last_text = next(
                        (
                            str(e.get("text", "")).strip()
                            for e in reversed(turn_events)
                            if e["kind"] in {"assistant", "result"}
                        ),
                        "",
                    )
                    if last_text.endswith("?"):
                        session.status = "waiting_input"
                        session.needs_attention = True
                    elif not saw_result_event and not last_text:
                        stderr_msg = "".join(stderr_chunks).strip()
                        if saw_turn_error:
                            session.status = "error"
                            session.needs_attention = True
                        elif stderr_msg:
                            session.status = "error"
                            session.error = stderr_msg
                            session.needs_attention = True
                            ev = {"kind": "error", "text": stderr_msg[:2000], "ts": utc_now_iso()}
                            session.events.append(ev)
                            await self._broadcast(
                                {"type": "agent_event", "session_id": session.id, "event": ev}
                            )
                        else:
                            session.status = "idle"
                            ev = {
                                "kind": "system",
                                "text": "Turn ended without a final response (no errors reported).",
                                "ts": utc_now_iso(),
                            }
                            session.events.append(ev)
                            await self._broadcast(
                                {"type": "agent_event", "session_id": session.id, "event": ev}
                            )
                    else:
                        session.status = "idle"

        except asyncio.CancelledError:
            session.status = "stopped"
            raise
        except Exception as exc:  # noqa: BLE001
            session.status = "error"
            session.error = str(exc)
            session.needs_attention = True
            ev = {"kind": "error", "text": str(exc), "ts": utc_now_iso()}
            session.events.append(ev)
            await self._broadcast({"type": "agent_event", "session_id": session.id, "event": ev})
        finally:
            if tail_task is not None and not tail_task.done():
                tail_task.cancel()
                try:
                    await tail_task
                except asyncio.CancelledError:
                    pass
            session._process = None
            session.turn_started_at = None
            session.updated_at = utc_now_iso()
            await self._broadcast({"type": "agent_sessions_updated"})

    async def get_quota_usage(self, *, force_refresh: bool = False) -> dict[str, Any]:
        """Run ``agy usage --json`` (cached for 120s) to inspect account-level quota usage."""
        now = time.time()
        if not force_refresh and self._quota_cache is not None:
            cached_ts, cached_payload = self._quota_cache
            if (now - cached_ts) < 120.0:
                return cached_payload

        binary = self.provider_binary("agy")
        if not binary:
            return {"available": False, "error": "Antigravity (`agy`) CLI is not installed."}

        cmd = [binary, "usage", "--json"]
        if sys.platform == "win32" and cmd[0].lower().endswith((".cmd", ".bat")):
            cmd = ["cmd.exe", "/c", *cmd]

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=str(self.base_dir),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=12.0)
        except asyncio.TimeoutError:
            return {"available": False, "error": "`agy usage --json` timed out."}
        except OSError as exc:
            return {"available": False, "error": str(exc)}

        stdout_text = stdout_b.decode("utf-8", errors="replace").strip()
        stderr_text = stderr_b.decode("utf-8", errors="replace").strip()
        if proc.returncode != 0:
            return {
                "available": False,
                "error": stderr_text or stdout_text or f"`agy usage` exited with status {proc.returncode}",
            }

        parsed: Any = None
        if stdout_text:
            try:
                parsed = json.loads(stdout_text)
            except json.JSONDecodeError:
                parsed = None

        groups, description = _parse_quota_groups(parsed)
        payload: dict[str, Any] = {
            "available": True,
            "fetched_at": utc_now_iso(),
            "description": description,
            "groups": groups,
            "data": parsed,
            "raw_text": stdout_text if parsed is None else None,
        }
        self._quota_cache = (now, payload)
        return payload

    # --- Existing / External Session Discovery -------------------------------------

    async def _fetch_conversation_service_sessions(self, limit: int = 20) -> list[dict[str, Any]]:
        """Query local Antigravity ConversationService when its env vars are available."""
        addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS")
        csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN")
        if not addr or not csrf:
            return []

        url = f"http://{addr}/product.v1.ConversationService/ListConversations"
        headers = {
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": csrf,
        }
        try:
            async with httpx.AsyncClient(timeout=1.5) as client:
                resp = await client.post(
                    url,
                    headers=headers,
                    json={"pageSize": limit, "includeArchived": False},
                )
                resp.raise_for_status()
                data = resp.json()
        except Exception:  # noqa: BLE001
            return []

        results: list[dict[str, Any]] = []
        for conv in data.get("conversations", []):
            cid = conv.get("id")
            if not cid:
                continue
            annotations = conv.get("annotations") or {}
            conv_state = conv.get("state") or {}
            run_state = str(conv_state.get("runState") or "RUN_STATE_IDLE")
            title = annotations.get("title") or conv_state.get("summary") or f"Conversation {cid[:8]}"
            status = "running" if run_state == "RUN_STATE_RUNNING" else "idle"
            results.append(
                {
                    "id": cid,
                    "provider": "agy",
                    "conversation_id": cid,
                    "title": str(title)[:80],
                    "status": status,
                    "run_state": run_state,
                    "needs_attention": False,
                    "updated_at": conv_state.get("updateTime") or (conv.get("metadata") or {}).get("createTime"),
                    "source": "conversation_service",
                }
            )
        return results

    def _discover_agy_transcript_files(self) -> list[tuple[float, Path, str]]:
        """Find Antigravity ``transcript.jsonl`` files across all configured brain directories."""
        by_conv_id: dict[str, tuple[float, Path, str]] = {}
        for brain_root in self._brain_dirs:
            if not brain_root.exists() or not brain_root.is_dir():
                continue
            try:
                entries = list(brain_root.iterdir())
            except OSError:
                continue
            for conv_dir in entries:
                if not conv_dir.is_dir():
                    continue
                transcript = conv_dir / ".system_generated" / "logs" / "transcript.jsonl"
                if not transcript.is_file():
                    continue
                try:
                    mtime = transcript.stat().st_mtime
                except OSError:
                    continue
                conv_id = conv_dir.name
                prev = by_conv_id.get(conv_id)
                if prev is None or mtime > prev[0]:
                    by_conv_id[conv_id] = (mtime, transcript, conv_id)

        candidates = list(by_conv_id.values())
        candidates.sort(key=lambda item: item[0], reverse=True)
        return candidates

    def _scan_local_transcripts(self, limit: int = 20) -> list[dict[str, Any]]:
        """Inspect local Antigravity brain transcripts for existing terminal/IDE sessions."""
        candidates = self._discover_agy_transcript_files()
        sessions: list[dict[str, Any]] = []
        now_ts = time.time()

        for mtime, transcript_path, conv_id in candidates[:limit]:
            summary = _summarize_agy_transcript(transcript_path, conv_id, mtime, now_ts=now_ts)
            if summary is not None:
                sessions.append(summary)
        return sessions

    def _scan_codex_sessions(self, limit: int = 20) -> list[dict[str, Any]]:
        """Inspect local OpenAI Codex CLI session logs under ~/.codex/sessions/**/*.jsonl."""
        if not self._codex_sessions_dir.exists() or not self._codex_sessions_dir.is_dir():
            return []

        candidates: list[tuple[float, Path]] = []
        for path in self._codex_sessions_dir.rglob("*.jsonl"):
            if path.is_file():
                try:
                    candidates.append((path.stat().st_mtime, path))
                except OSError:
                    continue

        candidates.sort(key=lambda item: item[0], reverse=True)
        sessions: list[dict[str, Any]] = []

        for mtime, log_path in candidates[:limit]:
            summary = _summarize_codex_transcript(log_path, mtime)
            if summary is not None:
                sessions.append(summary)
        return sessions

    def _get_external_session_detail_sync(
        self,
        session_id: str,
        max_events: int = 200,
    ) -> dict[str, Any] | None:
        """Load metadata and normalized conversation events for one local external session."""
        if not session_id or "/" in session_id or "\\" in session_id or ".." in session_id:
            return None

        cap = max(1, min(int(max_events), 1000))
        now_ts = time.time()

        if session_id.startswith("codex:"):
            target_tid = session_id.split(":", 1)[1]
            if not self._codex_sessions_dir.exists() or not self._codex_sessions_dir.is_dir():
                return None
            for path in self._codex_sessions_dir.rglob("*.jsonl"):
                if not path.is_file():
                    continue
                try:
                    mtime = path.stat().st_mtime
                except OSError:
                    continue
                summary = _summarize_codex_transcript(path, mtime)
                if summary is None:
                    continue
                if summary["conversation_id"] == target_tid or path.stem == target_tid:
                    events = _load_codex_transcript_events(path)
                    total = len(events)
                    truncated = total > cap
                    return {
                        **summary,
                        "events": events[-cap:] if truncated else events,
                        "total_events": total,
                        "truncated": truncated,
                    }
            return None

        for mtime, transcript_path, conv_id in self._discover_agy_transcript_files():
            if conv_id != session_id:
                continue
            summary = _summarize_agy_transcript(transcript_path, conv_id, mtime, now_ts=now_ts)
            if summary is None:
                return None
            events = _load_agy_transcript_events(transcript_path)
            total = len(events)
            truncated = total > cap
            return {
                **summary,
                "events": events[-cap:] if truncated else events,
                "total_events": total,
                "truncated": truncated,
            }
        return None

    async def get_external_session_detail(
        self,
        session_id: str,
        max_events: int = 200,
    ) -> dict[str, Any] | None:
        """Asynchronously read full conversation history for a discovered external session."""
        return await asyncio.to_thread(self._get_external_session_detail_sync, session_id, max_events)

    async def list_external_sessions(self, limit: int = 20) -> list[dict[str, Any]]:
        """Combine Antigravity ConversationService/transcripts with local Codex CLI sessions."""
        live = await self._fetch_conversation_service_sessions(limit=limit)
        agy_transcripts = await asyncio.to_thread(self._scan_local_transcripts, limit)
        codex_sessions = await asyncio.to_thread(self._scan_codex_sessions, limit)

        by_id: dict[str, dict[str, Any]] = {}
        for item in agy_transcripts:
            by_id[item["id"]] = item
        for item in live:
            existing = by_id.get(item["id"])
            if existing:
                merged = {**existing, **item}
                if item["status"] == "idle" and existing.get("needs_attention"):
                    merged["needs_attention"] = True
                    merged["status"] = "waiting_input"
                by_id[item["id"]] = merged
            else:
                by_id[item["id"]] = item
        for item in codex_sessions:
            by_id[item["id"]] = item

        combined = list(by_id.values())
        combined.sort(key=lambda s: str(s.get("updated_at") or ""), reverse=True)
        return combined[:limit]

    async def get_status(self, *, include_external: bool = True) -> dict[str, Any]:
        """Build the combined provider availability, managed sessions, and external sessions payload."""
        managed = sorted(
            (s.to_summary() for s in self._sessions.values()),
            key=lambda s: s["updated_at"],
            reverse=True,
        )
        external = await self.list_external_sessions() if include_external else []
        attention_count = sum(1 for s in managed + external if s.get("needs_attention"))
        providers = self.providers_info()
        return {
            "available": self.is_available,
            "binary": self.binary_path,
            "providers": providers,
            "default_provider": self.resolve_provider("auto"),
            "has_conversation_service": bool(
                os.environ.get("ANTIGRAVITY_LS_ADDRESS") and os.environ.get("ANTIGRAVITY_CSRF_TOKEN")
            ),
            "default_cwd": str(self.base_dir),
            "managed_sessions": managed,
            "external_sessions": external,
            "attention_count": attention_count,
        }


def _clean_user_request_text(text: str) -> str:
    """Strip Antigravity ``<USER_REQUEST>`` and metadata wrapper tags from user prompts."""
    stripped = text.strip()
    match = _USER_REQUEST_RE.search(stripped)
    if match:
        return match.group(1).strip()
    return _TRAILING_META_RE.sub("", stripped).strip()


def _clean_generic_tool_output(text: str) -> str:
    """Remove repetitive ``Created At:`` / ``Completed At:`` header lines from tool outputs."""
    lines = text.splitlines()
    idx = 0
    while idx < len(lines) and (
        not lines[idx].strip() or _GENERIC_TIMESTAMP_LINE_RE.match(lines[idx].strip())
    ):
        idx += 1
    cleaned = "\n".join(lines[idx:]).strip()
    return cleaned or text.strip()


def _compact_snippet(text: str, max_len: int = 160) -> str:
    """Collapse multi-line text into a single-line preview snippet capped at ``max_len``."""
    collapsed = " ".join(text.split())
    if len(collapsed) <= max_len:
        return collapsed
    return collapsed[: max_len - 1].rstrip() + "…"


def _format_permission_denial(raw_err: str) -> str | None:
    """Detect Antigravity permission-denial errors and return an actionable browser notice."""
    lower = raw_err.lower()
    if "permission check failed" not in lower and "user denied permission" not in lower:
        return None
    match = _PERMISSION_DENIED_CMD_RE.search(raw_err)
    if match:
        cmd_preview = _compact_snippet(match.group(1).splitlines()[0], 110)
        return (
            f"Permission required for command `{cmd_preview}` — browser mode cannot prompt for "
            f"interactive approval. Run it in your terminal or allow it in ~/.gemini/antigravity-cli/settings.json."
        )
    return (
        f"Permission required: {_compact_snippet(raw_err, 180)} — browser mode cannot prompt for "
        f"interactive approval. Approve/run it from your terminal."
    )


def _format_tool_call_summary(tool_calls: list[Any], *, active: bool = False) -> str:
    """Build a concise progress summary string from Antigravity ``tool_calls`` metadata."""
    names: list[str] = []
    for tc in tool_calls:
        if isinstance(tc, dict) and tc.get("name"):
            names.append(str(tc["name"]))
    if not names:
        return ""
    verb = "Running" if active else "Called"
    if len(names) == 1:
        return f"{verb} tool: {names[0]}"
    return f"{verb} tools: {', '.join(names[:3])}" + ("…" if len(names) > 3 else "")


def _parse_agy_transcript_entry(entry: dict[str, Any]) -> list[dict[str, Any]]:
    """Convert one Antigravity ``transcript.jsonl`` record into normalized Dazzle events.

    Supports both native Antigravity CLI/IDE records (``USER_INPUT``,
    ``PLANNER_RESPONSE``, ``GENERIC``, ``SYSTEM_MESSAGE``) and generic chat-style
    transcript entries (``role: user | assistant``).
    """
    ts = str(entry.get("created_at") or entry.get("ts") or "")
    etype = str(entry.get("type") or "").upper()
    role = str(entry.get("role") or "").lower()
    status = str(entry.get("status") or "").upper()
    events: list[dict[str, Any]] = []

    if etype == "USER_INPUT" or role in {"user", "human"}:
        raw_text = _extract_transcript_text(entry)
        clean = _clean_user_request_text(raw_text)
        if clean:
            events.append({"kind": "user", "text": clean, "ts": ts})
        return events

    if etype == "PLANNER_RESPONSE" or role in {"assistant", "model"}:
        thinking = entry.get("thinking")
        if isinstance(thinking, str) and thinking.strip():
            events.append({"kind": "thought", "text": thinking.strip(), "ts": ts})

        tool_calls = entry.get("tool_calls")
        if isinstance(tool_calls, list):
            for tc in tool_calls:
                if not isinstance(tc, dict):
                    continue
                name = str(tc.get("name") or "tool")
                events.append(
                    {
                        "kind": "tool_call",
                        "name": name,
                        "args": tc.get("args") or tc.get("input"),
                        "ts": ts,
                    }
                )

        text = _extract_transcript_text(entry)
        if text:
            events.append({"kind": "assistant", "text": text, "ts": ts})
        return events

    if etype == "GENERIC":
        raw_text = _extract_transcript_text(entry) or str(entry.get("error") or "").strip()
        cleaned = _clean_generic_tool_output(raw_text)
        if not cleaned:
            return events
        if status == "ERROR":
            perm_msg = _format_permission_denial(cleaned)
            if perm_msg:
                events.append({"kind": "attention", "text": perm_msg, "ts": ts})
            else:
                events.append({"kind": "error", "text": cleaned[:2000], "ts": ts})
        else:
            events.append({"kind": "tool_result", "name": "tool", "text": cleaned[:2000], "ts": ts})
        return events

    if etype == "SYSTEM_MESSAGE":
        raw_text = _extract_transcript_text(entry)
        if raw_text:
            events.append({"kind": "system", "text": _compact_snippet(raw_text, 240), "ts": ts})
        return events

    fallback = _extract_transcript_text(entry)
    if fallback:
        events.append({"kind": "assistant", "text": fallback, "ts": ts})
    return events


def _load_agy_transcript_events(transcript_path: Path) -> list[dict[str, Any]]:
    """Read and normalize all conversation events from an Antigravity ``transcript.jsonl`` file."""
    events: list[dict[str, Any]] = []
    try:
        lines = transcript_path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError:
        return events

    for raw in lines:
        if not raw.strip():
            continue
        try:
            entry = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(entry, dict):
            events.extend(_parse_agy_transcript_entry(entry))
    return events


def _summarize_agy_transcript(
    transcript_path: Path,
    conv_id: str,
    mtime: float,
    *,
    now_ts: float | None = None,
) -> dict[str, Any] | None:
    """Build compact monitor metadata (title, live status, preview, turn count) for an agy transcript."""
    try:
        lines = transcript_path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError:
        return None

    entries: list[dict[str, Any]] = []
    for raw in lines:
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            entries.append(obj)

    title = f"Session {conv_id[:8]}"
    model: str | None = None
    turn_count = 0
    usage: dict[str, int] = {}

    for entry in entries:
        etype = str(entry.get("type") or "").upper()
        role = str(entry.get("role") or "").lower()
        if etype == "USER_INPUT" or role in {"user", "human"}:
            turn_count += 1
            if title.startswith("Session "):
                clean = _clean_user_request_text(_extract_transcript_text(entry))
                if clean:
                    title = _compact_snippet(clean.splitlines()[0], 72)
        elif etype == "PLANNER_RESPONSE":
            if entry.get("model"):
                model = str(entry["model"])
            _accumulate_transcript_usage(usage, entry)

    now = time.time() if now_ts is None else now_ts
    is_recent = (now - mtime) <= ACTIVE_TRANSCRIPT_WINDOW_SECONDS

    needs_attention = False
    status = "idle"
    last_preview = ""

    # Determine status from the final meaningful (non-SYSTEM_MESSAGE) step.
    last_meaningful: dict[str, Any] | None = None
    for entry in reversed(entries):
        if str(entry.get("type") or "").upper() != "SYSTEM_MESSAGE":
            last_meaningful = entry
            break

    if last_meaningful is not None:
        lm_type = str(last_meaningful.get("type") or "").upper()
        lm_role = str(last_meaningful.get("role") or "").lower()
        lm_status = str(last_meaningful.get("status") or "").upper()
        lm_text = _extract_transcript_text(last_meaningful)
        lm_tools = last_meaningful.get("tool_calls")

        if last_meaningful.get("waiting_for_input") or last_meaningful.get("requires_approval"):
            needs_attention = True
            status = "waiting_input"
        elif lm_status == "RUNNING" and is_recent:
            status = "running"
        elif lm_status == "ERROR":
            lm_err = str(last_meaningful.get("error") or lm_text or "")
            if _format_permission_denial(lm_err):
                needs_attention = True
                status = "waiting_input"
            else:
                status = "error"
        elif lm_type == "USER_INPUT" or lm_role in {"user", "human"}:
            status = "running" if is_recent else "idle"
        elif lm_type == "PLANNER_RESPONSE" or lm_role in {"assistant", "model"}:
            if isinstance(lm_tools, list) and lm_tools and not lm_text:
                status = "running" if is_recent else "idle"
            elif lm_text and lm_text.strip().endswith("?"):
                needs_attention = True
                status = "waiting_input"
        elif lm_type == "GENERIC":
            # A tool just returned; if written recently, the model is likely generating the next step.
            status = "running" if is_recent else "idle"

    if last_meaningful is not None and str(last_meaningful.get("status") or "").upper() == "ERROR":
        lm_err = str(last_meaningful.get("error") or _extract_transcript_text(last_meaningful) or "")
        perm_msg = _format_permission_denial(lm_err)
        if perm_msg:
            last_preview = _compact_snippet(perm_msg, 160)

    # Extract a human-useful progress preview (preferring assistant replies or tool calls over
    # raw GENERIC tool stdout timestamps).
    for entry in reversed(entries[-25:]):
        if last_preview:
            break
        etype = str(entry.get("type") or "").upper()
        role = str(entry.get("role") or "").lower()
        if etype == "SYSTEM_MESSAGE":
            continue
        if etype == "PLANNER_RESPONSE" or role in {"assistant", "model"}:
            text = _extract_transcript_text(entry)
            if text:
                last_preview = _compact_snippet(text, 160)
                break
            tool_calls = entry.get("tool_calls")
            if isinstance(tool_calls, list) and tool_calls:
                last_preview = _format_tool_call_summary(tool_calls, active=(status == "running"))
                if last_preview:
                    break
            thinking = entry.get("thinking")
            if isinstance(thinking, str) and thinking.strip():
                last_preview = f"Thinking: {_compact_snippet(thinking, 145)}"
                break
        elif etype == "USER_INPUT" or role in {"user", "human"}:
            clean = _clean_user_request_text(_extract_transcript_text(entry))
            if clean:
                last_preview = f"Prompt: {_compact_snippet(clean, 150)}"
                break

    if not last_preview and last_meaningful is not None:
        raw_text = _extract_transcript_text(last_meaningful)
        if raw_text:
            last_preview = _compact_snippet(_clean_generic_tool_output(raw_text), 160)

    updated_iso = datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat()
    return {
        "id": conv_id,
        "provider": "agy",
        "conversation_id": conv_id,
        "title": title,
        "model": model,
        "turn_count": turn_count,
        "step_count": len(entries),
        "usage": usage,
        "status": status,
        "needs_attention": needs_attention,
        "preview": last_preview,
        "updated_at": updated_iso,
        "source": "transcript",
    }


def _parse_quota_groups(parsed: Any) -> tuple[list[dict[str, Any]], str]:
    """Extract normalized model-group quota buckets from ``agy usage --json`` output.

    Supports both the standard ``command.data.groups`` envelope returned by ``agy usage --json``
    and direct top-level ``groups`` arrays.
    """
    if not isinstance(parsed, dict):
        return [], ""

    container: dict[str, Any] = parsed
    cmd_obj = parsed.get("command")
    if isinstance(cmd_obj, dict) and isinstance(cmd_obj.get("data"), dict):
        container = cmd_obj["data"]
    elif isinstance(parsed.get("data"), dict):
        container = parsed["data"]

    description = str(container.get("description") or "").strip()
    raw_groups = container.get("groups")
    if not isinstance(raw_groups, list):
        return [], description

    groups: list[dict[str, Any]] = []
    for grp in raw_groups:
        if not isinstance(grp, dict):
            continue
        raw_buckets = grp.get("buckets")
        if not isinstance(raw_buckets, list):
            continue
        buckets: list[dict[str, Any]] = []
        for b in raw_buckets:
            if not isinstance(b, dict):
                continue
            frac = b.get("remaining_fraction")
            if isinstance(frac, (int, float)):
                rem_pct = round(max(0.0, min(1.0, float(frac))) * 100.0, 1)
            elif isinstance(b.get("remaining_pct"), (int, float)):
                rem_pct = round(max(0.0, min(100.0, float(b["remaining_pct"]))), 1)
            else:
                continue
            window = str(b.get("window") or "")
            raw_name = str(b.get("name") or window or b.get("id") or "Limit")
            short_label = (
                "Weekly"
                if window == "weekly" or "weekly" in raw_name.lower()
                else "5-Hour"
                if window == "5h" or "five hour" in raw_name.lower() or "5-hour" in raw_name.lower()
                else raw_name
            )
            buckets.append(
                {
                    "id": str(b.get("id") or short_label.lower()),
                    "name": raw_name,
                    "label": short_label,
                    "window": window,
                    "remaining_pct": rem_pct,
                    "used_pct": round(100.0 - rem_pct, 1),
                    "reset_time": str(b.get("reset_time") or "") or None,
                    "description": str(b.get("description") or "").strip() or None,
                }
            )
        if buckets:
            groups.append(
                {
                    "name": str(grp.get("name") or "Models"),
                    "description": str(grp.get("description") or "").strip() or None,
                    "buckets": buckets,
                }
            )
    return groups, description


def _normalize_usage_dict(raw: dict[str, Any]) -> dict[str, int]:
    """Normalize a token-usage mapping into consistent integer counts."""
    out: dict[str, int] = {}
    for key in ("input_tokens", "output_tokens", "cache_read_tokens", "thinking_tokens", "total_tokens"):
        val = raw.get(key)
        if isinstance(val, (int, float)) and val >= 0:
            out[key] = int(val)
    if "total_tokens" not in out and (out.get("input_tokens") or out.get("output_tokens")):
        out["total_tokens"] = out.get("input_tokens", 0) + out.get("output_tokens", 0)
    return out


def _accumulate_transcript_usage(usage: dict[str, int], entry: dict[str, Any]) -> None:
    """Add per-step token counters from one Antigravity ``PLANNER_RESPONSE`` into ``usage``."""
    added = False
    for key in ("input_tokens", "output_tokens", "cache_read_tokens", "thinking_tokens"):
        val = entry.get(key)
        if isinstance(val, (int, float)) and val > 0:
            usage[key] = usage.get(key, 0) + int(val)
            added = True
    if added:
        # Match agy's own `total_tokens` convention (`input_tokens + output_tokens`),
        # keeping `cache_read_tokens` broken out separately.
        usage["total_tokens"] = usage.get("input_tokens", 0) + usage.get("output_tokens", 0)


def _parse_codex_transcript_entry(entry: dict[str, Any]) -> list[dict[str, Any]]:
    """Convert one OpenAI Codex CLI session JSONL line into normalized Dazzle events."""
    ts = str(entry.get("timestamp") or entry.get("created_at") or "")
    etype = str(entry.get("type") or "").lower()
    payload = entry.get("payload") if isinstance(entry.get("payload"), dict) else entry
    role = str(payload.get("role") or "").lower()
    events: list[dict[str, Any]] = []

    if etype in {"session_meta", "turn_context"}:
        return events

    if role == "user":
        text = _extract_transcript_text(payload)
        if text:
            events.append({"kind": "user", "text": text, "ts": ts})
        return events

    if role == "assistant":
        text = _extract_transcript_text(payload)
        if text:
            events.append({"kind": "assistant", "text": text, "ts": ts})
        return events

    if etype in {"item.started", "item.completed"} and isinstance(entry.get("item"), dict):
        return _extract_codex_item_events(etype, entry["item"], ts)

    ptype = str(payload.get("type") or "").lower()
    if ptype == "function_call":
        name = str(payload.get("name") or "tool")
        events.append({"kind": "tool_call", "name": name, "args": payload.get("arguments"), "ts": ts})
    elif ptype == "function_call_output":
        out = str(payload.get("output") or "").strip()
        if out:
            events.append({"kind": "tool_result", "name": "tool", "text": out[:2000], "ts": ts})
    elif ptype == "reasoning":
        text = _extract_transcript_text(payload)
        if text:
            events.append({"kind": "thought", "text": text, "ts": ts})
    return events


def _load_codex_transcript_events(log_path: Path) -> list[dict[str, Any]]:
    """Read and normalize conversation events from a local Codex CLI ``.jsonl`` session log."""
    events: list[dict[str, Any]] = []
    try:
        lines = log_path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError:
        return events

    for raw in lines:
        if not raw.strip():
            continue
        try:
            entry = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(entry, dict):
            events.extend(_parse_codex_transcript_entry(entry))
    return events


def _summarize_codex_transcript(log_path: Path, mtime: float) -> dict[str, Any] | None:
    """Build compact monitor metadata (title, cwd, status, preview) for one Codex CLI log."""
    thread_id = log_path.stem
    title = f"Codex {thread_id[:8]}"
    cwd = ""
    needs_attention = False
    status = "idle"
    last_preview = ""
    turn_count = 0

    try:
        lines = log_path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError:
        return None

    for raw in lines:
        if not raw.strip():
            continue
        try:
            entry = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict):
            continue
        etype = str(entry.get("type") or "").lower()
        payload = entry.get("payload") if isinstance(entry.get("payload"), dict) else entry
        if etype == "session_meta":
            if payload.get("id"):
                thread_id = str(payload["id"])
            if payload.get("cwd"):
                cwd = str(payload["cwd"])
        elif etype == "thread.started" and entry.get("thread_id"):
            thread_id = str(entry["thread_id"])
        else:
            role = str(payload.get("role") or "").lower()
            text = _extract_transcript_text(payload)
            if role == "user" and text:
                turn_count += 1
                if title.startswith("Codex "):
                    title = _compact_snippet(text.splitlines()[0], 72)

    for raw in reversed(lines[-20:]):
        if not raw.strip():
            continue
        try:
            entry = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict):
            continue
        payload = entry.get("payload") if isinstance(entry.get("payload"), dict) else entry
        role = str(payload.get("role") or "").lower()
        text = _extract_transcript_text(payload)
        if text:
            last_preview = _compact_snippet(text, 160)
        if role == "assistant" and text:
            if text.strip().endswith("?"):
                needs_attention = True
                status = "waiting_input"
            break

    updated_iso = datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat()
    return {
        "id": f"codex:{thread_id}",
        "provider": "codex",
        "conversation_id": thread_id,
        "cwd": cwd,
        "title": title,
        "turn_count": turn_count,
        "status": status,
        "needs_attention": needs_attention,
        "preview": last_preview,
        "updated_at": updated_iso,
        "source": "codex_session",
    }


def _extract_transcript_text(entry: dict[str, Any]) -> str:
    """Pull readable text out of various transcript JSONL entry shapes (agy & codex)."""
    for key in ("text", "message", "content", "prompt"):
        val = entry.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, list):
            parts = []
            for item in val:
                if isinstance(item, dict):
                    txt = item.get("text") or item.get("input_text") or item.get("output_text")
                    if isinstance(txt, str) and txt.strip():
                        parts.append(txt)
                elif isinstance(item, str) and item.strip():
                    parts.append(item)
            joined = "\n".join(parts).strip()
            if joined:
                return joined
    return ""
