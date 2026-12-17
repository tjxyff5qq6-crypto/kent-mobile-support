import asyncio
import html
import logging

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, InputMediaDocument,
    InputMediaPhoto, InputMediaVideo, Message,
)

from config import load_settings
from database.connection import get_pool
from keyboards.main import CATEGORIES, main_menu
from handlers.staff import _ticket_keyboard
from handlers.media_groups import album_collector, send_attachments
from handlers.text_format import format_html_links

router = Router()
logger = logging.getLogger(__name__)
_attachment_locks: dict[int, asyncio.Lock] = {}


async def _edit_user_callback_message(callback: CallbackQuery, *args, **kwargs) -> None:
    if callback.message is None:
        return
    try:
        await callback.message.edit_text(*args, **kwargs)
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            raise

CATEGORY_GUIDANCE = {
    "support": {
        "intro": "Опишите техническую проблему: когда она появилась, что именно происходит и повторяется ли ошибка.",
        "subject": "Например: «Не удаётся войти в игру».",
        "description": "Укажите последовательность действий и текст ошибки. Не отправляйте пароли или коды.",
    },
    "complaint": {
        "intro": "Расскажите, на что или на кого вы хотите пожаловаться. Укажите факты и обстоятельства спокойно и подробно.",
        "subject": "Например: «Жалоба на поведение игрока».",
        "description": "Опишите ситуацию, примерное время и участников. При необходимости приложите подтверждающие материалы.",
    },
    "question": {
        "intro": "Сформулируйте вопрос так, чтобы команда поддержки могла дать точный ответ.",
        "subject": "Например: «Как восстановить доступ к аккаунту?».",
        "description": "Опишите, что именно хотите узнать, и добавьте контекст, который поможет разобраться.",
    },
    "idea": {
        "intro": "Поделитесь предложением по улучшению KENT MOBILE.",
        "subject": "Например: «Идея для нового игрового события».",
        "description": "Расскажите, как должна работать идея и какую пользу она принесёт игрокам.",
    },
    "cooperation": {
        "intro": "Расскажите о предложении по сотрудничеству и укажите удобный способ связи, если хотите получить ответ.",
        "subject": "Например: «Предложение о партнёрстве».",
        "description": "Кратко опишите проект, формат сотрудничества и ожидаемый результат. Не указывайте личные секреты.",
    },
}

OPEN_STATUSES = ("new", "in_progress", "waiting")


class TicketForm(StatesGroup):
    waiting_for_nick = State()
    waiting_for_subject = State()
    waiting_for_description = State()
    waiting_for_attachments = State()
    waiting_for_confirmation = State()


def _cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✖️ Отменить", callback_data="ticket:cancel")]
    ])


def _confirm_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Отправить обращение", callback_data="ticket:submit")],
        [InlineKeyboardButton(text="✖️ Отменить", callback_data="ticket:cancel")],
    ])


@router.callback_query(F.data.startswith("category:"))
async def begin_ticket(callback: CallbackQuery, state: FSMContext) -> None:
    key = (callback.data or "").split(":", 1)[1]
    category = CATEGORIES.get(key)
    if not category:
        await callback.answer("Неизвестная категория", show_alert=True)
        return

    pool = get_pool()
    intake_paused = await pool.fetchval(
        "SELECT value FROM app_settings WHERE key = 'intake_paused'"
    )
    if intake_paused == "true":
        await callback.answer(
            "Приём новых обращений временно приостановлен. Попробуйте позже.",
            show_alert=True,
        )
        return
    restriction = await pool.fetchrow(
        """SELECT is_blacklisted, blocked_until, reason
           FROM user_restrictions
           WHERE user_id = $1
             AND (is_blacklisted = TRUE OR blocked_until > NOW())""",
        callback.from_user.id,
    )
    if restriction:
        reason = restriction["reason"] or "обратитесь к администрации"
        await callback.answer(
            f"Создание обращений недоступно. Причина: {reason}",
            show_alert=True,
        )
        return

    await callback.answer()
    await state.clear()
    await state.update_data(category_key=key, category=category)
    await state.set_state(TicketForm.waiting_for_nick)

    pool = get_pool()
    nick = await pool.fetchval(
        "SELECT game_nick FROM users WHERE telegram_id = $1",
        callback.from_user.id,
    )

    if callback.message:
        await _edit_user_callback_message(callback,
            f"📨 <b>Новое обращение: {html.escape(category)}</b>\n\n"
            f"{html.escape(CATEGORY_GUIDANCE.get(key, {}).get('intro', 'Опишите ваш вопрос подробно.'))}\n\n"
            "Это автоматизированная система поддержки, а не живой сотрудник. "
            "Не отправляйте пароли, коды подтверждения и другие секреты.\n\n"
            "Перед отправкой вы сможете проверить обращение. Незавершённые обращения не отправляются.\n\n"
            + (f"Сейчас в профиле указан ник: <b>{html.escape(nick)}</b>. "
               "Отправьте новый ник, если хотите его изменить, или нажмите «Продолжить»."
               if nick else "Для начала укажите свой игровой ник."),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="Продолжить", callback_data="ticket:continue")],
                [InlineKeyboardButton(text="Отменить", callback_data="ticket:cancel")],
            ]),
        )


