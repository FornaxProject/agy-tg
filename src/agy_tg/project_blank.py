"""New-project blank draft state, slug parser, and repository scaffolder."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from pathlib import Path

BLANK_TEMPLATES: tuple[tuple[str, str, str], ...] = (
    ("python-service", "py-svc", "Python service (uv, Ruff, mypy)"),
    ("python-bot", "py-bot", "Python Telegram bot"),
    ("go-service", "go", "Go service (golangci-lint v2)"),
    ("dotnet-app", ".net", ".NET 10 / C# 14"),
    ("empty", "empty", "Empty directory (git init)"),
)
_TEMPLATE_IDS = {t[0] for t in BLANK_TEMPLATES}
_GROUP_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_SLUG_RE = re.compile(r"^[a-z][a-z0-9-]{1,48}$")


@dataclass(slots=True)
class ProjectDraft:
    """Mutable draft built inside the Telegram 'Project Blank' wizard."""

    group: str = ""
    slug: str = ""
    template: str = "python-service"
    refs: list[str] = field(default_factory=list)
    description: str = ""
    awaiting_input: bool = False
    menu_message_id: int | None = None


def is_valid_group(group: str) -> bool:
    """Validate optional top-level group folder (empty string means projects_root)."""
    return group == "" or bool(_GROUP_RE.match(group))


def format_project_rel(group: str, slug: str) -> str:
    """Format relative project path (`group/slug` or `slug` when placed in projects_root)."""
    return f"{group}/{slug}" if group else slug


def template_label(template_id: str) -> str:
    """Return human-readable description of a blank template."""
    for tid, _short, full in BLANK_TEMPLATES:
        if tid == template_id:
            return full
    return template_id


def is_valid_slug(slug: str) -> bool:
    """Validate lowercase kebab-case repository slug."""
    return bool(_SLUG_RE.match(slug))


def parse_name_and_description(raw: str) -> tuple[str | None, str]:
    """Extract optional slug and description from free-form owner input."""
    text = raw.strip()
    if not text:
        return None, ""
    if is_valid_slug(text):
        return text, ""
    for sep in ("\n", " — ", " - ", "—", ":"):
        if sep in text:
            left, right = text.split(sep, 1)
            candidate = left.strip().lower()
            if is_valid_slug(candidate):
                return candidate, right.strip()
    return None, text


async def _run_cmd(args: list[str], *, cwd: Path | None = None, timeout: float = 25.0) -> None:
    proc = await asyncio.create_subprocess_exec(
        *args,
        cwd=str(cwd) if cwd is not None else None,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise RuntimeError(f"Command timed out: {' '.join(args[:3])}") from None
    if proc.returncode != 0:
        msg = err.decode("utf-8", errors="replace").strip()
        raise RuntimeError(msg[:300] or f"Command failed ({proc.returncode})")


async def scaffold_project(projects_root: Path, draft: ProjectDraft) -> Path:
    """Create a new project directory and initialize a clean git repository."""
    if not is_valid_group(draft.group):
        raise ValueError(f"Invalid project group: {draft.group}")
    if not is_valid_slug(draft.slug):
        raise ValueError("Project slug must be kebab-case: a-z, 0-9, hyphen (2..49 chars).")
    if draft.template not in _TEMPLATE_IDS:
        raise ValueError(f"Unknown template: {draft.template}")

    dest = (
        (projects_root / draft.group / draft.slug) if draft.group else (projects_root / draft.slug)
    )
    rel = format_project_rel(draft.group, draft.slug)
    if dest.exists() and any(dest.iterdir()):
        raise ValueError(f"Directory {rel} already exists and is not empty.")

    dest.mkdir(parents=True, exist_ok=True)
    if not (dest / ".git").exists():
        await _run_cmd(["git", "init", "-b", "main"], cwd=dest)
    return dest


def build_blank_prompt(draft: ProjectDraft, *, is_scaffolded: bool, locale: str = "en") -> str:
    """Build the initial ARCHITECT prompt passed to Antigravity after launching the blank."""
    is_ru = locale.lower().startswith("ru")
    refs_text = ", ".join(draft.refs) if draft.refs else ("не подключены" if is_ru else "none")
    desc = draft.description or (
        "(пользователь уточнит в следующем сообщении)" if is_ru else "(to be clarified next)"
    )
    tpl = template_label(draft.template)
    rel = format_project_rel(draft.group, draft.slug)
    grp_lbl = draft.group or ("корень" if is_ru else "root")
    if is_scaffolded:
        if is_ru:
            return (
                f"/init\n\n"
                f"Создан новый проект `{rel}` по шаблону `{draft.template}` "
                f"({tpl}).\n"
                f"Подключённые референсы (additionalDirectories): {refs_text}.\n"
                f"Исходное описание / ТЗ: {desc}\n\n"
                "Изучи подключённые референсы и шаблон, затем выдай компактный брифинг "
                "инициализации проекта (стек, сущности, план документации и "
                "1–2 уточняющих вопроса) и ОСТАНОВИСЬ до моего подтверждения."
            )
        return (
            f"/init\n\n"
            f"Created new project `{rel}` using template `{draft.template}` "
            f"({tpl}).\n"
            f"Attached references (additionalDirectories): {refs_text}.\n"
            f"Initial brief: {desc}\n\n"
            "Inspect the references and propose a concise project initialization briefing "
            "(stack, domain boundaries, docs plan, and 1–2 clarifying questions), then STOP and "
            "wait for my confirmation before creating or editing files."
        )
    if is_ru:
        return (
            f"Запущен бланк-инкубатор нового проекта (без создания папки на диске).\n"
            f"Планируемая группа: `{grp_lbl}` · "
            f"ориентир по шаблону: `{draft.template}` ({tpl}).\n"
            f"Подключённые референсы (additionalDirectories): {refs_text}.\n"
            f"Идея / ТЗ: {desc}\n\n"
            "Помоги проработать идею в режиме архитектора: изучи референсы, предложи 2–3 варианта "
            "названия (kebab-case slug), прагматичный стек, границы доменов и план старта. "
            "Файлы и папки пока не создавай до моего подтверждения."
        )
    return (
        f"Started new project incubator session (no directory created on disk).\n"
        f"Planned group: `{grp_lbl}` · target template: `{draft.template}` ({tpl}).\n"
        f"Attached references (additionalDirectories): {refs_text}.\n"
        f"Idea / brief: {desc}\n\n"
        "Help design the idea in architect mode: review references, suggest 2–3 kebab-case "
        "slugs, a pragmatic stack, domain boundaries, and a startup plan. Do not create files "
        "or directories until I confirm."
    )
