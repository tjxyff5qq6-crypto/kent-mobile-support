import html

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from config import load_settings
from database.connection import get_pool

router = Router()


def _owner_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text="📊 Статистика сотрудников",
            callback_data="owner:staff_stats",
        )],
    ])


async def _is_owner(user_id: int) -> bool:
    return user_id in load_settings().owner_ids


async def _staff_stats_text() -> str:
    pool = get_pool()
    totals = await pool.fetchrow(
        """SELECT
               COUNT(*) AS total_tickets,
               COUNT(*) FILTER (WHERE status = 'new') AS new_tickets,
               COUNT(*) FILTER (WHERE status = 'in_progress') AS in_progress_tickets,
               COUNT(*) FILTER (WHERE status = 'waiting') AS waiting_tickets,
               COUNT(*) FILTER (WHERE status = 'resolved') AS resolved_tickets,
               COUNT(*) FILTER (WHERE status = 'rejected') AS rejected_tickets,
               COUNT(*) FILTER (WHERE status = 'closed') AS closed_tickets
           FROM tickets"""
    )
    rows = await pool.fetch(
        """WITH members AS (
               SELECT telegram_id FROM staff
               UNION
               SELECT assigned_to AS telegram_id
               FROM tickets
               WHERE assigned_to IS NOT NULL
           )
           SELECT
               m.telegram_id,
               s.role,
               u.first_name,
               u.username,
               COUNT(t.id) AS assigned_total,
               COUNT(t.id) FILTER (WHERE t.status IN ('resolved', 'closed')) AS resolved_total,
               COUNT(t.id) FILTER (WHERE t.status = 'rejected') AS rejected_total,
               COUNT(t.id) FILTER (WHERE t.status IN ('new', 'in_progress', 'waiting')) AS active_total,
               COUNT(r.ticket_id) AS rating_count,
               ROUND(AVG(r.rating)::numeric, 2) AS average_rating
           FROM members m
           LEFT JOIN staff s ON s.telegram_id = m.telegram_id
           LEFT JOIN users u ON u.telegram_id = m.telegram_id
           LEFT JOIN tickets t ON t.assigned_to = m.telegram_id
           LEFT JOIN ticket_ratings r ON r.ticket_id = t.id
           GROUP BY m.telegram_id, s.role, u.first_name, u.username
           ORDER BY resolved_total DESC, assigned_total DESC, m.telegram_id"""
    )

    lines = [
        "📊 <b>Статистика KENT MOBILE</b>",
        "",
        f"Всего обращений: <b>{totals['total_tickets']}</b>",
        f"Новые: <b>{totals['new_tickets']}</b>",
        f"В работе: <b>{totals['in_progress_tickets']}</b>",
        f"Ожидают пользователя: <b>{totals['waiting_tickets']}</b>",
        f"Решены: <b>{totals['resolved_tickets']}</b>",
        f"Отклонены: <b>{totals['rejected_tickets']}</b>",
        f"Закрыты: <b>{totals['closed_tickets']}</b>",
        "",
        "👥 <b>Сотрудники</b>",
    ]

    if not rows:
        lines.append("Пока нет сотрудников с назначенными обращениями.")
    else:
        for row in rows:
            name = row["first_name"] or row["username"] or "Сотрудник"
            if row["username"]:
                name = f"{name} (@{row['username']})"
            role = row["role"] or "сотрудник"
            rating = (
                f"{row['average_rating']}/5"
                if row["average_rating"] is not None
                else "пока нет оценок"
            )
            lines.extend([
                "",
                f"<b>{html.escape(name)}</b>",
                f"ID: <code>{row['telegram_id']}</code> · Роль: {html.escape(role)}",
                f"Назначено: <b>{row['assigned_total']}</b> · Решено/закрыто: <b>{row['resolved_total']}</b>",
                f"Отклонено: <b>{row['rejected_total']}</b> · Активных: <b>{row['active_total']}</b>",
                f"Оценок: <b>{row['rating_count']}</b> · Средняя оценка: <b>{rating}</b>",
            ])

    return "\n".join(lines)


@router.message(Command("admin"))
async def owner_panel(message: Message) -> None:
    if not await _is_owner(message.from_user.id):
        await message.answer("⛔ Эта команда доступна только владельцу.")
        return
    await message.answer(
        "🛡 <b>Панель владельца KENT MOBILE</b>",
        reply_markup=_owner_keyboard(),
    )


@router.callback_query(F.data == "owner:staff_stats")
async def owner_staff_stats(callback: CallbackQuery) -> None:
    await callback.answer()
    if not await _is_owner(callback.from_user.id):
        if callback.message:
            await callback.message.answer("⛔ Нет доступа.")
        return
    text = await _staff_stats_text()
    if callback.message:
        await callback.message.answer(
            text,
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(
                    text="🔄 Обновить",
                    callback_data="owner:staff_stats",
                )],
                [InlineKeyboardButton(
                    text="⬅️ Панель владельца",
                    callback_data="owner:panel",
                )],
            ]),
        )


@router.callback_query(F.data == "owner:panel")
async def owner_panel_callback(callback: CallbackQuery) -> None:
    await callback.answer()
    if not await _is_owner(callback.from_user.id):
        if callback.message:
            await callback.message.answer("⛔ Нет доступа.")
        return
    if callback.message:
        await callback.message.answer(
            "🛡 <b>Панель владельца KENT MOBILE</b>",
            reply_markup=_owner_keyboard(),
        )