@router.callback_query(F.data == "ticket:continue")
async def continue_ticket(callback: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    if not data.get("category"):
        await callback.answer("Начните создание обращения заново.", show_alert=True)
        return
    await callback.answer()
    pool = get_pool()
    nick = await pool.fetchval(
        "SELECT game_nick FROM users WHERE telegram_id = $1",
        callback.from_user.id,
    )
    if callback.message:
        if nick:
            await state.update_data(game_nick=nick)
            await state.set_state(TicketForm.waiting_for_subject)
            subject_hint = CATEGORY_GUIDANCE.get(data.get("category_key"), {}).get("subject", "")
            await _edit_user_callback_message(callback,
                f"Игровой ник: <b>{html.escape(nick)}</b>\n\n"
                + (f"{subject_hint}\n" if subject_hint else "")
                + "Введите тему обращения (от 5 до 100 символов).",
                reply_markup=_cancel_keyboard(),
            )
        else:
            await state.set_state(TicketForm.waiting_for_nick)
            await _edit_user_callback_message(callback,
                "Введите свой игровой ник (от 2 до 40 символов).",
                reply_markup=_cancel_keyboard(),
            )


@router.message(TicketForm.waiting_for_nick)
async def receive_nick(message: Message, state: FSMContext) -> None:
    nick = (message.text or "").strip()
    if not 2 <= len(nick) <= 40:
        await message.answer("Ник должен содержать от 2 до 40 символов. Попробуйте ещё раз.")
        return
    if any(ord(ch) < 32 for ch in nick):
        await message.answer("В нике есть недопустимые символы. Попробуйте ещё раз.")
        return

    pool = get_pool()
    await pool.execute(
        "UPDATE users SET game_nick = $1, updated_at = NOW() WHERE telegram_id = $2",
        nick, message.from_user.id,
    )
    await state.update_data(game_nick=nick)
    await state.set_state(TicketForm.waiting_for_subject)
    data = await state.get_data()
    subject_hint = CATEGORY_GUIDANCE.get(data.get("category_key"), {}).get("subject", "")
    await message.answer(
        f"Ник сохранён: <b>{html.escape(nick)}</b>\n\n"
        + (f"{subject_hint}\n" if subject_hint else "")
        + "Введите тему обращения (от 5 до 100 символов).",
        reply_markup=_cancel_keyboard(),
    )


@router.message(TicketForm.waiting_for_subject)
async def receive_subject(message: Message, state: FSMContext) -> None:
    subject = (message.text or "").strip()
    if not 5 <= len(subject) <= 100:
        await message.answer("Тема должна содержать от 5 до 100 символов. Попробуйте ещё раз.")
        return
    await state.update_data(subject=subject)
    await state.set_state(TicketForm.waiting_for_description)
    data = await state.get_data()
    guidance = CATEGORY_GUIDANCE.get(data.get("category_key"), {})
    await message.answer(
        f"{guidance.get('description', 'Опишите ситуацию подробно.')}\n\n"
        "Подробное описание (от 20 до 4000 символов):",
        reply_markup=_cancel_keyboard(),
    )


@router.message(TicketForm.waiting_for_description)
async def receive_description(message: Message, state: FSMContext) -> None:
    description = (message.text or "").strip()
    if not 20 <= len(description) <= 4000:
        await message.answer("Описание должно содержать от 20 до 4000 символов. Попробуйте ещё раз.")
        return
    await state.update_data(description=description, attachments=[])
    await state.set_state(TicketForm.waiting_for_attachments)
    await message.answer(
        "📎 Можно прикрепить до 3 фото, видео или документов (документы до 10 МБ, видео до 50 МБ). "
        "Отправляйте файлы по одному. Когда закончите, нажмите «Готово»."
        "\nЕсли вложения не нужны, тоже нажмите «Готово».",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="Готово", callback_data="ticket:attachments_done")],
            [InlineKeyboardButton(text="✖️ Отменить", callback_data="ticket:cancel")],
        ]),
    )


@router.message(TicketForm.waiting_for_attachments)
async def receive_ticket_attachment(message: Message, state: FSMContext) -> None:
    if message.media_group_id:
        await album_collector.add(
            message, lambda album: _process_ticket_attachments(album, state)
        )
        return
    await _process_ticket_attachments([message], state)


