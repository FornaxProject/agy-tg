"""Async JSON-RPC 2.0 client for `agy acp` (Agent Client Protocol v1)."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Awaitable, Callable
from typing import Any

import structlog

from agy_tg import __version__
from agy_tg.acp_types import (
    AcpError,
    AcpSessionInfo,
    ModelChoice,
    PromptResult,
    UpdateCallback,
    parse_session_info,
    system_append_for_mode,
)

log = structlog.get_logger(__name__)
PermissionHandler = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]


def default_deny_permission(params: dict[str, Any]) -> dict[str, Any]:
    """Build a fail-closed reject/cancelled outcome for session/request_permission."""
    raw_opts = params.get("options")
    if isinstance(raw_opts, list):
        for opt in raw_opts:
            if isinstance(opt, dict) and "reject" in str(opt.get("kind", "")):
                opt_id = opt.get("optionId")
                if isinstance(opt_id, str) and opt_id:
                    return {"outcome": {"outcome": "selected", "optionId": opt_id}}
    return {"outcome": {"outcome": "cancelled"}}


class AcpClient:
    """Manages a persistent `agy acp --dangerously-skip-permissions` subprocess."""

    def __init__(
        self,
        agy_bin: str,
        *,
        command: tuple[str, ...] | None = None,
        permission_handler: PermissionHandler | None = None,
    ) -> None:
        self._agy_bin = agy_bin
        self._command = command or (
            agy_bin,
            "acp",
            "--dangerously-skip-permissions",
            "--process-per-session",
        )
        self._permission_handler = permission_handler
        self._extra_env: dict[str, str] = {}
        self._proc: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._listeners: dict[str, UpdateCallback] = {}
        self._next_id = 1
        self._start_lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self.process_epoch = 0
        self.available_models: list[ModelChoice] = []
        self.available_efforts: list[str] = ["low", "medium", "high", "xhigh", "max"]

    @property
    def is_running(self) -> bool:
        """Return True when the underlying ACP subprocess is alive."""
        return self._proc is not None and self._proc.returncode is None

    def set_extra_env(self, extra: dict[str, str]) -> None:
        """Set additional environment variables passed to the next ACP subprocess spawn."""
        self._extra_env = dict(extra)

    async def start(self) -> None:
        """Spawn and initialize the ACP subprocess if not already running."""
        async with self._start_lock:
            if self._proc is not None and self._proc.returncode is None:
                return
            env = os.environ.copy()
            home = os.path.expanduser("~")
            env["PATH"] = f"{home}/.local/bin:{home}/.local/share/mise/shims:" + env.get("PATH", "")
            env.update(self._extra_env)
            self._proc = await asyncio.create_subprocess_exec(
                *self._command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=16 * 1024 * 1024,
                env=env,
            )
            self._reader_task = asyncio.create_task(self._read_loop())
            self._stderr_task = asyncio.create_task(self._drain_stderr())
            await self._request(
                "initialize",
                {
                    "protocolVersion": 1,
                    "clientCapabilities": {},
                    "clientInfo": {"name": "agy-tg", "version": __version__},
                },
                timeout=30.0,
            )
            self.process_epoch += 1
            log.info("acp_initialized", pid=self._proc.pid, epoch=self.process_epoch)

    async def stop(self) -> None:
        """Gracefully terminate the `agy acp` subprocess."""
        for task in (self._reader_task, self._stderr_task):
            if task is not None:
                task.cancel()
        self._reader_task = self._stderr_task = None
        if self._proc is not None and self._proc.returncode is None:
            self._proc.terminate()
            try:
                await asyncio.wait_for(self._proc.wait(), timeout=5.0)
            except TimeoutError:
                self._proc.kill()
                await self._proc.wait()
        self._proc = None

    def register_listener(self, session_id: str, cb: UpdateCallback) -> None:
        self._listeners[session_id] = cb

    def unregister_listener(self, session_id: str) -> None:
        self._listeners.pop(session_id, None)

    async def new_session(
        self,
        *,
        cwd: str,
        extra_dirs: tuple[str, ...] = (),
        model: str | None = None,
        effort: str | None = None,
        mode: str = "project",
    ) -> AcpSessionInfo:
        await self.start()
        params: dict[str, Any] = {
            "cwd": cwd,
            "mcpServers": [],
            "_meta": {"antigravity": {"systemPrompt": {"append": system_append_for_mode(mode)}}},
        }
        if extra_dirs:
            params["additionalDirectories"] = list(extra_dirs)
        info = self._capture_info(await self._request("session/new", params, timeout=45.0))
        if model and model != info.current_model:
            await self.set_model(info.session_id, model, effort=effort)
            info.current_model = model
        elif effort and effort != info.current_effort:
            await self.set_effort(info.session_id, model or info.current_model, effort)
            info.current_effort = effort
        return info

    async def resume_session(
        self, *, session_id: str, cwd: str, extra_dirs: tuple[str, ...] = ()
    ) -> AcpSessionInfo:
        await self.start()
        params: dict[str, Any] = {"sessionId": session_id, "cwd": cwd, "mcpServers": []}
        if extra_dirs:
            params["additionalDirectories"] = list(extra_dirs)
        res = await self._request("session/resume", params, timeout=45.0)
        return self._capture_info({"sessionId": session_id, **res})

    async def close_session(self, session_id: str) -> None:
        await self.start()
        try:
            await self._request("session/close", {"sessionId": session_id}, timeout=15.0)
        except AcpError:
            log.warning("acp_close_ignored", session_id=session_id)

    async def set_model(self, session_id: str, model_id: str, *, effort: str | None = None) -> None:
        await self.start()
        slug = f"{model_id}-{effort}" if effort else model_id
        await self._set_option_or_slug(session_id, "model", model_id, slug)
        if effort:
            await self.set_effort(session_id, model_id, effort)

    async def set_effort(self, session_id: str, model_id: str, effort: str) -> None:
        await self.start()
        try:
            await self._set_option_or_slug(
                session_id, "thought_level", effort, f"{model_id}-{effort}"
            )
        except AcpError:
            log.warning("acp_effort_unsupported", model=model_id, effort=effort)

    async def _set_option_or_slug(
        self, session_id: str, config_id: str, value: str, fallback_slug: str
    ) -> None:
        opt = {"sessionId": session_id, "configId": config_id, "value": value}
        try:
            await self._request("session/set_config_option", opt, timeout=15.0)
        except AcpError:
            await self._request(
                "session/set_model",
                {"sessionId": session_id, "modelId": fallback_slug},
                timeout=15.0,
            )

    async def prompt(
        self, session_id: str, blocks: list[dict[str, Any]], *, timeout: float = 1800.0
    ) -> PromptResult:
        await self.start()
        res = await self._request(
            "session/prompt", {"sessionId": session_id, "prompt": blocks}, timeout=timeout
        )
        raw_usage = res.get("usage")
        usage: dict[str, Any] = raw_usage if isinstance(raw_usage, dict) else {}
        return PromptResult(
            stop_reason=str(res.get("stopReason", "end_turn")),
            input_tokens=int(usage.get("inputTokens", 0) or 0),
            output_tokens=int(usage.get("outputTokens", 0) or 0),
            cached_tokens=int(usage.get("cachedReadTokens", 0) or 0),
            total_tokens=int(usage.get("totalTokens", 0) or 0),
        )

    async def cancel(self, session_id: str) -> None:
        if self._proc is None or self._proc.returncode is not None:
            return
        await self._send(
            {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": session_id}}
        )

    def _capture_info(self, res: dict[str, Any]) -> AcpSessionInfo:
        info = parse_session_info(res, self.available_models, self.available_efforts)
        if info.models:
            self.available_models = list(info.models)
        if info.efforts:
            self.available_efforts = list(info.efforts)
        return info

    async def _send(self, payload: dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise AcpError("ACP process is not running")
        line = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        async with self._write_lock:
            self._proc.stdin.write(line)
            await self._proc.stdin.drain()

    async def _request(
        self, method: str, params: dict[str, Any], *, timeout: float
    ) -> dict[str, Any]:
        req_id = self._next_id
        self._next_id += 1
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[req_id] = fut
        try:
            await self._send({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
            msg = await asyncio.wait_for(fut, timeout=timeout)
        finally:
            self._pending.pop(req_id, None)
        if "error" in msg:
            raise AcpError(f"ACP {method} error: {msg['error']}")
        res = msg.get("result")
        return res if isinstance(res, dict) else {}

    async def _read_loop(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        try:
            while raw := await self._proc.stdout.readline():
                try:
                    msg = json.loads(raw.decode("utf-8", errors="replace"))
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if "id" in msg and "method" in msg:
                    await self._handle_server_request(msg)
                elif "id" in msg and (fut := self._pending.get(msg["id"])) is not None:
                    if not fut.done():
                        fut.set_result(msg)
                elif msg.get("method") == "session/update":
                    await self._dispatch_update(msg.get("params"))
        finally:
            err = AcpError("ACP subprocess exited unexpectedly")
            for fut in list(self._pending.values()):
                if not fut.done():
                    fut.set_exception(err)
            self._pending.clear()

    async def _drain_stderr(self) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        while raw := await proc.stderr.readline():
            line = raw.decode("utf-8", errors="replace").strip()
            if line:
                log.debug("acp_stderr", line=line[:400])

    async def _handle_server_request(self, msg: dict[str, Any]) -> None:
        req_id = msg.get("id")
        method = str(msg.get("method", ""))
        raw_params = msg.get("params")
        params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}
        if method == "session/request_permission":
            sid = str(params.get("sessionId", ""))
            result = default_deny_permission(params)
            if self._permission_handler is not None:
                try:
                    result = await self._permission_handler(sid, params)
                except Exception:
                    log.exception("acp_permission_handler_error", session_id=sid)
            await self._send({"jsonrpc": "2.0", "id": req_id, "result": result})
            return
        await self._send(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Unsupported client method: {method}"},
            }
        )

    async def _dispatch_update(self, params: Any) -> None:
        if not isinstance(params, dict):
            return
        sid = str(params.get("sessionId", ""))
        update = params.get("update")
        if (cb := self._listeners.get(sid)) is not None and isinstance(update, dict):
            try:
                await cb(sid, update)
            except Exception:
                log.exception("acp_listener_error", session_id=sid)
