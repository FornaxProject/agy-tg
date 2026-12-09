"""Interactive Telegram questionnaire UI for Antigravity `ask_question` tool calls."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import structlog

from agy_tg.i18n import t
from agy_tg.render import edit_message_safe, send_topic_message
from agy_tg.tg_kit.markup import CallbackCodec, InlineKeyboardBuilder, escape_html
from agy_tg.ui_menus import LIST_BTN_LIMIT, styled_btn

if TYPE_CHECKING:
    from agy_tg.handlers import BridgeController

log = structlog.get_logger(__name__)

CB_QUESTION = CallbackCodec("q")
_REC_PREFIX_RE = re.compile(r"^\(recommended\)\s*", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class QuestionItem:
    """Single multiple-choice question emitted by `ask_question`."""

    question: str
    options: tuple[str, ...]
    is_multi_select: bool = False


@dataclass(slots=True)
class QuestionSession:
    """In-flight interactive questionnaire state for one chat/topic."""

    items: tuple[QuestionItem, ...]
    index: int = 0
    answers: dict[int, list[str]] = field(default_factory=dict)
    selected: dict[int, set[int]] = field(default_factory=dict)
    awaiting_custom: bool = False
    message_id: int | None = None
    locale: str = "en"


def parse_questions_from_args(args: Any) -> list[QuestionItem]:
    """Parse structured `ask_question` arguments into typed QuestionItem entries."""
    raw_q = args.get("questions") if isinstance(args, dict) else None
    if isinstance(raw_q, str):
        try:
            raw_q = json.loads(raw_q)
        except json.JSONDecodeError:
            return []
    if not isinstance(raw_q, list):
        return []
    out: list[QuestionItem] = []
    for entry in raw_q:
        if not isinstance(entry, dict):
            continue
        q_text = str(entry.get("question") or "").strip()
        raw_opts = entry.get("options")
        if not q_text or not isinstance(raw_opts, list):
            continue
        opts = tuple(str(o).strip() for o in raw_opts if str(o).strip())
        if opts:
            out.append(QuestionItem(q_text, opts, bool(entry.get("is_multi_select", False))))
    return out


def split_recommended(option: str) -> tuple[str, bool]:
    """Strip '(Recommended)' prefix and return (clean_label, is_recommended)."""
    cleaned = _REC_PREFIX_RE.sub("", option).strip()
    return (cleaned or option, cleaned != option)


def render_question_screen(
    qs: QuestionSession, *, locale: str | None = None
) -> tuple[str, dict[str, Any]]:
    """Build formatted Telegram card and inline keyboard for the current question."""
    loc = locale or qs.locale
    item = qs.items[qs.index]
    total = len(qs.items)
    header = (
        t("questions.header_multi", locale=loc, cur=qs.index + 1, total=total)
        if total > 1
        else t("questions.header_single", locale=loc)
    )
    lines = [header, "", f"<b>{escape_html(item.question)}</b>", ""]
    picked = qs.selected.get(qs.index, set())

    for idx, raw_opt in enumerate(item.options):
        label, is_rec = split_recommended(raw_opt)
        star = " ⭐" if is_rec else ""
        if item.is_multi_select:
            mark = "☑️" if idx in picked else "⬜"
            lines.append(f"{mark} <b>{idx + 1}.</b> {escape_html(label)}{star}")
        else:
            lines.append(f"<b>{idx + 1}.</b> {escape_html(label)}{star}")

    hint = t(
        "questions.hint_multi" if item.is_multi_select else "questions.hint_single", locale=loc
    )
    lines.extend(["", f"<i>{hint}</i>"])

    kb = InlineKeyboardBuilder()
    for idx, raw_opt in enumerate(item.options):
        label, is_rec = split_recommended(raw_opt)
        if item.is_multi_select:
            mark = "☑️" if idx in picked else "⬜"
            cb = CB_QUESTION.encode("tog", qs.index, idx)
            kb.row(styled_btn(f"{mark} {idx + 1}. {label}", cb, limit=LIST_BTN_LIMIT))
        else:
            prefix = "⭐ " if is_rec else ""
            cb = CB_QUESTION.encode("pick", qs.index, idx)
            style = "primary" if is_rec else None
            kb.row(styled_btn(f"{prefix}{idx + 1}. {label}", cb, style=style, limit=LIST_BTN_LIMIT))

    footer_row: list[dict[str, str]] = []
    if item.is_multi_select:
        done_lbl = t(
            "questions.btn_next" if qs.index + 1 < total else "questions.btn_submit", locale=loc
        )
        footer_row.append(
            styled_btn(done_lbl, CB_QUESTION.encode("next", qs.index), style="primary")
        )
    footer_row.append(
        styled_btn(t("questions.btn_custom", locale=loc), CB_QUESTION.encode("other", qs.index))
    )
    kb.row(*footer_row)
    if qs.index > 0:
        kb.row(styled_btn(t("menu.back", locale=loc), CB_QUESTION.encode("back", qs.index - 1)))
    return "\n".join(lines), kb.build()


def render_question_summary(qs: QuestionSession, *, locale: str | None = None) -> str:
    """Build compact read-only HTML summary replacing the interactive card once answered."""
    loc = locale or qs.locale
    lines = [t("questions.sent_title", locale=loc), ""]
    for idx, item in enumerate(qs.items):
        ans = ", ".join(qs.answers.get(idx, [])) or "—"
        lines.append(f"<b>{idx + 1}. {escape_html(item.question)}</b>\n→ {escape_html(ans)}")
    return "\n".join(lines)


def format_answers_for_agent(qs: QuestionSession, *, locale: str | None = None) -> str:
    """Serialize owner answers into a clear structured prompt for Antigravity."""
    loc = locale or qs.locale
    lines = [t("questions.prompt_header", locale=loc)]
    for idx, item in enumerate(qs.items):
        ans = "; ".join(qs.answers.get(idx, [])) or t("questions.no_answer", locale=loc)
        lines.append(f"{idx + 1}. {item.question} — {ans}")
    return "\n".join(lines)


async def _redraw_question(
    ctrl: BridgeController, chat_id: int, thread_id: int, qs: QuestionSession
) -> None:
    body, kb = render_question_screen(qs)
    if qs.message_id is not None:
        await edit_message_safe(ctrl.tg, chat_id, qs.message_id, body, reply_markup=kb)
    else:
        qs.message_id = await send_topic_message(
            ctrl.tg, chat_id, body, thread_id=thread_id, reply_markup=kb
        )


async def _advance_or_finish(
    ctrl: BridgeController,
    chat_id: int,
    thread_id: int,
    qs: QuestionSession,
    *,
    user_id: int | None = None,
) -> None:
    if qs.index + 1 < len(qs.items):
        qs.index += 1
        qs.awaiting_custom = False
        await _redraw_question(ctrl, chat_id, thread_id, qs)
        return

    ctrl.active_questions.pop((chat_id, thread_id), None)
    summary = render_question_summary(qs)
    if qs.message_id is not None:
        await edit_message_safe(ctrl.tg, chat_id, qs.message_id, summary, reply_markup=None)
    log.info("question_answered", chat_id=chat_id, thread_id=thread_id, count=len(qs.items))
    await ctrl.submit_prompt(chat_id, thread_id, format_answers_for_agent(qs), [], user_id=user_id)


async def handle_question_callback(
    ctrl: BridgeController,
    cb_id: str,
    chat_id: int,
    thread_id: int,
    msg_id: int | None,
    parts: tuple[str, ...],
    *,
    actor_uid: int | None = None,
) -> None:
    """Process inline button presses for an active `ask_question` card."""
    loc = ctrl.locale_for(actor_uid)
    qs = ctrl.active_questions.get((chat_id, thread_id))
    if qs is None:
        await ctrl.tg.answer_callback_query(cb_id, text=t("questions.toast_finished", locale=loc))
        return
    qs.locale = loc
    if msg_id is not None:
        qs.message_id = msg_id
    action = parts[0] if parts else ""
    q_idx = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else qs.index

    if action == "back" and 0 <= q_idx < len(qs.items):
        qs.index, qs.awaiting_custom = q_idx, False
        await _redraw_question(ctrl, chat_id, thread_id, qs)
        await ctrl.tg.answer_callback_query(cb_id)
        return
    if q_idx != qs.index:
        await ctrl.tg.answer_callback_query(
            cb_id, text=t("questions.toast_step_passed", locale=loc)
        )
        return
    item = qs.items[qs.index]

    if action in ("pick", "tog") and len(parts) > 2 and parts[2].isdigit():
        opt_idx = int(parts[2])
        if 0 <= opt_idx < len(item.options):
            if action == "pick":
                clean, _ = split_recommended(item.options[opt_idx])
                qs.answers[qs.index] = [clean]
                await ctrl.tg.answer_callback_query(
                    cb_id, text=t("questions.toast_selected", locale=loc, label=clean[:40])
                )
                await _advance_or_finish(ctrl, chat_id, thread_id, qs, user_id=actor_uid)
            else:
                picked = qs.selected.setdefault(qs.index, set())
                picked.remove(opt_idx) if opt_idx in picked else picked.add(opt_idx)
                await _redraw_question(ctrl, chat_id, thread_id, qs)
                await ctrl.tg.answer_callback_query(cb_id)
            return

    if action == "next":
        chosen_indices = sorted(qs.selected.get(qs.index, set()))
        if not chosen_indices:
            await ctrl.tg.answer_callback_query(
                cb_id, text=t("questions.toast_select_one", locale=loc)
            )
            return
        qs.answers[qs.index] = [split_recommended(item.options[i])[0] for i in chosen_indices]
        await ctrl.tg.answer_callback_query(cb_id, text=t("questions.toast_accepted", locale=loc))
        await _advance_or_finish(ctrl, chat_id, thread_id, qs, user_id=actor_uid)
        return

    if action == "other":
        qs.awaiting_custom = True
        await ctrl.tg.answer_callback_query(cb_id)
        hint_txt = t("questions.custom_prompt_hint", locale=loc)
        await send_topic_message(
            ctrl.tg,
            chat_id,
            f"{t('questions.custom_prompt_title', locale=loc, num=qs.index + 1)}\n"
            f"<i>{escape_html(item.question)}</i>\n\n{hint_txt}",
            thread_id=thread_id,
        )
        return
    await ctrl.tg.answer_callback_query(cb_id)


async def dispatch_question_custom_input(
    ctrl: BridgeController,
    chat_id: int,
    thread_id: int,
    text: str,
    *,
    user_id: int | None = None,
) -> bool:
    """Capture a custom text reply when the user tapped custom answer."""
    qs = ctrl.active_questions.get((chat_id, thread_id))
    if qs is None or not qs.awaiting_custom:
        return False
    if user_id is not None:
        qs.locale = ctrl.locale_for(user_id)
    qs.answers[qs.index] = [text.strip()]
    qs.awaiting_custom = False
    await _advance_or_finish(ctrl, chat_id, thread_id, qs, user_id=user_id)
    return True