async def _process_ticket_attachments(messages: list[Message], state: FSMContext) -> None:
    message = messages[0]
    new_attachments = []
    for item in messages:
        file_id, file_type = _message_attachment(item)
        if not file_id:
            continue
        if item.document and item.document.file_size and item.document.file_size > 10 * 1024 * 1024:
            await message.answer("Документ больше 10 МБ. Отправьте файл меньшего размера.")
            return
        if item.video and item.video.file_size and item.video.file_size > 50 * 1024 * 1024:
            await message.answer("Видео больше 50 МБ. Отправьте файл меньшего размера.")
            return
        new_attachments.append({"file_id": file_id, "file_type": file_type})

    if not new_attachments:
        await message.answer("Отправьте фото, видео или документ либо нажмите «Готово».")
        return

    # Process every item in a Telegram album together, then update one confirmation message.
    lock = _attachment_locks.setdefault(message.from_user.id, asyncio.Lock())
    async with lock:
        data = await state.get_data()
        attachments = list(data.get("attachments", []))
        if len(attachments) + len(new_attachments) > 3:
            await message.answer("Можно прикрепить не более 3 файлов. Удалите лишние и нажмите «Готово».")
            return

        attachments.extend(new_attachments)
        await state.update_data(attachments=attachments)
        confirmation_text = (
            f"✅ Вложений добавлено: {len(attachments)}/3. "
            "Отправьте ещё файлы или нажмите «Готово»."
        )
        keyboard = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="Готово", callback_data="ticket:attachments_done")],
            [InlineKeyboardButton(text="✖️ Отменить", callback_data="ticket:cancel")],
        ])

        confirmation_id = data.get("attachments_confirmation_message_id")
        if confirmation_id:
            try:
                await message.bot.edit_message_text(
                    chat_id=message.chat.id,
                    message_id=confirmation_id,
                    text=confirmation_text,
                    reply_markup=keyboard,
                )
            except Exception:
                sent = await message.answer(confirmation_text, reply_markup=keyboard)
                await state.update_data(attachments_confirmation_message_id=sent.message_id)
        else:
            sent = await message.answer(confirmation_text, reply_markup=keyboard)
            await state.update_data(attachments_confirmation_message_id=sent.message_id)


@router.callback_query(F.data == "ticket:attachments_done")
async def finish_ticket_attachments(callback: CallbackQuery, state: FSMContext) -> None:
    if await state.get_state() != TicketForm.waiting_for_attachments.state:
        await callback.answer("Этап вложений уже завершён. Начните обращение заново.", show_alert=True)
        return
    await album_collector.flush_chat(callback.from_user.id)
    data = await state.get_data()
    required = ("category", "game_nick", "subject", "description")
    if not all(data.get(key) for key in required):
        await callback.answer("Черновик не найден. Начните обращение заново.", show_alert=True)
        await state.clear()
        return
    await callback.answer()
    await state.set_state(TicketForm.waiting_for_confirmation)
    count = len(data.get("attachments", []))
    if callback.message:
        await callback.message.answer(
            "🔎 <b>Проверьте обращение</b>\n\n"
            f"Категория: <b>{html.escape(data['category'])}</b>\n"
            f"Игровой ник: <b>{html.escape(data['game_nick'])}</b>\n"
            f"Тема: <b>{html.escape(data['subject'])}</b>\n\n"
            f"Описание:\n{format_html_links(data['description'])}\n\n"
            f"Вложений: <b>{count}</b>",
            reply_markup=_confirm_keyboard(),
        )

