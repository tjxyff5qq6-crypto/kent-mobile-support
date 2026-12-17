import html

from aiogram import Router, F
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

from database.connection import get_pool
from keyboards.main import main_menu

router = Router()


class ProfileEdit(StatesGroup):
    waiting_for_game_nick = State()


async def _edit_callback_message(callback: CallbackQuery, *args, **kwargs) -> None:
    if callback.message is None:
        return
    try:
        await callback.message.edit_text(*args, **kwargs)
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            raise


def _main_menu_text() -> str:
    return "🚀 <b>KENT MOBILE</b>\n\nЦентр технической поддержки.\nВыберите нужный раздел:"


def _main_menu_markup() -> InlineKeyboardMarkup:
    return main_menu()


@router.message(CommandStart())
async def start_handler(message: Message) -> None:
    user = message.from_user
    if user is None:
        return
    pool = get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO users (telegram_id, username, first_name)
               VALUES ($1, $2, $3)
               ON CONFLICT (telegram_id) DO UPDATE SET
                 username = EXCLUDED.username,
                 first_name = EXCLUDED.first_name,
                 updated_at = NOW()""",
            user.id, user.username, user.first_name or "",
        )
    await message.answer(
        _main_menu_text(),
        reply_markup=_main_menu_markup(),
    )


@router.callback_query(F.data == "profile")
async def profile_handler(callback: CallbackQuery) -> None:
    await callback.answer()
    user = callback.from_user
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """SELECT u.telegram_id, u.username, u.first_name, u.game_nick, u.created_at,
                      COUNT(t.id) AS total_tickets,
                      COUNT(t.id) FILTER (WHERE t.status IN ('new', 'in_progress', 'waiting')) AS active_tickets,
                      COUNT(t.id) FILTER (WHERE t.status IN ('resolved', 'closed')) AS completed_tickets
               FROM users u LEFT JOIN tickets t ON t.user_id = u.telegram_id
               WHERE u.telegram_id = $1
               GROUP BY u.telegram_id""",
            user.id,
        )

    if callback.message is None:
        return
    if row is None:
        await _edit_callback_message(
            callback,
            "Профиль не найден. Нажмите /start, чтобы зарегистрироваться.",
            reply_markup=_main_menu_markup(),
        )
        return

    username = f"@{row['username']}" if row["username"] else "Не указан"
    game_nick = row["game_nick"] or "Не указан"
    created = row["created_at"].strftime("%d.%m.%Y") if row["created_at"] else "—"

    await _edit_callback_message(
        callback,
        "👤 <b>Ваш профиль</b>\n\n"
        f"Telegram ID: <code>{row['telegram_id']}</code>\n"
        f"Имя: {html.escape(row['first_name'] or '')}\n"
        f"Имя пользователя: {html.escape(username)}\n"
        f"Игровой ник: {html.escape(game_nick)}\n"
        f"Дата регистрации: {created}\n\n"
        f"Всего обращений: {row['total_tickets']}\n"
        f"Активных обращений: {row['active_tickets']}\n"
        f"Решённых обращений: {row['completed_tickets']}\n\n"
        "Управлять обращениями и читать ответы можно в разделе «Мои обращения».",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✏️ Изменить игровой ник", callback_data="profile:edit_nick")],
            [InlineKeyboardButton(text="⬅️ Главное меню", callback_data="main_menu")],
        ]),
    )


@router.callback_query(F.data == "information")
async def information_handler(callback: CallbackQuery) -> None:
    await callback.answer()
    await _edit_callback_message(
        callback,
        "ℹ️ <b>Информация KENT MOBILE</b>\n\n"
        "<b>О проекте</b>\nKENT MOBILE — автоматизированная система приёма и обработки обращений игроков. "
        "Сообщения сохраняются в истории, а сотрудники отвечают через служебную систему.\n\n"
        "<b>Как обратиться в поддержку</b>\n"
        "1. Выберите подходящую категорию.\n"
        "2. Укажите игровой ник, тему и подробное описание.\n"
        "3. При необходимости приложите до 3 фотографий или документов.\n"
        "4. Проверьте данные и отправьте обращение.\n\n"
        "<b>Как узнать статус?</b>\nОткройте «Мои обращения», выберите нужное обращение — там доступна переписка и текущий статус.\n\n"
        "<b>Можно ли дополнить обращение?</b>\nДа, пока оно открыто, используйте кнопку «Написать сообщение».\n\n"
        "<b>Какие данные нельзя отправлять?</b>\nНе отправляйте пароли, коды подтверждения и другие секреты. "
        "Для разбора проблемы достаточно описания ситуации и безопасных подтверждающих материалов.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ Главное меню", callback_data="main_menu")],
        ]),
    )


@router.callback_query(F.data == "main_menu")
async def main_menu_handler(callback: CallbackQuery) -> None:
    await callback.answer()
    await _edit_callback_message(
        callback,
        _main_menu_text(),
        reply_markup=_main_menu_markup(),
    )


@router.callback_query(F.data == "profile:edit_nick")
async def profile_edit_nick(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.set_state(ProfileEdit.waiting_for_game_nick)
    if callback.message:
        await callback.message.answer(
            "✏️ Отправьте новый игровой ник (от 2 до 40 символов).\n"
            "Для отмены отправьте /cancel."
        )


@router.message(ProfileEdit.waiting_for_game_nick, Command("cancel"))
async def profile_cancel_edit(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(
        "Изменение игрового ника отменено.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="👤 Открыть профиль", callback_data="profile")],
            [InlineKeyboardButton(text="⬅️ Главное меню", callback_data="main_menu")],
        ]),
    )


@router.message(ProfileEdit.waiting_for_game_nick)
async def profile_save_nick(message: Message, state: FSMContext) -> None:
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
    await state.clear()
    await message.answer(
        f"✅ Игровой ник обновлён: <b>{html.escape(nick)}</b>\n"
        "Новый ник будет автоматически подставляться в следующие обращения.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="👤 Открыть профиль", callback_data="profile")],
            [InlineKeyboardButton(text="⬅️ Главное меню", callback_data="main_menu")],
        ]),
    )
