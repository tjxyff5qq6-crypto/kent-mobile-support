import html

from aiogram import Router, F
from aiogram.filters import CommandStart
from aiogram.types import Message, CallbackQuery

from database.connection import get_pool
from keyboards.main import main_menu

router = Router()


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
        "🚀 <b>KENT MOBILE</b>\n\nЦентр технической поддержки.\nВыберите нужный раздел:",
        reply_markup=main_menu(),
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
                      COUNT(t.id) FILTER (WHERE t.status IN ('resolved', 'closed')) AS completed_tickets
               FROM users u LEFT JOIN tickets t ON t.user_id = u.telegram_id
               WHERE u.telegram_id = $1
               GROUP BY u.telegram_id""",
            user.id,
        )
    if row is None:
        if callback.message:
            await callback.message.answer("Сначала отправьте /start")
        return
    username = f"@{row['username']}" if row["username"] else "не указан"
    game_nick = row["game_nick"] or "не указан"
    created = row["created_at"].strftime("%d.%m.%Y")
    if callback.message:
        await callback.message.answer(
            "👤 <b>Ваш профиль</b>\n\n"
            f"Telegram ID: <code>{row['telegram_id']}</code>\n"
            f"Имя: {html.escape(row['first_name'])}\nИмя пользователя: {html.escape(username)}\n"
            f"Игровой ник: {html.escape(game_nick)}\nДата регистрации: {created}\n\n"
            f"Всего обращений: {row['total_tickets']}\n"
            f"Решённых обращений: {row['completed_tickets']}\n\n"
            "Изменение игрового ника добавим в следующем этапе."
        )


@router.callback_query(F.data == "information")
async def information_handler(callback: CallbackQuery) -> None:
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            "ℹ️ <b>Информация KENT MOBILE</b>\n\n"
            "<b>О проекте</b>\nАвтоматизированная система поддержки KENT MOBILE.\n\n"
            "<b>Правила обращений</b>\nУкажите игровой ник, тему и подробное описание. "
            "Перед отправкой проверьте данные. Не отправляйте пароли и коды подтверждения.\n\n"
            "<b>FAQ</b>\nСтатус и ответы по обращению будут доступны в разделе «Мои обращения» "
            "после подключения полного функционала."
        )




@router.callback_query(F.data == "main_menu")
async def main_menu_handler(callback: CallbackQuery) -> None:
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            "🚀 <b>KENT MOBILE</b>\n\nЦентр технической поддержки.\nВыберите нужный раздел:",
            reply_markup=main_menu(),
        )