@router.callback_query(F.data == "ticket:submit")
async def submit_ticket(callback: CallbackQuery, state: FSMContext) -> None:
    if await state.get_state() != TicketForm.waiting_for_confirmation.state:
        await callback.answer("Сначала завершите оформление обращения.", show_alert=True)
        return
    data = await state.get_data()
    required = ("category", "game_nick", "subject", "description")
    if not all(data.get(key) for key in required):
        await callback.answer("Черновик не найден. Начните обращение заново.", show_alert=True)
        await state.clear()
        return

    await callback.answer()
    user_id = callback.from_user.id
    pool = get_pool()

    try:
        async with pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute("SELECT pg_advisory_xact_lock($1)", user_id)

                intake_paused = await conn.fetchval(
                    "SELECT value FROM app_settings WHERE key = 'intake_paused'"
                )
                if intake_paused == "true":
                    raise ValueError("Приём новых обращений временно приостановлен. Попробуйте позже.")

                restriction = await conn.fetchrow(
                    """SELECT is_blacklisted, blocked_until, reason
                       FROM user_restrictions
                       WHERE user_id = $1
                         AND (is_blacklisted = TRUE OR blocked_until > NOW())""",
                    user_id,
                )
                if restriction:
                    reason = restriction["reason"] or "обратитесь к администрации"
                    raise ValueError(f"Создание обращений недоступно. Причина: {reason}")

                open_count = await conn.fetchval(
                    "SELECT COUNT(*) FROM tickets WHERE user_id = $1 AND status = ANY($2::text[])",
                    user_id, list(OPEN_STATUSES),
                )
                if open_count >= 3:
                    raise ValueError("У вас уже есть 3 незакрытых обращения. Дождитесь решения по одному из них.")

                last_created = await conn.fetchval(
                    "SELECT created_at FROM tickets WHERE user_id = $1 ORDER BY created_at DESC LIMIT 1",
                    user_id,
                )
                if last_created is not None:
                    seconds = await conn.fetchval(
                        "SELECT EXTRACT(EPOCH FROM (NOW() - $1::timestamptz))",
                        last_created,
                    )
                    if seconds < 120:
                        raise ValueError("Новое обращение можно создать не чаще одного раза в 2 минуты.")

                duplicate = await conn.fetchval(
                    """SELECT id FROM tickets
                       WHERE user_id = $1
                         AND category = $2
                         AND LOWER(BTRIM(subject)) = LOWER(BTRIM($3))
                         AND LOWER(BTRIM(description)) = LOWER(BTRIM($4))
                         AND created_at > NOW() - INTERVAL '24 hours'
                       ORDER BY created_at DESC LIMIT 1""",
                    user_id, data["category"], data["subject"], data["description"],
                )
                if duplicate:
                    raise ValueError(f"Похожее обращение уже существует: #{duplicate}.")

                ticket_id = await conn.fetchval(
                    """INSERT INTO tickets (user_id, category, subject, description, status)
                       VALUES ($1, $2, $3, $4, 'new') RETURNING id""",
                    user_id, data["category"], data["subject"], data["description"],
                )
                await conn.execute(
                    """INSERT INTO ticket_status_history
                       (ticket_id, old_status, new_status, changed_by)
                       VALUES ($1, NULL, 'new', $2)""",
                    ticket_id, user_id,
                )
                await conn.execute(
                    """INSERT INTO ticket_messages
                       (ticket_id, sender_id, sender_role, body)
                       VALUES ($1, $2, 'user', $3)""",
                    ticket_id, user_id, data["description"],
                )

                # Keep every initial attachment in the conversation history.
                for attachment in data.get("attachments", []):
                    await conn.execute(
                        """INSERT INTO ticket_messages
                           (ticket_id, sender_id, sender_role, body, telegram_file_id, file_type)
                           VALUES ($1, $2, 'user', $3, $4, $5)""",
                        ticket_id,
                        user_id,
                        "Вложение к обращению",
                        attachment["file_id"],
                        attachment["file_type"],
                    )

        settings = load_settings()
        staff_notified = False
        attachments_forwarded = True
        staff_message = None
        try:
            nick = html.escape(data["game_nick"])
            card_text = (
                f"📨 <b>Новое обращение #{ticket_id}</b>\n\n"
                f"Категория: <b>{html.escape(data['category'])}</b>\n"
                f"Пользователь: <code>{user_id}</code>\n"
                f"Игровой ник: <b>{nick}</b>\n"
                f"Тема: <b>{html.escape(data['subject'])}</b>\n\n"
                f"{format_html_links(data['description'])}\n\n"
                "Статус: <b>Новое</b>\nОтветственный: не назначен"
            )
            staff_message = await callback.bot.send_message(
                settings.staff_channel_id,
                card_text,
                reply_markup=_ticket_keyboard(ticket_id, "new", None),
            )
            await pool.execute(
                "UPDATE tickets SET staff_chat_id = $1, staff_message_id = $2 WHERE id = $3",
                settings.staff_channel_id, staff_message.message_id, ticket_id,
            )
            staff_notified = True
        except Exception:
            logger.exception("Could not send staff card for ticket #%s", ticket_id)

        attachments = data.get("attachments", [])
        if attachments:
            for file_type in ("photo", "video", "document"):
                group = [item for item in attachments if item["file_type"] == file_type]
                if not group:
                    continue
                try:
                    caption = f"📎 Вложения к обращению #{ticket_id}"
                    if len(group) == 1:
                        if file_type == "photo":
                            await callback.bot.send_photo(settings.staff_channel_id, group[0]["file_id"], caption=caption)
                        elif file_type == "video":
                            await callback.bot.send_video(settings.staff_channel_id, group[0]["file_id"], caption=caption)
                        else:
                            await callback.bot.send_document(settings.staff_channel_id, group[0]["file_id"], caption=caption)
                    elif file_type == "photo":
                        media = [
                            InputMediaPhoto(media=item["file_id"], caption=caption if index == 0 else None)
                            for index, item in enumerate(group)
                        ]
                        await callback.bot.send_media_group(settings.staff_channel_id, media=media)
                    elif file_type == "video":
                        media = [
                            InputMediaVideo(media=item["file_id"], caption=caption if index == 0 else None)
                            for index, item in enumerate(group)
                        ]
                        await callback.bot.send_media_group(settings.staff_channel_id, media=media)
                    else:
                        media = [
                            InputMediaDocument(media=item["file_id"], caption=caption if index == 0 else None)
                            for index, item in enumerate(group)
                        ]
                        await callback.bot.send_media_group(settings.staff_channel_id, media=media)
                except Exception:
                    attachments_forwarded = False
                    logger.exception("Could not forward %s attachments for ticket #%s", file_type, ticket_id)

        await state.clear()
        if callback.message:
            notice = f"✅ Обращение <b>#{ticket_id}</b> сохранено."
            notice += "\nСотрудники уведомлены." if staff_notified else (
                "\n⚠️ Обращение сохранено, но уведомление в служебный канал не доставлено."
            )
            if staff_notified and attachments and not attachments_forwarded:
                notice += "\n⚠️ Не все вложения удалось переслать сотрудникам."
            await _edit_user_callback_message(
                callback,
                notice,
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="📂 Мои обращения", callback_data="my_tickets")],
                    [InlineKeyboardButton(text="⬅️ Главное меню", callback_data="main_menu")],
                ]),
            )
    except ValueError as exc:
        if callback.message:
            await _edit_user_callback_message(
                callback,
                f"⚠️ {html.escape(str(exc))}",
                reply_markup=main_menu(),
            )
    except Exception:
        logger.exception("Could not create ticket for user %s", user_id)
        if callback.message:
            await _edit_user_callback_message(
                callback,
                "⚠️ Не удалось сохранить обращение. Попробуйте позже.",
                reply_markup=main_menu(),
            )


