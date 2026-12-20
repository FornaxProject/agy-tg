"""Async JSON-RPC 2.0 client for `agy acp` (Agent Client Protocol v1)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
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
RestartHook = Callable[[str], Awaitable[None]]


def _binary_identity(binary: str) -> tuple[int, int] | None:
    """Return POSIX (st_dev, st_ino) for binary path, or None if unresolvable."""
    resolved = binary if os.path.sep in binary else shutil.which(binary)
    if not resolved:
        home_bin = os.path.join(os.path.expanduser("~"), ".local", "bin", binary)
        resolved = home_bin if os.path.isfile(home_bin) else None
    if not resolved:
        return None
    try:
        st = os.stat(resolved)
    except OSError:
        return None
    return (st.st_dev, st.st_ino)


def is_stale_binary_error(exc: Exception) -> bool:
    """Return True when ACP failed to spawn a worker because its binary was replaced/deleted."""
    if not isinstance(exc, AcpError):
        return False
    msg = str(exc).lower()
    return "no such file or directory" in msg and ("fork/exec" in msg or "starting worker" in msg)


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
        on_restart: RestartHook | None = None,
        check_binary_stale: bool = True,
        start_timeout: float = 30.0,
    ) -> None:
        self._agy_bin = agy_bin
        self._command = command or (
            agy_bin,
            "acp",
            "--dangerously-skip-permissions",
            "--process-per-session",
        )
        self._permission_handler = permission_handler
        self._on_restart = on_restart
        self._check_binary_stale = check_binary_stale
        self._start_timeout = max(5.0, start_timeout)
        self._extra_env: dict[str, str] = {}
        self._proc: asyncio.subprocess.Process | None = None
        self._binary_identity: tuple[int, int] | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._listeners: dict[str, UpdateCallback] = {}
        self._next_id = 1
        self._start_lock = asyncio.Lock()
        self._restart_lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self.process_epoch = 0
        self.available_models: list[ModelChoice] = []
        self.available_efforts: list[str] = ["low", "medium", "high", "xhigh", "max"]

    @property
    def is_running(self) -> bool:
        """Return True when the underlying ACP subprocess is alive."""
        return self._proc is not None and self._proc.returncode is None

    def is_binary_stale(self) -> bool:
        """Return True when the running ACP subprocess points to a replaced or deleted binary."""
        if not self._check_binary_stale or not self.is_running:
            return False
        if self._binary_identity is not None:
            current = _binary_identity(self._agy_bin)
            if current is not None and current != self._binary_identity:
                return True
        if self._proc is not None:
            try:
                if os.readlink(f"/proc/{self._proc.pid}/exe").endswith(" (deleted)"):
                    return True
            except OSError:
                pass
        return False

    async def restart(self, *, reason: str) -> None:
        """Stop and re-spawn the ACP subprocess (e.g. after CLI self-update)."""
        async with self._restart_lock:
            log.warning("acp_restarting", reason=reason, prev_epoch=self.process_epoch)
            await self.stop()
            if self._on_restart is not None:
                try:
                    await self._on_restart(reason)
                except Exception:
                    log.warning("acp_on_restart_hook_failed", reason=reason)
            await self.start()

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
            self._binary_identity = (
                _binary_identity(self._agy_bin) if self._check_binary_stale else None
            )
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
            try:
                await self._request(
                    "initialize",
                    {
                        "protocolVersion": 1,
                        "clientCapabilities": {},
                        "clientInfo": {"name": "agy-tg", "version": __version__},
                    },
                    timeout=self._start_timeout,
                )
            except BaseException:
                await self._stop_unlocked()
                raise
            self.process_epoch += 1
            log.info("acp_initialized", pid=self._proc.pid, epoch=self.process_epoch)

    async def _stop_unlocked(self) -> None:
        had_proc = self._proc is not None
        for task in (self._reader_task, self._stderr_task):
            if task is not None and task is not asyncio.current_task():
                task.cancel()
        self._reader_task = self._stderr_task = None
        proc = self._proc
        self._proc = None
        self._binary_identity = None
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=5.0)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                with contextlib.suppress(Exception):
                    await proc.wait()
        if had_proc:
            self.process_epoch += 1

    async def stop(self) -> None:
        """Gracefully terminate the `agy acp` subprocess."""
        await self._stop_unlocked()

    def register_listener(self, session_id: str, cb: UpdateCallback) -> None:
        self._listeners[session_id] = cb

    def unregister_listener(self, session_id: str) -> None:
        self._listeners.pop(session_id, None)

    async def _request_with_stale_recovery(
        self, method: str, params: dict[str, Any], *, timeout: float
    ) -> dict[str, Any]:
        try:
            return await self._request(method, params, timeout=timeout)
        except AcpError as exc:
            if not (is_stale_binary_error(exc) or self.is_binary_stale()):
                raise
            await self.restart(reason="stale_binary")
            return await self._request(method, params, timeout=timeout)

    async def new_session(
        self,
        *,
        cwd: str,
        extra_dirs: tuple[str, ...] = (),
        model: str | None = None,
        effort: str | None = None,
        mode: str = "project",
        locale: str = "en",
    ) -> AcpSessionInfo:
        await self.start()
        params: dict[str, Any] = {
            "cwd": cwd,
            "mcpServers": [],
            "_meta": {
                "antigravity": {
                    "systemPrompt": {"append": system_append_for_mode(mode, locale=locale)}
                }
            },
        }
        if extra_dirs:
            params["additionalDirectories"] = list(extra_dirs)
        info = self._capture_info(
            await self._request_with_stale_recovery("session/new", params, timeout=45.0)
        )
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
        res = await self._request_with_stale_recovery("session/resume", params, timeout=45.0)
        return self._capture_info({"sessionId": session_id, **res})

    async def close_session(self, session_id: str) -> None:
        if not self.is_running:
            return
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
        self, session_id: str, blocks: list[dict[str, Any]], *, timeout: float = 3600.0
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
        try:
            async with self._write_lock:
                self._proc.stdin.write(line)
                await self._proc.stdin.drain()
        except OSError as exc:
            raise AcpError(f"ACP transport write error: {type(exc).__name__}") from exc

    async def _request(
        self, method: str, params: dict[str, Any], *, timeout: float
    ) -> dict[str, Any]:
        req_id = self._next_id
        self._next_id += 1
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[req_id] = fut
        try:
            await self._send({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
            msg = await fut if timeout <= 0 else await asyncio.wait_for(fut, timeout=timeout)
        finally:
            self._pending.pop(req_id, None)
        if "error" in msg:
            raise AcpError(f"ACP {method} error: {msg['error']}")
        res = msg.get("result")
        return res if isinstance(res, dict) else {}

    async def _read_loop(self) -> None:
        proc = self._proc
        assert proc is not None and proc.stdout is not None
        try:
            while raw := await proc.stdout.readline():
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
        except (ValueError, OSError) as exc:
            log.warning("acp_read_loop_error", error=type(exc).__name__)
        finally:
            if self._proc is proc:
                if proc.returncode is None:
                    with contextlib.suppress(ProcessLookupError):
                        proc.terminate()
                self._proc = None
                self._binary_identity = None
                self.process_epoch += 1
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
