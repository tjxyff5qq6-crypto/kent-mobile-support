import html
import logging

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.base import StorageKey
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from config import load_settings
from database.connection import get_pool
from handlers.media_groups import album_collector, send_attachments
from handlers.text_format import format_html_links

router = Router()
logger = logging.getLogger(__name__)

STATUS_LABELS = {
    "new": "Новая",
    "in_progress": "В работе",
    "waiting": "Ожидает пользователя",
    "resolved": "Решена",
    "rejected": "Отклонена",
    "closed": "Закрыта",
}
ACTIVE_STATUSES = ("new", "in_progress", "waiting")


class StaffReply(StatesGroup):
    waiting_for_text = State()


def _message_attachment(message: Message):
    if message.photo:
        return message.photo[-1].file_id, "photo"
    if message.video:
        return message.video.file_id, "video"
    if message.document:
        return message.document.file_id, "document"
    return None, None


async def _staff_notice(callback: CallbackQuery, text: str, show_alert: bool = False) -> None:
    try:
        await callback.bot.send_message(callback.from_user.id, text)
    except Exception:
        logger.info("Could not send staff notice to user %s", callback.from_user.id)


async def _staff_role(user_id: int) -> str | None:
    if user_id in load_settings().owner_ids:
        return "owner"
    return await get_pool().fetchval(
        "SELECT role FROM staff WHERE telegram_id = $1",
        user_id,
    )


async def _is_staff(user_id: int) -> bool:
    return await _staff_role(user_id) in ("owner", "admin", "specialist")


async def notify_ticket_assignment(bot, ticket_id: int, user_id: int, staff_id: int) -> None:
    """Notify the ticket author when a staff member takes or receives a ticket."""
    try:
        staff = await get_pool().fetchrow(
            "SELECT first_name, username FROM users WHERE telegram_id = $1",
            staff_id,
        )
        name = (staff["first_name"] if staff else None) or (
            f"@{staff['username']}" if staff and staff["username"] else None
        )
        assignee = html.escape(name or "сотрудник поддержки")
        await bot.send_message(
            user_id,
            f"👤 Обращение <b>#{ticket_id}</b> назначено: <b>{assignee}</b>.\n"
            "Сотрудник поддержки скоро рассмотрит ваше обращение.",
        )
    except Exception:
        logger.exception(
            "Could not notify user %s about assignment of ticket #%s",
            user_id, ticket_id,
        )