@router.callback_query(F.data == "ticket:cancel")
async def cancel_ticket(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.answer("Создание обращения отменено.")
    if callback.message:
        await _edit_user_callback_message(
            callback,
            "Создание обращения отменено. Вы можете начать заново из главного меню.",
            reply_markup=main_menu(),
        )


@router.message(
    StateFilter(
        TicketForm.waiting_for_nick,
        TicketForm.waiting_for_subject,
        TicketForm.waiting_for_description,
        TicketForm.waiting_for_attachments,
        TicketForm.waiting_for_confirmation,
    ),
    Command("cancel"),
)
async def cancel_ticket_command(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(
        "Черновик обращения отменён. Вы можете начать заново из главного меню.",
        reply_markup=main_menu(),
    )


class TicketReply(StatesGroup):
    waiting_for_text = State()


class TicketRatingComment(StatesGroup):
    waiting_for_comment = State()


def _message_attachment(message: Message):
    if message.photo:
        return message.photo[-1].file_id, "photo"
    if message.video:
        return message.video.file_id, "video"
    if message.document:
        return message.document.file_id, "document"
    return None, None


USER_STATUS_LABELS = {
    "new": "Новая",
    "in_progress": "На рассмотрении",
    "waiting": "Ожидает вашего ответа",
    "resolved": "Решена",
    "rejected": "Отклонена",
    "closed": "Закрыта",
}


def _my_ticket_keyboard(
    ticket_id: int,
    status: str,
    attachments: list[tuple[int, str]] | None = None,
) -> InlineKeyboardMarkup:
    rows = []
    if attachments:
        for message_id, file_type in attachments:
            label = {"photo": "📷 Открыть фото", "video": "🎬 Открыть видео", "document": "📎 Открыть документ"}.get(file_type, "📎 Открыть вложение")
            rows.append([InlineKeyboardButton(
                text=label,
                callback_data=f"myticket:file:{ticket_id}:{message_id}",
            )])
    if status in OPEN_STATUSES:
        rows.append([InlineKeyboardButton(
            text="✉️ Написать сообщение",
            callback_data=f"myticket:reply:{ticket_id}",
        )])
    rows.append([InlineKeyboardButton(text="⬅️ К списку обращений", callback_data="my_tickets")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data == "my_tickets")
async def my_tickets_handler(callback: CallbackQuery) -> None:
    await callback.answer()
    pool = get_pool()
    rows = await pool.fetch(
        """SELECT id, category, subject, status, created_at, updated_at
           FROM tickets WHERE user_id = $1
           ORDER BY created_at DESC LIMIT 20""",
        callback.from_user.id,
    )
    if not callback.message:
        return
    if not rows:
        await _edit_user_callback_message(
            callback,
            "📂 <b>Мои обращения</b>\n\nУ вас пока нет обращений.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="⬅️ Главное меню", callback_data="main_menu")]
            ]),
        )
        return

    buttons = []
    for row in rows:
        status = USER_STATUS_LABELS.get(row["status"], row["status"])
        subject = row["subject"]
        if len(subject) > 32:
            subject = subject[:29] + "..."
        buttons.append([InlineKeyboardButton(
            text=f"#{row['id']} · {status} · {subject}",
            callback_data=f"myticket:view:{row['id']}",
        )])
    buttons.append([InlineKeyboardButton(text="⬅️ Главное меню", callback_data="main_menu")])
    await _edit_user_callback_message(
        callback,
        f"📂 <b>Мои обращения</b>\n\nВсего: {len(rows)}"
        + ("\nПоказаны последние 20 обращений." if len(rows) == 20 else "")
        + "\n\nВыберите обращение, чтобы посмотреть переписку и статус:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )


@router.callback_query(F.data.startswith("myticket:view:"))
async def my_ticket_view(callback: CallbackQuery) -> None:
    await callback.answer()
    try:
        ticket_id = int((callback.data or "").split(":")[2])
    except (ValueError, IndexError):
        if callback.message:
            await _edit_user_callback_message(callback, "Некорректный номер обращения.")
        return

    pool = get_pool()
    ticket = await pool.fetchrow(
        """SELECT id, category, subject, description, status, created_at, updated_at
           FROM tickets WHERE id = $1 AND user_id = $2""",
        ticket_id, callback.from_user.id,
    )
    if ticket is None:
        if callback.message:
            await _edit_user_callback_message(
                callback,
                "Обращение не найдено.",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="⬅️ К списку обращений", callback_data="my_tickets")]
                ]),
            )
        return

    messages = await pool.fetch(
        """SELECT id, sender_role, body, telegram_file_id, file_type, created_at
           FROM ticket_messages WHERE ticket_id = $1
           ORDER BY created_at DESC LIMIT 15""",
        ticket_id,
    )
    messages = list(reversed(messages))
    status_rows = await pool.fetch(
        """SELECT old_status, new_status, changed_by, created_at
           FROM ticket_status_history
           WHERE ticket_id = $1
           ORDER BY created_at DESC LIMIT 10""",
        ticket_id,
    )
    status_lines = []
    for item in reversed(status_rows):
        old_label = USER_STATUS_LABELS.get(item["old_status"], item["old_status"] or "Создано")
        new_label = USER_STATUS_LABELS.get(item["new_status"], item["new_status"])
        actor = "Вы" if item["changed_by"] == callback.from_user.id else "Поддержка"
        stamp = item["created_at"].strftime("%d.%m %H:%M")
        status_lines.append(f"• {stamp} · {old_label} → {new_label} · {actor}")
    status_history_text = "\n".join(status_lines) or "Пока нет записей."
    status = USER_STATUS_LABELS.get(ticket["status"], ticket["status"])
    text = (
        f"📨 <b>Обращение #{ticket['id']}</b>\n\n"
        f"Категория: <b>{html.escape(ticket['category'])}</b>\n"
        f"Тема: <b>{html.escape(ticket['subject'])}</b>\n"
        f"Статус: <b>{html.escape(status)}</b>\n"
        f"Создано: {ticket['created_at'].strftime('%d.%m.%Y %H:%M')}\n\n"
        "<b>История статусов:</b>\n"
        f"{status_history_text}\n\n"
        "<b>Переписка:</b>\n"
    )
    if messages:
        entries = []
        for item in messages:
            role = "Вы" if item["sender_role"] == "user" else "Поддержка KENT MOBILE"
            raw_body = (item["body"] or "").strip()
            # Keep the history screen within Telegram's 4096-character limit.
            # The full text remains available in the original chat messages.
            shortened = len(raw_body) > 350
            body = format_html_links(raw_body[:350])
            if shortened:
                body += "…"
            if item["file_type"] == "photo":
                body += "\n📷 Фото"
            elif item["file_type"] == "video":
                body += "\n🎬 Видео"
            elif item["file_type"] == "document":
                body += "\n📎 Документ"
            stamp = item["created_at"].strftime("%d.%m %H:%M")
            entries.append(f"\n<b>{role}</b> · {stamp}\n{body or '[вложение]'}\n")

        # Prefer the newest messages if the combined history is too long.
        selected = []
        remaining = 3500
        for entry in reversed(entries):
            if len(entry) > remaining:
                break
            selected.append(entry)
            remaining -= len(entry)
        selected.reverse()
        if len(selected) < len(entries):
            text += "\nПоказана часть переписки: более ранние сообщения скрыты.\n"
        text += "".join(selected)
    else:
        text += "\nСообщений пока нет."
    if callback.message:
        await _edit_user_callback_message(
            callback,
            text,
            reply_markup=_my_ticket_keyboard(
                ticket_id,
                ticket["status"],
                [
                    (item["id"], item["file_type"])
                    for item in messages
                    if item["telegram_file_id"] and item["file_type"] in ("photo", "video", "document")
                ],
            ),
        )


