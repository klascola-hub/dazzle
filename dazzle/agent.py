"""Multi-provider CLI agent manager (`agy` and OpenAI `codex`) with live NDJSON streaming and session discovery."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx

from dazzle.models import utc_now_iso

BroadcastFn = Callable[[dict[str, Any]], Awaitable[None]]

SUPPORTED_PROVIDERS = ("agy", "codex")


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
        is_error = bool(obj.get("is_error"))
        text = obj.get("result") or obj.get("text") or obj.get("error") or ""
        if is_error:
            events.append({"kind": "error", "text": str(text or "Agent turn failed"), "ts": ts})
        elif text:
            events.append({"kind": "result", "text": str(text), "ts": ts})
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
        codex_sessions_dir: Path | None = None,
    ) -> None:
        """Initialize the agent manager with optional binary and transcript-dir overrides."""
        self.base_dir = base_dir
        self._broadcast = broadcast
        self._explicit_binaries: dict[str, str | None] = {
            "agy": agy_binary,
            "codex": codex_binary,
        }
        self._brain_dir = brain_dir or (Path.home() / ".gemini" / "antigravity" / "brain")
        self._codex_sessions_dir = codex_sessions_dir or (Path.home() / ".codex" / "sessions")
        self._sessions: dict[str, AgentSession] = {}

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
        session.updated_at = utc_now_iso()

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
        cmd = [binary, "--print", "--output-format", "stream-json"]
        if session.mode in {"plan", "accept-edits", "auto"}:
            cmd.extend(["--mode", session.mode])
        if session.model:
            cmd.extend(["--model", session.model])
        if session.conversation_id:
            cmd.extend(["--conversation", session.conversation_id])
        cmd.append(prompt)
        return cmd

    async def _run_turn(self, session: AgentSession, prompt: str) -> None:
        """Spawn the provider CLI subprocess, stream NDJSON events, and update final status."""
        cmd = self._build_command(session, prompt)
        # On Windows, npm-installed .cmd/.bat shims (like codex.cmd) need cmd.exe /c.
        if sys.platform == "win32" and cmd[0].lower().endswith((".cmd", ".bat")):
            cmd = ["cmd.exe", "/c", *cmd]

        saw_result_event = False
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=session.cwd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            session._process = proc

            async def _read_stdout() -> None:
                """Parse NDJSON lines from stdout incrementally and broadcast live events."""
                nonlocal saw_result_event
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
                        if ev["kind"] == "result":
                            saw_result_event = True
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

            await asyncio.gather(_read_stdout(), _read_stderr())
            rc = await proc.wait()

            if rc != 0:
                err_msg = "".join(stderr_chunks).strip() or f"{session.provider} exited with status {rc}"
                session.status = "error"
                session.error = err_msg
                session.needs_attention = True
                ev = {"kind": "error", "text": err_msg, "ts": utc_now_iso()}
                session.events.append(ev)
                await self._broadcast({"type": "agent_event", "session_id": session.id, "event": ev})
            else:
                if session.needs_attention:
                    session.status = "waiting_input"
                else:
                    last_text = next(
                        (
                            str(e.get("text", "")).strip()
                            for e in reversed(session.events)
                            if e["kind"] in {"assistant", "result"}
                        ),
                        "",
                    )
                    if last_text.endswith("?"):
                        session.status = "waiting_input"
                        session.needs_attention = True
                    else:
                        session.status = "idle"
                        if not saw_result_event and not last_text:
                            ev = {"kind": "system", "text": "Turn completed.", "ts": utc_now_iso()}
                            session.events.append(ev)
                            await self._broadcast(
                                {"type": "agent_event", "session_id": session.id, "event": ev}
                            )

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
            session._process = None
            session.updated_at = utc_now_iso()
            await self._broadcast({"type": "agent_sessions_updated"})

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

    def _scan_local_transcripts(self, limit: int = 20) -> list[dict[str, Any]]:
        """Inspect local Antigravity brain transcripts for existing terminal/IDE sessions."""
        if not self._brain_dir.exists() or not self._brain_dir.is_dir():
            return []

        candidates: list[tuple[float, Path, str]] = []
        for conv_dir in self._brain_dir.iterdir():
            if not conv_dir.is_dir():
                continue
            transcript = conv_dir / ".system_generated" / "logs" / "transcript.jsonl"
            if transcript.is_file():
                try:
                    mtime = transcript.stat().st_mtime
                    candidates.append((mtime, transcript, conv_dir.name))
                except OSError:
                    continue

        candidates.sort(key=lambda item: item[0], reverse=True)
        sessions: list[dict[str, Any]] = []

        for mtime, transcript_path, conv_id in candidates[:limit]:
            title = f"Session {conv_id[:8]}"
            needs_attention = False
            status = "idle"
            last_preview = ""

            try:
                lines = transcript_path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
                for raw in lines[:25]:
                    try:
                        entry = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    role = str(entry.get("role") or entry.get("type") or "").lower()
                    text = _extract_transcript_text(entry)
                    if role in {"user", "human"} and text:
                        title = text.splitlines()[0].strip()[:72]
                        break

                for raw in reversed(lines[-10:]):
                    try:
                        entry = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    text = _extract_transcript_text(entry)
                    role = str(entry.get("role") or entry.get("type") or "").lower()
                    if text:
                        last_preview = text.strip()[:140]
                    if entry.get("waiting_for_input") or entry.get("requires_approval"):
                        needs_attention = True
                        status = "waiting_input"
                        break
                    if role in {"assistant", "model"} and text:
                        if text.strip().endswith("?"):
                            needs_attention = True
                            status = "waiting_input"
                        break
                    if role in {"user", "human"}:
                        status = "running"
                        break
            except OSError:
                continue

            updated_iso = datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat()
            sessions.append(
                {
                    "id": conv_id,
                    "provider": "agy",
                    "conversation_id": conv_id,
                    "title": title,
                    "status": status,
                    "needs_attention": needs_attention,
                    "preview": last_preview,
                    "updated_at": updated_iso,
                    "source": "transcript",
                }
            )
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
            thread_id = log_path.stem
            title = f"Codex {thread_id[:8]}"
            cwd = ""
            needs_attention = False
            status = "idle"
            last_preview = ""

            try:
                lines = log_path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
                for raw in lines[:40]:
                    try:
                        entry = json.loads(raw)
                    except json.JSONDecodeError:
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
                        if role == "user" and text and title.startswith("Codex "):
                            title = text.splitlines()[0].strip()[:72]

                for raw in reversed(lines[-15:]):
                    try:
                        entry = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    payload = entry.get("payload") if isinstance(entry.get("payload"), dict) else entry
                    role = str(payload.get("role") or "").lower()
                    text = _extract_transcript_text(payload)
                    if text:
                        last_preview = text.strip()[:140]
                    if role == "assistant" and text:
                        if text.strip().endswith("?"):
                            needs_attention = True
                            status = "waiting_input"
                        break
            except OSError:
                continue

            updated_iso = datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat()
            sessions.append(
                {
                    "id": f"codex:{thread_id}",
                    "provider": "codex",
                    "conversation_id": thread_id,
                    "cwd": cwd,
                    "title": title,
                    "status": status,
                    "needs_attention": needs_attention,
                    "preview": last_preview,
                    "updated_at": updated_iso,
                    "source": "codex_session",
                }
            )
        return sessions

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