def _ticket_keyboard(ticket_id: int, status: str, assigned_to: int | None) -> InlineKeyboardMarkup:
    rows = []
    if status == "new" and assigned_to is None:
        rows.append([InlineKeyboardButton(
            text="🙋 Взять в работу",
            callback_data=f"staff:take:{ticket_id}",
        )])
    elif status in ACTIVE_STATUSES and assigned_to is not None:
        rows.append([InlineKeyboardButton(
            text="✉️ Ответить пользователю",
            callback_data=f"staff:reply:{ticket_id}",
        )])
        rows.append([
            InlineKeyboardButton(text="⏳ Ждём пользователя", callback_data=f"staff:status:{ticket_id}:waiting"),
            InlineKeyboardButton(text="✅ Решено", callback_data=f"staff:status:{ticket_id}:resolved"),
        ])
        rows.append([
            InlineKeyboardButton(text="❌ Отклонить", callback_data=f"staff:status:{ticket_id}:rejected"),
            InlineKeyboardButton(text="🔒 Закрыть", callback_data=f"staff:status:{ticket_id}:closed"),
        ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _refresh_card(bot, ticket_id: int) -> None:
    pool = get_pool()
    row = await pool.fetchrow(
        """SELECT t.id, t.user_id, t.category, t.subject, t.description,
                  t.status, t.assigned_to, t.staff_chat_id, t.staff_message_id,
                  u.game_nick
           FROM tickets t
           LEFT JOIN users u ON u.telegram_id = t.user_id
           WHERE t.id = $1""",
        ticket_id,
    )
    if row is None or not row["staff_chat_id"] or not row["staff_message_id"]:
        return

    assignee = f"<code>{row['assigned_to']}</code>" if row["assigned_to"] else "не назначен"
    text = (
        f"📨 <b>Обращение #{row['id']}</b>\n\n"
        f"Категория: <b>{html.escape(row['category'])}</b>\n"
        f"Пользователь: <code>{row['user_id']}</code>\n"
        f"Игровой ник: <b>{html.escape(row['game_nick'] or 'не указан')}</b>\n"
        f"Тема: <b>{html.escape(row['subject'])}</b>\n\n"
        f"{format_html_links(row['description'])}\n\n"
        f"Статус: <b>{STATUS_LABELS.get(row['status'], row['status'])}</b>\n"
        f"Ответственный: {assignee}"
    )
    try:
        await bot.edit_message_text(
            chat_id=row["staff_chat_id"],
            message_id=row["staff_message_id"],
            text=text,
            reply_markup=_ticket_keyboard(row["id"], row["status"], row["assigned_to"]),
        )
    except Exception:
        # The database action must remain successful even if the staff card
        # was deleted or Telegram temporarily refuses to edit it.
        logger.exception("Could not refresh staff card for ticket #%s", ticket_id)


@router.callback_query(F.data.startswith("staff:"))
async def staff_ticket_action(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    if not await _is_staff(callback.from_user.id):
        await _staff_notice(callback, "У вас нет доступа к управлению обращениями.", show_alert=True)
        return

    parts = (callback.data or "").split(":")
    if len(parts) < 3:
        await _staff_notice(callback, "Некорректная команда.", show_alert=True)
        return

    action = parts[1]
    try:
        ticket_id = int(parts[2])
    except ValueError:
        await _staff_notice(callback, "Некорректный номер обращения.", show_alert=True)
        return

    pool = get_pool()
    if action == "take":
        async with pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    """UPDATE tickets
                       SET assigned_to = $1, status = 'in_progress', updated_at = NOW()
                       WHERE id = $2 AND assigned_to IS NULL AND status = 'new'
                       RETURNING id, user_id""",
                    callback.from_user.id, ticket_id,
                )
                if row:
                    await conn.execute(
                        """INSERT INTO ticket_status_history
                           (ticket_id, old_status, new_status, changed_by)
                           VALUES ($1, 'new', 'in_progress', $2)""",
                        ticket_id, callback.from_user.id,
                    )
                    await conn.execute(
                        """INSERT INTO audit_logs (actor_id, action, ticket_id, details)
                           VALUES ($1, 'ticket_taken', $2, jsonb_build_object('assigned_to', $1::bigint))""",
                        callback.from_user.id, ticket_id,
                    )
        if not row:
            current = await pool.fetchrow(
                "SELECT assigned_to, status FROM tickets WHERE id = $1",
                ticket_id,
            )
            if current is None:
                await _staff_notice(callback, "Обращение не найдено.", show_alert=True)
            elif current["assigned_to"] == callback.from_user.id:
                await _staff_notice(callback, "Это обращение уже назначено вам.")
            else:
                await _staff_notice(callback, "Обращение уже взято другим сотрудником или больше не новое.", show_alert=True)
            return
        await _refresh_card(callback.bot, ticket_id)
        await notify_ticket_assignment(
            callback.bot, ticket_id, row["user_id"], callback.from_user.id
        )
        await _staff_notice(callback, "Обращение назначено вам.")
        return

    if action == "reply":
        row = await pool.fetchrow(
            "SELECT assigned_to, status FROM tickets WHERE id = $1",
            ticket_id,
        )
        if row is None:
            await _staff_notice(callback, "Обращение не найдено.", show_alert=True)
            return
        role = await _staff_role(callback.from_user.id)
        if row["assigned_to"] != callback.from_user.id and role not in ("owner", "admin"):
            await _staff_notice(callback, "Специалист может отвечать только в назначенных ему обращениях.", show_alert=True)
            return
        if row["status"] not in ACTIVE_STATUSES:
            await _staff_notice(callback, "Обращение уже закрыто.", show_alert=True)
            return
        # Callback comes from the staff channel; the reply is typed in private chat.
        # Use the same private-chat FSM key that the incoming message will use.
        private_state = FSMContext(
            storage=state.storage,
            key=StorageKey(
                bot_id=callback.bot.id,
                chat_id=callback.from_user.id,
                user_id=callback.from_user.id,
            ),
        )
        await private_state.clear()
        await private_state.update_data(ticket_id=ticket_id)
        await private_state.set_state(StaffReply.waiting_for_text)
        try:
            await callback.bot.send_message(
                callback.from_user.id,
                f"✉️ Отправьте ответ по обращению <b>#{ticket_id}</b>.\n"
                "Можно отправить текст, фото, видео (до 50 МБ) или документ (до 10 МБ). "
                "Ответ будет отправлен от имени KENT MOBILE. Для отмены — /cancel.",
            )
            # The private prompt itself confirms that reply mode is ready.
        except Exception:
            await private_state.clear()
            await _staff_notice(callback, 
                "Не удалось написать вам в личные сообщения. Откройте бота и отправьте /start, затем повторите.",
                show_alert=True,
            )
        return

    if action == "status" and len(parts) == 4:
        new_status = parts[3]
        if new_status not in ("waiting", "resolved", "rejected", "closed"):
            await _staff_notice(callback, "Недопустимый статус.", show_alert=True)
            return
        async with pool.acquire() as conn:
            async with conn.transaction():
                current = await conn.fetchrow(
                    "SELECT status, assigned_to, user_id FROM tickets WHERE id = $1 FOR UPDATE",
                    ticket_id,
                )
                if current is None:
                    await _staff_notice(callback, "Обращение не найдено.", show_alert=True)
                    return
                if current["status"] not in ACTIVE_STATUSES:
                    await _staff_notice(callback, "Обращение уже закрыто.", show_alert=True)
                    return
                role = await _staff_role(callback.from_user.id)
                if current["assigned_to"] != callback.from_user.id and role not in ("owner", "admin"):
                    await _staff_notice(callback, "Специалист может менять статус только назначенного ему обращения.", show_alert=True)
                    return
                old_status = current["status"]
                closed_at = "NOW()" if new_status in ("resolved", "rejected", "closed") else "NULL"
                await conn.execute(
                    f"""UPDATE tickets SET status = $1, updated_at = NOW(),
                        closed_at = {closed_at} WHERE id = $2""",
                    new_status, ticket_id,
                )
                await conn.execute(
                    """INSERT INTO ticket_status_history
                       (ticket_id, old_status, new_status, changed_by)
                       VALUES ($1, $2, $3, $4)""",
                    ticket_id, old_status, new_status, callback.from_user.id,
                )
                await conn.execute(
                    """INSERT INTO audit_logs (actor_id, action, ticket_id, details)
                       VALUES ($1, 'ticket_status_changed', $2,
                               jsonb_build_object('old_status', $3::text, 'new_status', $4::text))""",
                    callback.from_user.id, ticket_id, old_status, new_status,
                )
        await _refresh_card(callback.bot, ticket_id)
        ticket_user_id = current["user_id"]

        # If the staff member is also the ticket author, avoid sending two
        # status messages to the same Telegram chat.
        if ticket_user_id != callback.from_user.id:
            await _staff_notice(callback, f"Статус: {STATUS_LABELS[new_status]}.")

        try:
            rating_keyboard = None
            if new_status in ("resolved", "closed"):
                rating_keyboard = InlineKeyboardMarkup(inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text=f"{rating} ⭐",
                            callback_data=f"ticket:rate:{ticket_id}:{rating}",
                        )
                        for rating in range(1, 6)
                    ]
                ])
            await callback.bot.send_message(
                ticket_user_id,
                f"📨 Обновление по обращению <b>#{ticket_id}</b>.\n"
                f"Новый статус: <b>{STATUS_LABELS[new_status]}</b>."
                + (
                    "\n\nОцените, пожалуйста, качество помощи:"
                    if rating_keyboard else ""
                ),
                reply_markup=rating_keyboard,
            )
        except Exception:
            logger.exception("Could not notify user %s about ticket #%s status", ticket_user_id, ticket_id)
        return

    await _staff_notice(callback, "Неизвестное действие.", show_alert=True)