@router.callback_query(F.data.startswith("myticket:file:"))
async def my_ticket_open_attachment(callback: CallbackQuery) -> None:
    parts = (callback.data or "").split(":")
    if len(parts) != 4:
        await callback.answer("Некорректное вложение.", show_alert=True)
        return
    try:
        ticket_id = int(parts[2])
        message_id = int(parts[3])
    except ValueError:
        await callback.answer("Некорректное вложение.", show_alert=True)
        return

    row = await get_pool().fetchrow(
        """SELECT tm.telegram_file_id, tm.file_type
           FROM ticket_messages tm
           JOIN tickets t ON t.id = tm.ticket_id
           WHERE tm.id = $1 AND tm.ticket_id = $2 AND t.user_id = $3""",
        message_id, ticket_id, callback.from_user.id,
    )
    if row is None or not row["telegram_file_id"]:
        await callback.answer("Вложение не найдено.", show_alert=True)
        return

    if row["file_type"] not in ("photo", "video", "document"):
        await callback.answer("Неподдерживаемый тип вложения.", show_alert=True)
        return

    await callback.answer()
    caption = f"Вложение из обращения #{ticket_id}"
    try:
        if row["file_type"] == "photo":
            await callback.bot.send_photo(callback.from_user.id, row["telegram_file_id"], caption=caption)
        elif row["file_type"] == "video":
            await callback.bot.send_video(callback.from_user.id, row["telegram_file_id"], caption=caption)
        else:
            await callback.bot.send_document(callback.from_user.id, row["telegram_file_id"], caption=caption)
    except Exception:
        logger.exception("Could not resend attachment %s from ticket #%s", message_id, ticket_id)
        try:
            await callback.bot.send_message(callback.from_user.id, "Не удалось открыть вложение. Попробуйте позже.")
        except Exception:
            pass


