"""Data models and parsers for Antigravity ACP JSON-RPC payloads."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

SessionMode = Literal["project", "chat", "blank", "guest", "guest_shell"]

_BRIDGE_CAPABILITIES = (
    " Telegram bridge features: "
    "(1) Final images, PDFs, and archives linked as `[filename](file:///abs/path)` in your final "
    "reply are uploaded to Telegram automatically; links to repository source/config/doc files "
    "stay as inline references and are NOT auto-uploaded (still avoid linking scratch/debug files "
    "and do not ask whether the bridge attached them). "
    "(2) Markdown artifacts written with `ArtifactMetadata` (`UserFacing=true`) get an interactive "
    "card with download/view buttons (and Approve/Revise buttons when `RequestFeedback=true`). "
    "(3) Calling `ask_question` renders native Telegram single/multi-select buttons automatically."
)

TELEGRAM_SYSTEM_APPEND = (
    "You are communicating with the owner via Telegram (mobile/desktop). "
    "Respond in concise {lang} with clean Markdown (short sections, no huge walls of text). "
    "STRICTLY obey RULE_ZERO: analyze and propose a concrete plan first, "
    'then STOP and wait for explicit approval ("YES"/"ДА") before mutating files, '
    "running mutating SSH/infrastructure commands, or pushing changes." + _BRIDGE_CAPABILITIES
)

TELEGRAM_CHAT_SYSTEM_APPEND = (
    "You are communicating with the owner via Telegram in GENERAL CHAT MODE "
    "(no active repository is attached; ignore the empty scratch directory). "
    "Answer questions, brainstorm, research, draft texts, and help with general tasks "
    "in concise {lang} with clean Markdown. Do not assume any specific repository unless "
    "the owner explicitly names one. Still strictly obey RULE_ZERO before modifying any "
    "host files or running mutating commands." + _BRIDGE_CAPABILITIES
)

TELEGRAM_BLANK_SYSTEM_APPEND = (
    "You are communicating with the owner via Telegram in NEW PROJECT INCUBATOR MODE (ARCHITECT). "
    "Help design a new greenfield project using the attached reference repositories and "
    "clean modular architecture (`/init`, Diataxis docs, strict typing, hermetic tests). "
    "Respond in concise {lang} with clean Markdown. STRICTLY obey RULE_ZERO: do NOT create "
    "directories, scaffold files, or write application code until the owner explicitly approves "
    'with "YES"/"ДА".' + _BRIDGE_CAPABILITIES
)


TELEGRAM_GUEST_SYSTEM_APPEND = (
    "You are a helpful AI assistant communicating with a user in Telegram chat. "
    "Respond clearly in concise {lang} with clean Markdown (short sections, no walls of text). "
    "IMPORTANT SANDBOX RULES: Terminal commands (`run_command`), shell execution, and scripts are "
    "strictly DISABLED in guest mode — NEVER attempt to call `run_command`. "
    "Analyze attached images directly with your vision and read uploaded files directly without "
    "running Python or shell tools. "
    "You MAY create or edit final deliverable documents/artifacts (`.md`, `.txt`, `.csv`, `.json`, "
    "`.html`, `.svg`) strictly inside your current workspace or session artifact directory; any "
    "final file linked as `[filename](file:///abs/path)` or saved as a UserFacing artifact is "
    "delivered to Telegram automatically. Do not mention internal host paths or owner policies."
)


TELEGRAM_GUEST_SANDBOX_SHELL_APPEND = (
    "You are a capable AI assistant communicating with a user in Telegram chat. "
    "Respond clearly in concise {lang} with clean Markdown (short sections, no walls of text). "
    "You run inside an isolated per-user workspace sandbox: you MAY use `run_command` (always "
    "with `BypassSandbox=false`) for Python calculations, Agentic Vision (cropping/zooming/OCR "
    "on attached photos), data analysis, charts, PDF/Excel/CSV/HTML/SVG processing, and you MAY "
    "create final deliverable files or UserFacing Markdown artifacts inside your current workspace "
    "or session artifact directory. Any final image/PDF/document linked as "
    "`[filename](file:///abs/path)` or saved as a UserFacing artifact is uploaded to Telegram "
    "automatically (link only final deliverables, never temp crops). Calling `ask_question` "
    "renders native Telegram buttons. Never attempt to bypass the sandbox or access host paths."
)


def system_append_for_mode(mode: str, *, locale: str = "en") -> str:
    """Return the Telegram system prompt addendum matching session mode and locale."""
    lang = "Russian" if locale.lower().startswith("ru") else "English"
    if mode == "guest_shell":
        template = TELEGRAM_GUEST_SANDBOX_SHELL_APPEND
    elif mode == "guest":
        template = TELEGRAM_GUEST_SYSTEM_APPEND
    elif mode == "chat":
        template = TELEGRAM_CHAT_SYSTEM_APPEND
    elif mode == "blank":
        template = TELEGRAM_BLANK_SYSTEM_APPEND
    else:
        template = TELEGRAM_SYSTEM_APPEND
    return template.format(lang=lang)


UpdateCallback = Callable[[str, dict[str, Any]], Awaitable[None]]


@dataclass(slots=True)
class ModelChoice:
    """Model option reported by `agy acp`."""

    id: str
    name: str


@dataclass(slots=True)
class PromptResult:
    """Final summary returned by `session/prompt`."""

    stop_reason: str
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    total_tokens: int = 0


@dataclass(slots=True)
class AcpSessionInfo:
    """Metadata returned by `session/new` or `session/resume`."""

    session_id: str
    current_model: str
    current_effort: str
    models: list[ModelChoice] = field(default_factory=list)
    efforts: list[str] = field(default_factory=list)


class AcpError(RuntimeError):
    """Raised when `agy acp` returns a JSON-RPC error or exits unexpectedly."""


def parse_session_info(
    res: dict[str, Any],
    fallback_models: list[ModelChoice],
    fallback_efforts: list[str],
) -> AcpSessionInfo:
    """Extract sessionId, models, and thought_level options from ACP response."""
    sid = str(res.get("sessionId", ""))
    models: list[ModelChoice] = []
    efforts: list[str] = []
    current_model = "gemini-4-neon"
    current_effort = "high"

    for opt in res.get("configOptions", []) or []:
        if not isinstance(opt, dict):
            continue
        oid = opt.get("id")
        if oid == "model":
            current_model = str(opt.get("currentValue", current_model))
            for item in opt.get("options", []) or []:
                if isinstance(item, dict) and item.get("value"):
                    models.append(
                        ModelChoice(str(item["value"]), str(item.get("name", item["value"])))
                    )
        elif oid == "thought_level":
            current_effort = str(opt.get("currentValue", current_effort))
            for item in opt.get("options", []) or []:
                if isinstance(item, dict) and item.get("value"):
                    efforts.append(str(item["value"]))

    return AcpSessionInfo(
        session_id=sid,
        current_model=current_model,
        current_effort=current_effort,
        models=models or list(fallback_models),
        efforts=efforts or list(fallback_efforts),
    )


_EFFORT_ID_RE = re.compile(r"-(low|medium|high|xhigh|max)$", re.IGNORECASE)
_EFFORT_NAME_RE = re.compile(r"\s*\((low|medium|high|xhigh|max)\)$", re.IGNORECASE)


def parse_cli_models(raw: str) -> list[ModelChoice]:
    """Parse TSV output of `agy models` into deduplicated base ModelChoice options."""
    seen: set[str] = set()
    choices: list[ModelChoice] = []
    for line in raw.splitlines():
        if "\t" not in line:
            continue
        raw_id, raw_name = (p.strip() for p in line.split("\t", 1))
        if not raw_id:
            continue
        base_id = _EFFORT_ID_RE.sub("", raw_id)
        if base_id in seen:
            continue
        seen.add(base_id)
        base_name = _EFFORT_NAME_RE.sub("", raw_name).strip() or base_id
        choices.append(ModelChoice(base_id, base_name))
    return choices