@router.message(StaffReply.waiting_for_text)
async def send_staff_reply(message: Message, state: FSMContext) -> None:
    if message.media_group_id:
        await album_collector.add(
            message, lambda album: _process_staff_reply(album, state)
        )
        return
    await album_collector.flush_chat(message.chat.id)
    await _process_staff_reply([message], state)


async def _process_staff_reply(messages: list[Message], state: FSMContext) -> None:
    message = messages[0]
    staff_id = message.from_user.id
    if not await _is_staff(staff_id):
        await state.clear()
        await message.answer("У вас нет доступа к управлению обращениями.")
        return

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
    if body == "/cancel":
        await state.clear()
        await message.answer("Отправка ответа отменена.")
        return
    if not body and not attachments:
        await message.answer("Отправьте текст, фото, видео или документ.")
        return
    if len(body) > 4000:
        await message.answer("Текст ответа не должен превышать 4000 символов.")
        return
    if any(
        (item.document and item.document.file_size and item.document.file_size > 10 * 1024 * 1024)
        or (item.video and item.video.file_size and item.video.file_size > 50 * 1024 * 1024)
        for item, _, _ in attachments
    ):
        await message.answer("Документ больше 10 МБ или видео больше 50 МБ. Отправьте файл меньшего размера.")
        return

    data = await state.get_data()
    ticket_id = data.get("ticket_id")
    if not ticket_id:
        await state.clear()
        await message.answer("Не найдено обращение для ответа. Повторите действие из STAFF-канала.")
        return

    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            ticket = await conn.fetchrow(
                "SELECT user_id, assigned_to, status FROM tickets WHERE id = $1 FOR UPDATE",
                ticket_id,
            )
            role = await _staff_role(staff_id)
            can_manage_any = role in ("owner", "admin")
            if (
                ticket is None
                or (ticket["assigned_to"] != staff_id and not can_manage_any)
                or ticket["status"] not in ACTIVE_STATUSES
            ):
                await state.clear()
                await message.answer("Обращение уже изменилось или у вас нет прав для ответа.")
                return
            if attachments:
                for index, (item, file_id, file_type) in enumerate(attachments):
                    await conn.execute(
                        """INSERT INTO ticket_messages
                           (ticket_id, sender_id, sender_role, body, telegram_file_id, file_type)
                           VALUES ($1, $2, 'staff', $3, $4, $5)""",
                        ticket_id, staff_id,
                        body or None if index == 0 else None, file_id, file_type,
                    )
            else:
                await conn.execute(
                    """INSERT INTO ticket_messages
                       (ticket_id, sender_id, sender_role, body)
                       VALUES ($1, $2, 'staff', $3)""",
                    ticket_id, staff_id, body,
                )
            await conn.execute(
                "UPDATE tickets SET updated_at = NOW() WHERE id = $1",
                ticket_id,
            )
            await conn.execute(
                """INSERT INTO audit_logs (actor_id, action, ticket_id, details)
                   VALUES ($1, 'ticket_reply_sent', $2,
                           jsonb_build_object('length', $3::integer, 'file_type', $4::text))""",
                staff_id, ticket_id, len(body),
                "album" if len(attachments) > 1 else (attachments[0][2] if attachments else None),
            )

    delivered = True
    try:
        text = (
            f"💬 <b>Ответ поддержки KENT MOBILE</b>\n"
            f"Обращение <b>#{ticket_id}</b>"
            + (f"\n\n{format_html_links(body)}" if body else "")
        )
        if attachments:
            caption = f"💬 Ответ поддержки KENT MOBILE · обращение #{ticket_id}"
            escaped_body = format_html_links(body)
            body_in_caption = bool(body) and len(caption) + 2 + len(escaped_body) <= 1024
            if body_in_caption:
                caption += f"\n\n{escaped_body}"
            first_media_id, _ = await send_attachments(
                message.bot, ticket["user_id"],
                [item for item, _, _ in attachments], caption,
            )
            if body and not body_in_caption:
                await message.bot.send_message(
                    ticket["user_id"], escaped_body,
                    reply_to_message_id=first_media_id,
                )
        else:
            await message.bot.send_message(ticket["user_id"], text)
    except Exception:
        delivered = False
        logger.exception("Could not deliver staff reply for ticket #%s", ticket_id)

    await state.clear()
    await message.answer(
        f"✅ Ответ сохранён в истории обращения #{ticket_id}."
        + ("\nПользователь уведомлён." if delivered else
           "\n⚠️ Не удалось доставить сообщение пользователю. Ответ сохранён в истории.")
    )