@router.callback_query(F.data.startswith("myticket:reply:"))
async def my_ticket_begin_reply(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    try:
        ticket_id = int((callback.data or "").split(":")[2])
    except (ValueError, IndexError):
        return
    pool = get_pool()
    ticket = await pool.fetchrow(
        "SELECT status FROM tickets WHERE id = $1 AND user_id = $2",
        ticket_id, callback.from_user.id,
    )
    if ticket is None:
        if callback.message:
            await callback.message.answer("Обращение не найдено.")
        return
    if ticket["status"] not in OPEN_STATUSES:
        if callback.message:
            await callback.message.answer("Это обращение уже закрыто. Отправка сообщений недоступна.")
        return
    await state.clear()
    await state.update_data(reply_ticket_id=ticket_id)
    await state.set_state(TicketReply.waiting_for_text)
    if callback.message:
        await callback.message.answer(
            f"✉️ Отправьте сообщение по обращению <b>#{ticket_id}</b>.\n"
            "Можно отправить текст, фото, видео (до 50 МБ) или документ (до 10 МБ).\n"
            "Не отправляйте пароли, коды подтверждения и другие секреты.\n"
            "Для отмены отправьте /cancel."
        )


@router.message(TicketReply.waiting_for_text, Command("cancel"))
async def cancel_ticket_reply(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("Отправка сообщения отменена.")


@router.message(TicketReply.waiting_for_text)
async def save_ticket_reply(message: Message, state: FSMContext) -> None:
    if message.media_group_id:
        await album_collector.add(
            message, lambda album: _process_ticket_reply(album, state)
        )
        return
    await album_collector.flush_chat(message.chat.id)
    await _process_ticket_reply([message], state)


async def _process_ticket_reply(messages: list[Message], state: FSMContext) -> None:
    message = messages[0]
    body = next(
        ((item.text or item.caption or "").strip() for item in messages
         if (item.text or item.caption or "").strip()),
        "",
    )
    attachments = [
        (item, *_message_attachment(item))
        for item in messages
        if _message_attachment(item)[0]
    ]
    if not body and not attachments:
        await message.answer("Отправьте текст, фото, видео или документ.")
        return
    if len(body) > 4000:
        await message.answer("Текст сообщения не должен превышать 4000 символов.")
        return
    if any(
        (item.document and item.document.file_size and item.document.file_size > 10 * 1024 * 1024)
        or (item.video and item.video.file_size and item.video.file_size > 50 * 1024 * 1024)
        for item, _, _ in attachments
    ):
        await message.answer("Документ больше 10 МБ или видео больше 50 МБ. Отправьте файл меньшего размера.")
        return

    data = await state.get_data()
    ticket_id = data.get("reply_ticket_id")
    if not ticket_id:
        await state.clear()
        await message.answer("Не удалось определить обращение. Откройте его заново.")
        return

    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            ticket = await conn.fetchrow(
                """SELECT status, staff_chat_id, staff_message_id
                   FROM tickets WHERE id = $1 AND user_id = $2 FOR UPDATE""",
                ticket_id, message.from_user.id,
            )
            if ticket is None or ticket["status"] not in OPEN_STATUSES:
                await state.clear()
                await message.answer("Обращение закрыто или не найдено. Сообщение не отправлено.")
                return

            recent_messages = await conn.fetchval(
                "SELECT COUNT(*) FROM ticket_messages WHERE sender_id = $1 AND sender_role = 'user' AND created_at > NOW() - INTERVAL '1 minute'",
                message.from_user.id,
            )
            if recent_messages >= 10:
                await message.answer("⏳ Вы отправляете сообщения слишком часто. Подождите минуту и попробуйте снова.")
                return

            if attachments:
                for index, (item, file_id, file_type) in enumerate(attachments):
                    await conn.execute(
                        """INSERT INTO ticket_messages
                           (ticket_id, sender_id, sender_role, body, telegram_file_id, file_type)
                           VALUES ($1, $2, 'user', $3, $4, $5)""",
                        ticket_id, message.from_user.id,
                        body or None if index == 0 else None, file_id, file_type,
                    )
            else:
                await conn.execute(
                    """INSERT INTO ticket_messages
                       (ticket_id, sender_id, sender_role, body)
                       VALUES ($1, $2, 'user', $3)""",
                    ticket_id, message.from_user.id, body,
                )
            await conn.execute(
                "UPDATE tickets SET updated_at = NOW() WHERE id = $1",
                ticket_id,
            )

    delivered = False
    settings = load_settings()
    target_chat_id = ticket["staff_chat_id"] or settings.staff_channel_id
    if target_chat_id:
        notification_text = (
            f"💬 <b>Новое сообщение по обращению #{ticket_id}</b>\n"
            f"Пользователь: <code>{message.from_user.id}</code>"
            + (f"\n\n{format_html_links(body)}" if body else "")
        )
        try:
            reply_id = ticket["staff_message_id"] if ticket["staff_chat_id"] else None
            if attachments:
                caption = (
                    f"💬 Новое сообщение по обращению #{ticket_id}\n"
                    f"Пользователь: {message.from_user.id}"
                )
                escaped_body = format_html_links(body)
                body_in_caption = bool(body) and len(caption) + 2 + len(escaped_body) <= 1024
                if body_in_caption:
                    caption += f"\n\n{escaped_body}"
                first_media_id, _ = await send_attachments(
                    message.bot, target_chat_id,
                    [item for item, _, _ in attachments], caption, reply_id,
                )
                if body and not body_in_caption:
                    await message.bot.send_message(
                        target_chat_id, escaped_body,
                        reply_to_message_id=first_media_id or reply_id,
                    )
            else:
                await message.bot.send_message(
                    target_chat_id, notification_text,
                    reply_to_message_id=reply_id,
                )
            delivered = True
        except Exception:
            logger.exception("Could not notify staff about user message for ticket #%s", ticket_id)

    await state.clear()
    await message.answer(
        f"✅ Сообщение сохранено в истории обращения #{ticket_id}."
        + (" Сотрудники уведомлены." if delivered else
           "\n⚠️ Сообщение сохранено, но уведомление сотрудникам не доставлено."),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(
                text=f"📨 Открыть обращение #{ticket_id}",
                callback_data=f"myticket:view:{ticket_id}",
            )],
            [InlineKeyboardButton(text="📂 Мои обращения", callback_data="my_tickets")],
        ]),
    )

