import html
import logging

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from config import load_settings
from database.connection import get_pool
from keyboards.main import CATEGORIES
from handlers.staff import _ticket_keyboard

router = Router()
logger = logging.getLogger(__name__)

OPEN_STATUSES = ("new", "in_progress", "waiting")


class TicketForm(StatesGroup):
    waiting_for_nick = State()
    waiting_for_subject = State()
    waiting_for_description = State()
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
        await callback.message.answer(
            f"📨 <b>Новое обращение: {html.escape(category)}</b>\n\n"
            "Перед началом: это автоматизированная система поддержки, а не живой сотрудник. "
            "Не отправляйте пароли, коды подтверждения и другие секреты.\n\n"
            "Укажите игровой ник, тему и подробное описание. Перед отправкой вы сможете "
            "проверить обращение. Незавершённые обращения не отправляются.\n\n"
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
            await callback.message.answer(
                f"Игровой ник: <b>{html.escape(nick)}</b>\n\n"
                "Введите тему обращения (от 5 до 100 символов).",
                reply_markup=_cancel_keyboard(),
            )
        else:
            await state.set_state(TicketForm.waiting_for_nick)
            await callback.message.answer(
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
    await message.answer(
        f"Ник сохранён: <b>{html.escape(nick)}</b>\n\n"
        "Теперь введите тему обращения (от 5 до 100 символов).",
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
    await message.answer(
        "Опишите ситуацию подробно (от 20 до 4000 символов). "
        "Пока принимается текст; добавление файлов подключим следующим этапом.",
        reply_markup=_cancel_keyboard(),
    )


@router.message(TicketForm.waiting_for_description)
async def receive_description(message: Message, state: FSMContext) -> None:
    description = (message.text or "").strip()
    if not 20 <= len(description) <= 4000:
        await message.answer("Описание должно содержать от 20 до 4000 символов. Попробуйте ещё раз.")
        return
    await state.update_data(description=description)
    await state.set_state(TicketForm.waiting_for_confirmation)
    data = await state.get_data()
    await message.answer(
        "🔎 <b>Проверьте обращение</b>\n\n"
        f"Категория: <b>{html.escape(data['category'])}</b>\n"
        f"Игровой ник: <b>{html.escape(data['game_nick'])}</b>\n"
        f"Тема: <b>{html.escape(data['subject'])}</b>\n\n"
        f"Описание:\n{html.escape(description)}",
        reply_markup=_confirm_keyboard(),
    )


@router.callback_query(F.data == "ticket:submit")
async def submit_ticket(callback: CallbackQuery, state: FSMContext) -> None:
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
                # Serialize submissions by the same user so limits cannot be bypassed by double taps.
                await conn.execute("SELECT pg_advisory_xact_lock($1)", user_id)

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

        staff_notified = False
        settings = load_settings()
        if settings.staff_channel_id:
            try:
                staff_text = (
                    f"🆕 <b>Новое обращение #{ticket_id}</b>\n\n"
                    f"Категория: <b>{html.escape(data['category'])}</b>\n"
                    f"Пользователь: <code>{user_id}</code>\n"
                    f"Игровой ник: <b>{html.escape(data['game_nick'])}</b>\n"
                    f"Тема: <b>{html.escape(data['subject'])}</b>\n\n"
                    f"{html.escape(data['description'])}\n\n"
                    "Статус: Новая"
                )
                sent = await callback.bot.send_message(
                    settings.staff_channel_id,
                    staff_text,
                    reply_markup=_ticket_keyboard(ticket_id, "new", None),
                )
                await pool.execute(
                    "UPDATE tickets SET staff_chat_id = $1, staff_message_id = $2 WHERE id = $3",
                    sent.chat.id, sent.message_id, ticket_id,
                )
                staff_notified = True
            except Exception:
                logger.exception("Ticket #%s was saved but staff-channel notification failed", ticket_id)

        await state.clear()
        if callback.message:
            notice = f"✅ Обращение <b>#{ticket_id}</b> сохранено."
            notice += "\nСотрудники уведомлены." if staff_notified else (
                "\n⚠️ Обращение сохранено, но уведомление в служебный канал пока не настроено."
            )
            await callback.message.answer(notice)
    except ValueError as exc:
        if callback.message:
            await callback.message.answer(f"⚠️ {html.escape(str(exc))}")
    except Exception:
        logger.exception("Could not create ticket for user %s", user_id)
        if callback.message:
            await callback.message.answer("⚠️ Не удалось сохранить обращение. Попробуйте позже.")


@router.callback_query(F.data == "ticket:cancel")
async def cancel_ticket(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.answer("Создание обращения отменено.")
    if callback.message:
        await callback.message.answer("Создание обращения отменено. Вы можете начать заново из главного меню.")


@router.message(
    StateFilter(
        TicketForm.waiting_for_nick,
        TicketForm.waiting_for_subject,
        TicketForm.waiting_for_description,
        TicketForm.waiting_for_confirmation,
    ),
    Command("cancel"),
)
async def cancel_ticket_command(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("Черновик обращения отменён.")