@router.callback_query(F.data.startswith("ticket:rate:"))
async def rate_ticket(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    parts = (callback.data or "").split(":")
    try:
        ticket_id = int(parts[2])
        rating = int(parts[3])
    except (ValueError, IndexError):
        if callback.message:
            await callback.message.answer("Некорректная оценка.")
        return

    if rating not in range(1, 6):
        if callback.message:
            await callback.message.answer("Оценка должна быть от 1 до 5.")
        return

    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            ticket = await conn.fetchrow(
                """SELECT status, assigned_to
                   FROM tickets WHERE id = $1 AND user_id = $2 FOR UPDATE""",
                ticket_id, callback.from_user.id,
            )
            if ticket is None:
                if callback.message:
                    await callback.message.answer("Обращение не найдено.")
                return
            if ticket["status"] not in ("resolved", "closed"):
                if callback.message:
                    await callback.message.answer("Оценить можно только решённое или закрытое обращение.")
                return

            inserted = await conn.fetchval(
                """INSERT INTO ticket_ratings (ticket_id, user_id, staff_id, rating)
                   VALUES ($1, $2, $3, $4)
                   ON CONFLICT (ticket_id) DO NOTHING
                   RETURNING ticket_id""",
                ticket_id, callback.from_user.id, ticket["assigned_to"], rating,
            )
            if inserted:
                await conn.execute(
                    """INSERT INTO audit_logs (actor_id, action, ticket_id, details)
                       VALUES ($1, 'ticket_rated', $2, jsonb_build_object('rating', $3::integer))""",
                    callback.from_user.id, ticket_id, rating,
                )

    if callback.message:
        if inserted:
            stars = "⭐" * rating
            await state.clear()
            await state.update_data(rating_ticket_id=ticket_id)
            await state.set_state(TicketRatingComment.waiting_for_comment)
            await callback.message.answer(
                f"Спасибо! Ваша оценка обращения #{ticket_id}: {stars} ({rating}/5).\n"
                "Если хотите, оставьте короткий комментарий (до 500 символов).",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="Пропустить", callback_data="ticket:rate_skip")]
                ]),
            )
        else:
            await callback.message.answer("Вы уже оценили это обращение. Спасибо!")


@router.callback_query(F.data == "ticket:rate_skip")
async def skip_rating_comment(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    data = await state.get_data()
    if not data.get("rating_ticket_id"):
        return
    await state.clear()
    if callback.message:
        await callback.message.answer("Спасибо за оценку! Ваш отзыв сохранён.")


@router.message(TicketRatingComment.waiting_for_comment, Command("cancel"))
async def cancel_rating_comment(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("Комментарий пропущен. Спасибо за оценку!")


@router.message(TicketRatingComment.waiting_for_comment)
async def save_rating_comment(message: Message, state: FSMContext) -> None:
    comment = (message.text or "").strip()
    if not 3 <= len(comment) <= 500:
        await message.answer("Комментарий должен содержать от 3 до 500 символов. Или нажмите «Пропустить».")
        return
    data = await state.get_data()
    ticket_id = data.get("rating_ticket_id")
    if not ticket_id:
        await state.clear()
        await message.answer("Не удалось определить обращение. Спасибо за оценку!")
        return
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            updated = await conn.fetchval(
                """UPDATE ticket_ratings SET comment = $1
                   WHERE ticket_id = $2 AND user_id = $3
                   RETURNING ticket_id""",
                comment, ticket_id, message.from_user.id,
            )
            if updated:
                await conn.execute(
                    """INSERT INTO audit_logs (actor_id, action, ticket_id, details)
                       VALUES ($1, 'ticket_rating_comment_added', $2,
                               jsonb_build_object('length', $3::integer))""",
                    message.from_user.id, ticket_id, len(comment),
                )
    await state.clear()
    await message.answer(
        "✅ Спасибо! Ваш комментарий сохранён."
        if updated else "Оценка уже недоступна. Спасибо за отзыв!"
    )

