import asyncio
import html
import json
import sys
import time
from pathlib import Path
from collections import deque

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from config import load_settings
from database.connection import get_pool
from handlers.staff import _refresh_card, notify_ticket_assignment

router = Router()
_PROCESS_STARTED_AT = time.monotonic()
_UPDATE_METRICS = deque()
_BACKUP_RUNNING = False


def record_update(duration_ms: float, failed: bool = False) -> None:
    now = time.monotonic()
    _UPDATE_METRICS.append((now, duration_ms, failed))
    cutoff = now - 3600
    while _UPDATE_METRICS and _UPDATE_METRICS[0][0] < cutoff:
        _UPDATE_METRICS.popleft()


def _update_metrics_snapshot() -> dict:
    now = time.monotonic()
    recent = [item for item in _UPDATE_METRICS if item[0] >= now - 300]
    hour = [item for item in _UPDATE_METRICS if item[0] >= now - 3600]
    return {
        "updates_5m": len(recent), "updates_60m": len(hour),
        "errors_5m": sum(1 for item in recent if item[2]),
        "errors_60m": sum(1 for item in hour if item[2]),
        "avg_ms": sum(item[1] for item in recent) / len(recent) if recent else None,
    }

async def _edit_callback_message(callback: CallbackQuery, *args, **kwargs) -> None:
    if not callback.message:
        return
    try:
        await callback.message.edit_text(*args, **kwargs)
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            raise




_AUDIT_ACTIONS = {
    "ticket_taken": ("📥", "Обращение принято в работу"),
    "ticket_reply_sent": ("💬", "Отправлен ответ по обращению"),
    "ticket_rated": ("⭐", "Пользователь оценил обращение"),
    "ticket_rating_comment_added": ("📝", "Добавлен комментарий к оценке"),
    "ticket_status_changed": ("🔄", "Изменён статус обращения"),
    "ticket_reassigned": ("👤", "Изменён ответственный"),
    "ticket_intake_toggled": ("⏯️", "Изменён приём обращений"),
    "staff_added": ("➕", "Сотрудник добавлен"),
    "staff_removed": ("➖", "Сотрудник удалён"),
    "user_blacklisted": ("🚫", "Пользователь добавлен в чёрный список"),
    "user_temp_blocked": ("⏳", "Выдана временная блокировка"),
    "user_temp_unblocked": ("🔓", "Временная блокировка снята"),
    "user_restriction_removed": ("✅", "Ограничение с пользователя снято"),
    "backup_created": ("🗄", "Создана резервная копия базы данных"),
    "backup_failed": ("⚠️", "Ошибка создания резервной копии"),
}

_AUDIT_STATUSES = {
    "new": "Новое",
    "in_progress": "В работе",
    "waiting": "Ожидает ответа",
    "resolved": "Решено",
    "rejected": "Отклонено",
    "closed": "Закрыто",
}

def _audit_action_label(action: str) -> tuple[str, str]:
    return _AUDIT_ACTIONS.get(action, ("📌", action.replace("_", " ").capitalize()))

def _audit_details_text(action: str, raw_details: str | None) -> list[str]:
    if not raw_details:
        return []
    try:
        details = json.loads(raw_details)
    except (TypeError, ValueError):
        return [html.escape(str(raw_details)[:180])]
    if not isinstance(details, dict):
        return []

    result: list[str] = []
    if action == "ticket_status_changed":
        old = _AUDIT_STATUSES.get(details.get("old_status"), details.get("old_status") or "—")
        new = _AUDIT_STATUSES.get(details.get("new_status"), details.get("new_status") or "—")
        result.append(f"Статус: <b>{html.escape(str(old))}</b> → <b>{html.escape(str(new))}</b>")
    elif action == "ticket_taken":
        result.append("Ответственный: сотрудник принял обращение")
    elif action == "ticket_reassigned":
        old_id = details.get("old_assignee")
        new_id = details.get("new_assignee")
        result.append(f"Было назначено: <code>{old_id if old_id is not None else 'не назначено'}</code>")
        result.append(f"Новый ответственный: <code>{new_id if new_id is not None else 'не указан'}</code>")
    elif action == "ticket_reply_sent":
        length = details.get("length", 0)
        result.append("Ответ: текст" + (f" ({length} симв.)" if length else ""))
        file_type = details.get("file_type")
        if file_type:
            labels = {
                "album": "альбом вложений", "photo": "фото", "video": "видео",
                "document": "документ", "animation": "анимация", "voice": "голосовое сообщение",
                "audio": "аудио", "video_note": "видеосообщение",
            }
            result.append(f"Вложения: {html.escape(labels.get(str(file_type), str(file_type)))}")
    elif action == "ticket_rated":
        rating = max(0, min(5, int(details.get("rating", 0) or 0)))
        result.append(f"Оценка: {'⭐' * rating} ({rating}/5)")
    elif action == "ticket_rating_comment_added":
        result.append(f"Комментарий к оценке добавлен ({details.get('length', 0)} симв.)")
    elif action == "ticket_intake_toggled":
        result.append("Приём новых обращений: " + ("приостановлен" if details.get("paused") else "открыт"))
    elif action == "staff_added":
        result.append(f"ID сотрудника: <code>{details.get('staff_id', '—')}</code>")
        role = _role_label(str(details.get("role", "")))
        result.append(f"Роль: {html.escape(role)}")
    elif action == "staff_removed":
        result.append(f"ID сотрудника: <code>{details.get('staff_id', '—')}</code>")
    elif action in ("user_blacklisted", "user_temp_blocked", "user_temp_unblocked", "user_restriction_removed"):
        result.append(f"ID пользователя: <code>{details.get('user_id', '—')}</code>")
        if details.get("minutes") is not None:
            result.append(f"Срок: {details['minutes']} мин.")
        if details.get("reason"):
            result.append(f"Причина: {html.escape(str(details['reason'])[:120])}")
    else:
        for key, value in details.items():
            label = key.replace("_", " ").capitalize()
            result.append(f"{html.escape(label)}: {html.escape(str(value))}")
    return result


def _role_label(role: str | None) -> str:
    return {
        "owner": "Владелец",
        "admin": "Администратор",
        "specialist": "Специалист",
    }.get(role or "", "Сотрудник")


def _owner_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text="📊 Статистика сотрудников",
            callback_data="owner:staff_stats",
        )],
        [InlineKeyboardButton(text="🚫 Чёрный список", callback_data="owner:blacklist")],
        [InlineKeyboardButton(text="⏳ Временные блокировки", callback_data="owner:tempblocks")],
        [InlineKeyboardButton(text="⏸️ Переключить приём обращений", callback_data="owner:toggle_intake")],
        [InlineKeyboardButton(text="👥 Сотрудники", callback_data="owner:staff_list")],
        [InlineKeyboardButton(text="💬 Отзывы пользователей", callback_data="owner:feedback")],
        [InlineKeyboardButton(text="📜 Журнал действий", callback_data="owner:audit")],
        [InlineKeyboardButton(text="📊 Общая сводка", callback_data="owner:overview")],
        [InlineKeyboardButton(text="🎫 Обращения", callback_data="owner:tickets:all:0")],
        [InlineKeyboardButton(text="🖥 Техническое состояние", callback_data="owner:health")],
        [InlineKeyboardButton(text="🗄 Создать резервную копию", callback_data="owner:backup")],
    ])


def _read_cpu_counters() -> tuple[int, int] | None:
    try:
        with open("/proc/stat", "r", encoding="utf-8") as file:
            values = [int(value) for value in file.readline().split()[1:]]
        if len(values) < 4:
            return None
        return sum(values), values[3] + (values[4] if len(values) > 4 else 0)
    except (OSError, ValueError, IndexError):
        return None


def _read_memory_info() -> tuple[float | None, float | None, float | None]:
    """Return process RSS, container/system used memory and total memory in MiB."""
    process_rss = None
    try:
        with open("/proc/self/status", "r", encoding="utf-8") as file:
            for line in file:
                if line.startswith("VmRSS:"):
                    process_rss = int(line.split()[1]) / 1024
                    break
    except (OSError, ValueError, IndexError):
        pass

    used = total = None
    try:
        with open("/sys/fs/cgroup/memory.current", "r", encoding="utf-8") as file:
            current = int(file.read().strip())
        with open("/sys/fs/cgroup/memory.max", "r", encoding="utf-8") as file:
            limit_text = file.read().strip()
        if limit_text != "max":
            limit = int(limit_text)
            if limit > 0:
                used, total = current / 1048576, limit / 1048576
    except (OSError, ValueError):
        pass

    if total is None:
        try:
            values = {}
            with open("/proc/meminfo", "r", encoding="utf-8") as file:
                for line in file:
                    key, value = line.split(":", 1)
                    values[key] = int(value.strip().split()[0]) / 1024
            total = values.get("MemTotal")
            available = values.get("MemAvailable")
            if total is not None and available is not None:
                used = total - available
        except (OSError, ValueError, IndexError):
            pass
    return process_rss, used, total


async def _technical_health_text(bot) -> str:
    lines = ["🖥 <b>Техническое состояние KENT MOBILE</b>", ""]
    warnings = []

    # CPU load is sampled briefly so the value reflects current host activity.
    cpu_before = _read_cpu_counters()
    await asyncio.sleep(0.2)
    cpu_after = _read_cpu_counters()
    cpu_percent = None
    if cpu_before and cpu_after:
        total_delta = cpu_after[0] - cpu_before[0]
        idle_delta = cpu_after[1] - cpu_before[1]
        if total_delta > 0:
            cpu_percent = max(0.0, min(100.0, (1 - idle_delta / total_delta) * 100))

    if cpu_percent is None:
        lines.append("⚙️ CPU: <i>метрика недоступна</i>")
    else:
        cpu_icon = "🟢" if cpu_percent < 70 else "🟡" if cpu_percent < 90 else "🔴"
        lines.append(f"{cpu_icon} CPU (снимок хоста): <b>{cpu_percent:.1f}%</b>")

    process_rss, memory_used, memory_total = _read_memory_info()
    if process_rss is not None:
        lines.append(f"🧠 Память процесса бота: <b>{process_rss:.1f} MiB</b>")
    if memory_used is not None and memory_total:
        memory_percent = memory_used / memory_total * 100
        memory_icon = "🟢" if memory_percent < 80 else "🟡" if memory_percent < 90 else "🔴"
        lines.append(
            f"{memory_icon} Память окружения: <b>{memory_used:.0f} / {memory_total:.0f} MiB</b> "
            f"({memory_percent:.1f}%)"
        )

    uptime_seconds = max(0, int(time.monotonic() - _PROCESS_STARTED_AT))
    days, remainder = divmod(uptime_seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, seconds = divmod(remainder, 60)
    uptime = (f"{days} дн. " if days else "") + f"{hours:02}:{minutes:02}:{seconds:02}"
    lines.extend(["", f"⏱ Время работы процесса: <b>{uptime}</b>"])


    metrics = _update_metrics_snapshot()
    avg_processing = f"{metrics['avg_ms']:.0f} мс" if metrics["avg_ms"] is not None else "нет данных"
    lines.extend([
        "",
        "⚡ <b>Активность и скорость обработки</b>",
        f"📨 Обновлений: <b>{metrics['updates_5m']}</b> за 5 мин. · <b>{metrics['updates_60m']}</b> за час",
        f"⏱ Среднее время обработки: <b>{avg_processing}</b>",
        f"⚠️ Ошибки обработки: <b>{metrics['errors_5m']}</b> за 5 мин. · <b>{metrics['errors_60m']}</b> за час",
    ])
    if metrics["errors_5m"]:
        warnings.append("За последние 5 минут были ошибки обработки обновлений.")
    if metrics["avg_ms"] is not None and metrics["avg_ms"] >= 2000:
        warnings.append("Среднее время обработки обновлений превышает 2 секунды.")

    lines.extend(["", "🗄 <b>База данных PostgreSQL</b>"])
    try:
        started = time.perf_counter()
        db_result = await get_pool().fetchval("SELECT 1")
        db_ms = (time.perf_counter() - started) * 1000
        pool = get_pool()
        pool_size = pool.get_size()
        pool_idle = pool.get_idle_size()
        db_icon = "🟢" if db_result == 1 and db_ms < 500 else "🟡"
        lines.append(f"{db_icon} Подключение: <b>работает</b> · ответ <b>{db_ms:.0f} мс</b>")
        lines.append(f"🔌 Пул соединений: <b>{pool_size - pool_idle} занято / {pool_size} всего</b>")
        ticket_counts = await pool.fetchrow(
            "SELECT COUNT(*) FILTER (WHERE status IN ('new', 'in_progress', 'waiting')) AS active, COUNT(*) FILTER (WHERE status = 'new') AS new, COUNT(*) AS total FROM tickets"
        )
        activity = await pool.fetchval("SELECT COUNT(*) FROM ticket_messages WHERE created_at >= NOW() - INTERVAL '1 hour'")
        lines.append(f"🎫 Обращения: <b>{ticket_counts['active']}</b> активных · <b>{ticket_counts['new']}</b> новых · всего <b>{ticket_counts['total']}</b>")
        lines.append(f"💬 Сообщений в обращениях за час: <b>{activity}</b>")
        if db_ms >= 1000:
            warnings.append("База данных отвечает медленно.")
    except Exception as exc:
        lines.append(f"🔴 Подключение: <b>ошибка</b> · {html.escape(str(exc)[:120])}")
        warnings.append("Нет стабильного подключения к PostgreSQL.")

    lines.extend(["", "🤖 <b>Telegram Bot API / Webhook</b>"])
    try:
        started = time.perf_counter()
        await bot.get_me()
        api_ms = (time.perf_counter() - started) * 1000
        api_icon = "🟢" if api_ms < 1000 else "🟡"
        lines.append(f"{api_icon} Bot API: <b>доступен</b> · ответ <b>{api_ms:.0f} мс</b>")
        if api_ms >= 2000:
            warnings.append("Telegram Bot API отвечает медленно.")
    except Exception as exc:
        lines.append(f"🔴 Bot API: <b>ошибка</b> · {html.escape(str(exc)[:120])}")
        warnings.append("Не удалось связаться с Telegram Bot API.")

    try:
        webhook = await bot.get_webhook_info()
        if webhook.url:
            lines.append("🟢 Webhook: <b>установлен</b>")
        else:
            lines.append("🟡 Webhook: <b>не установлен</b>")
            warnings.append("Webhook не установлен.")
        lines.append(f"📨 Ожидают обработки: <b>{webhook.pending_update_count}</b>")
        if webhook.last_error_message:
            error_date = webhook.last_error_date.strftime("%d.%m.%Y %H:%M") if webhook.last_error_date else "время неизвестно"
            lines.append(
                f"⚠️ Последняя ошибка ({error_date}): "
                f"<code>{html.escape(webhook.last_error_message[:180])}</code>"
            )
            warnings.append("Telegram сообщает о последней ошибке доставки webhook.")
    except Exception as exc:
        lines.append(f"⚠️ Webhook: не удалось получить сведения ({html.escape(str(exc)[:100])})")

    lines.extend(["", "📋 <b>Итог</b>"])
    if warnings:
        lines.append("🟡 Требует внимания:")
        lines.extend(f"• {html.escape(item)}" for item in warnings)
    else:
        lines.append("🟢 Критичных проблем по доступным проверкам не обнаружено.")

    lines.extend(["", "<i>Показатели обновляются при каждом нажатии. CPU — снимок хоста, а не отдельная метрика тарифа Render.</i>"])
    return "\n".join(lines)


async def _is_owner(user_id: int) -> bool:
    return user_id in load_settings().owner_ids


async def _is_admin_or_owner(user_id: int) -> bool:
    if await _is_owner(user_id):
        return True
    role = await get_pool().fetchval("SELECT role FROM staff WHERE telegram_id = $1", user_id)
    return role in ("admin", "owner")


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
    owner_ids = sorted(load_settings().owner_ids)
    rows = await pool.fetch(
        """WITH members AS (
               SELECT telegram_id FROM staff
               UNION
               SELECT assigned_to AS telegram_id
               FROM tickets
               WHERE assigned_to IS NOT NULL
               UNION
               SELECT UNNEST($1::bigint[]) AS telegram_id
           )
           SELECT
               m.telegram_id,
               CASE WHEN m.telegram_id = ANY($1::bigint[]) THEN 'owner'
                    ELSE s.role END AS role,
               u.first_name,
               u.username,
               COUNT(t.id) AS assigned_total,
               COUNT(t.id) FILTER (WHERE t.status IN ('resolved', 'closed')) AS resolved_total,
               COUNT(t.id) FILTER (WHERE t.status = 'rejected') AS rejected_total,
               COUNT(t.id) FILTER (WHERE t.status IN ('new', 'in_progress', 'waiting')) AS active_total,
               COUNT(DISTINCT r.ticket_id) AS rating_count,
               ROUND(AVG(r.rating)::numeric, 2) AS average_rating
           FROM members m
           LEFT JOIN staff s ON s.telegram_id = m.telegram_id
           LEFT JOIN users u ON u.telegram_id = m.telegram_id
           LEFT JOIN tickets t ON t.assigned_to = m.telegram_id
           LEFT JOIN ticket_ratings r ON r.ticket_id = t.id
           GROUP BY m.telegram_id, s.role, u.first_name, u.username
           ORDER BY resolved_total DESC, assigned_total DESC, m.telegram_id""",
        owner_ids,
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
            role = _role_label(row["role"])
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


@router.message(Command("stats"))
async def admin_stats(message: Message) -> None:
    if not await _is_admin_or_owner(message.from_user.id):
        await message.answer("⛔ Статистика доступна администраторам и владельцу.")
        return
    await message.answer(await _staff_stats_text())


@router.message(Command("admin"))
async def owner_panel(message: Message) -> None:
    if not await _is_owner(message.from_user.id):
        await message.answer("⛔ Эта команда доступна только владельцу.")
        return
    intake_paused = await get_pool().fetchval(
        "SELECT value FROM app_settings WHERE key = 'intake_paused'"
    )
    intake_status = "приостановлен" if intake_paused == "true" else "открыт"
    await message.answer(
        "🛡 <b>Панель владельца KENT MOBILE</b>\n"
        f"Приём новых обращений: <b>{intake_status}</b>\n\n"
        "Блокировка навсегда: <code>/block ID причина</code>\n"
        "Временная блокировка: <code>/tempblock ID МИНУТЫ причина</code>\n"
        "Список временных блокировок: <code>/tempblocks</code>\n"
        "Статистика: <code>/stats</code> (администратор/владелец)\n"
        "Разблокировка: <code>/unblock ID</code>\n"
        "Добавить сотрудника: <code>/staff_add ID specialist</code> или <code>/staff_add ID admin</code>\n"
        "Удалить сотрудника: <code>/staff_remove ID</code>\n"
        "Переназначить обращение: <code>/reassign TICKET_ID STAFF_ID</code>\n\n"
        "👑 Владелец — полный контроль.\n"
        "🛡 Администратор — все обращения, ответы и статусы.\n"
        "🧩 Специалист — только назначенные ему обращения.",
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
        keyboard = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(
                text="🔄 Обновить",
                callback_data="owner:staff_stats",
            )],
            [InlineKeyboardButton(
                text="⬅️ Панель владельца",
                callback_data="owner:panel",
            )],
        ])
        try:
            await callback.message.edit_text(text, reply_markup=keyboard)
        except TelegramBadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                raise


@router.callback_query(F.data == "owner:panel")
async def owner_panel_callback(callback: CallbackQuery) -> None:
    await callback.answer()
    if not await _is_owner(callback.from_user.id):
        if callback.message:
            await _edit_callback_message(callback,"⛔ Нет доступа.")
        return
    if callback.message:
        intake_paused = await get_pool().fetchval(
            "SELECT value FROM app_settings WHERE key = 'intake_paused'"
        )
        intake_status = "приостановлен" if intake_paused == "true" else "открыт"
        await _edit_callback_message(callback,
            "🛡 <b>Панель владельца KENT MOBILE</b>\n"
            f"Приём новых обращений: <b>{intake_status}</b>\n\n"
            "Блокировка навсегда: <code>/block ID причина</code>\n"
        "Временная блокировка: <code>/tempblock ID МИНУТЫ причина</code>\n"
        "Список временных блокировок: <code>/tempblocks</code>\n"
        "Статистика: <code>/stats</code> (администратор/владелец)\n"
            "Разблокировка: <code>/unblock ID</code>\n"
            "Добавить сотрудника: <code>/staff_add ID specialist</code>\n"
            "Удалить сотрудника: <code>/staff_remove ID</code>\n"
            "Переназначить: <code>/reassign TICKET_ID STAFF_ID</code>\n\n"
            "👑 Владелец — полный контроль.\n"
            "🛡 Администратор — все обращения, ответы и статусы.\n"
            "🧩 Специалист — только назначенные ему обращения.",
            reply_markup=_owner_keyboard(),
        )


async def _blacklist_view():
    rows = await get_pool().fetch(
        """SELECT r.user_id, r.reason, u.username, u.first_name
           FROM user_restrictions r
           LEFT JOIN users u ON u.telegram_id = r.user_id
           WHERE r.is_blacklisted = TRUE
           ORDER BY r.updated_at DESC LIMIT 20"""
    )
    lines = ["🚫 <b>Чёрный список KENT MOBILE</b>", ""]
    buttons = []
    for row in rows:
        name = row["first_name"] or row["username"] or "Пользователь"
        if row["username"]:
            name += f" (@{row['username']})"
        lines.append(
            f"ID: <code>{row['user_id']}</code> · {html.escape(name)}\n"
            f"Причина: {html.escape(row['reason'] or 'не указана')}"
        )
        buttons.append([InlineKeyboardButton(
            text=f"Разблокировать {row['user_id']}",
            callback_data=f"owner:unblock:{row['user_id']}",
        )])
    if not rows:
        lines.append("Список пуст.")
    buttons.append([InlineKeyboardButton(text="⬅️ Панель владельца", callback_data="owner:panel")])
    return "\n\n".join(lines), InlineKeyboardMarkup(inline_keyboard=buttons)


@router.callback_query(F.data == "owner:blacklist")
async def owner_blacklist(callback: CallbackQuery) -> None:
    await callback.answer()
    if not await _is_owner(callback.from_user.id):
        if callback.message:
            await _edit_callback_message(callback, "⛔ Нет доступа.")
        return
    text, keyboard = await _blacklist_view()
    await _edit_callback_message(callback, text, reply_markup=keyboard)


@router.message(Command("block"))
async def owner_block_user(message: Message) -> None:
    if not await _is_owner(message.from_user.id):
        await message.answer("⛔ Эта команда доступна только владельцу.")
        return
    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 3 or not parts[1].isdigit() or len(parts[2].strip()) < 3:
        await message.answer("Формат: <code>/block ID причина</code>")
        return
    user_id = int(parts[1])
    reason = parts[2].strip()[:300]
    pool = get_pool()
    exists = await pool.fetchval("SELECT telegram_id FROM users WHERE telegram_id = $1", user_id)
    if exists is None:
        await message.answer("Пользователь не найден. Он должен сначала запустить бота.")
        return
    await pool.execute(
        """INSERT INTO user_restrictions
           (user_id, is_blacklisted, reason, updated_by, updated_at)
           VALUES ($1, TRUE, $2, $3, NOW())
           ON CONFLICT (user_id) DO UPDATE SET
             is_blacklisted = TRUE, blocked_until = NULL, reason = EXCLUDED.reason,
             updated_by = EXCLUDED.updated_by, updated_at = NOW()""",
        user_id, reason, message.from_user.id,
    )
    await pool.execute(
        """INSERT INTO audit_logs (actor_id, action, details)
           VALUES ($1, 'user_blacklisted',
                   jsonb_build_object('user_id', $2::bigint, 'reason', $3::text))""",
        message.from_user.id, user_id, reason,
    )
    await message.answer(
        f"🚫 Пользователь <code>{user_id}</code> добавлен в чёрный список.\n"
        f"Причина: {html.escape(reason)}"
    )


@router.message(Command("tempblock"))
async def owner_tempblock_user(message: Message) -> None:
    if not await _is_owner(message.from_user.id):
        await message.answer("⛔ Эта команда доступна только владельцу.")
        return
    parts = (message.text or "").split(maxsplit=3)
    if len(parts) != 4 or not parts[1].isdigit() or not parts[2].isdigit() or len(parts[3].strip()) < 3:
        await message.answer(
            "Формат: <code>/tempblock ID МИНУТЫ причина</code>\n"
            "Длительность: от 1 до 10080 минут (до 7 дней)."
        )
        return
    user_id, minutes = int(parts[1]), int(parts[2])
    reason = parts[3].strip()[:300]
    if not 1 <= minutes <= 10080:
        await message.answer("Длительность должна быть от 1 до 10080 минут.")
        return
    pool = get_pool()
    exists = await pool.fetchval("SELECT telegram_id FROM users WHERE telegram_id = $1", user_id)
    if exists is None:
        await message.answer("Пользователь не найден. Он должен сначала запустить бота.")
        return
    current = await pool.fetchrow("SELECT is_blacklisted FROM user_restrictions WHERE user_id = $1", user_id)
    if current and current["is_blacklisted"]:
        await message.answer("Пользователь уже находится в постоянном чёрном списке.")
        return
    await pool.execute(
        """INSERT INTO user_restrictions
           (user_id, blocked_until, is_blacklisted, reason, updated_by, updated_at)
           VALUES ($1, NOW() + ($2 * INTERVAL '1 minute'), FALSE, $3, $4, NOW())
           ON CONFLICT (user_id) DO UPDATE SET
             blocked_until = EXCLUDED.blocked_until, is_blacklisted = FALSE,
             reason = EXCLUDED.reason, updated_by = EXCLUDED.updated_by, updated_at = NOW()""",
        user_id, minutes, reason, message.from_user.id,
    )
    await pool.execute(
        """INSERT INTO audit_logs (actor_id, action, details)
           VALUES ($1, 'user_temp_blocked',
                   jsonb_build_object('user_id', $2::bigint, 'minutes', $3::integer, 'reason', $4::text))""",
        message.from_user.id, user_id, minutes, reason,
    )
    await message.answer(
        f"⏳ Пользователь <code>{user_id}</code> заблокирован на <b>{minutes}</b> мин.\n"
        f"Причина: {html.escape(reason)}"
    )


async def _tempblocks_view():
    rows = await get_pool().fetch(
        """SELECT r.user_id, r.blocked_until, r.reason, u.username, u.first_name
           FROM user_restrictions r
           LEFT JOIN users u ON u.telegram_id = r.user_id
           WHERE r.is_blacklisted = FALSE AND r.blocked_until > NOW()
           ORDER BY r.blocked_until ASC LIMIT 30"""
    )
    lines = ["⏳ <b>Активные временные блокировки</b>", ""]
    buttons = []
    for row in rows:
        name = row["first_name"] or row["username"] or "Пользователь"
        if row["username"]:
            name += f" (@{row['username']})"
        until = row["blocked_until"].strftime("%d.%m.%Y %H:%M")
        lines.append(
            f"ID: <code>{row['user_id']}</code> · {html.escape(name)}\n"
            f"До: <b>{until}</b>\nПричина: {html.escape(row['reason'] or 'не указана')}"
        )
        buttons.append([InlineKeyboardButton(
            text=f"Снять блокировку {row['user_id']}",
            callback_data=f"owner:tempunblock:{row['user_id']}",
        )])
    if not rows:
        lines.append("Активных временных блокировок нет.")
    buttons.append([InlineKeyboardButton(text="🔄 Обновить", callback_data="owner:tempblocks")])
    buttons.append([InlineKeyboardButton(text="⬅️ Панель владельца", callback_data="owner:panel")])
    return "\n\n".join(lines), InlineKeyboardMarkup(inline_keyboard=buttons)


@router.message(Command("tempblocks"))
async def owner_tempblocks_command(message: Message) -> None:
    if not await _is_owner(message.from_user.id):
        await message.answer("⛔ Эта команда доступна только владельцу.")
        return
    text, keyboard = await _tempblocks_view()
    await message.answer(text, reply_markup=keyboard)


@router.callback_query(F.data == "owner:tempblocks")
async def owner_tempblocks_callback(callback: CallbackQuery) -> None:
    await callback.answer()
    if not await _is_owner(callback.from_user.id):
        await _edit_callback_message(callback, "⛔ Нет доступа.")
        return
    text, keyboard = await _tempblocks_view()
    await _edit_callback_message(callback, text, reply_markup=keyboard)


@router.callback_query(F.data.startswith("owner:tempunblock:"))
async def owner_tempunblock_callback(callback: CallbackQuery) -> None:
    await callback.answer()
    if not await _is_owner(callback.from_user.id):
        await _edit_callback_message(callback, "⛔ Нет доступа.")
        return
    try:
        user_id = int((callback.data or "").rsplit(":", 1)[1])
    except ValueError:
        return
    pool = get_pool()
    changed = await pool.fetchval(
        """UPDATE user_restrictions
           SET blocked_until = NULL, reason = NULL, updated_by = $2, updated_at = NOW()
           WHERE user_id = $1 AND is_blacklisted = FALSE AND blocked_until IS NOT NULL
           RETURNING user_id""",
        user_id, callback.from_user.id,
    )
    if changed is not None:
        await pool.execute(
            """INSERT INTO audit_logs (actor_id, action, details)
               VALUES ($1, 'user_temp_unblocked', jsonb_build_object('user_id', $2::bigint))""",
            callback.from_user.id, user_id,
        )
    text, keyboard = await _tempblocks_view()
    prefix = (
        f"✅ Блокировка пользователя <code>{user_id}</code> снята.\n\n"
        if changed is not None
        else "ℹ️ Активная блокировка не найдена.\n\n"
    )
    await _edit_callback_message(callback, prefix + text, reply_markup=keyboard)


@router.message(Command("unblock"))
async def owner_unblock_command(message: Message) -> None:
    if not await _is_owner(message.from_user.id):
        await message.answer("⛔ Эта команда доступна только владельцу.")
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Формат: <code>/unblock ID</code>")
        return
    user_id = int(parts[1])
    pool = get_pool()
    changed = await pool.fetchval(
        """UPDATE user_restrictions
           SET is_blacklisted = FALSE, blocked_until = NULL, reason = NULL, updated_by = $2, updated_at = NOW()
           WHERE user_id = $1 AND (is_blacklisted = TRUE OR blocked_until IS NOT NULL)
           RETURNING user_id""",
        user_id, message.from_user.id,
    )
    if changed is None:
        await message.answer("Пользователь не найден в чёрном списке.")
        return
    await pool.execute(
        """INSERT INTO audit_logs (actor_id, action, details)
           VALUES ($1, 'user_restriction_removed', jsonb_build_object('user_id', $2::bigint))""",
        message.from_user.id, user_id,
    )
    await message.answer(f"✅ Пользователь <code>{user_id}</code> разблокирован.")


@router.callback_query(F.data.startswith("owner:unblock:"))
async def owner_unblock_callback(callback: CallbackQuery) -> None:
    await callback.answer()
    if not await _is_owner(callback.from_user.id):
        await _edit_callback_message(callback, "⛔ Нет доступа.")
        return
    try:
        user_id = int((callback.data or "").rsplit(":", 1)[1])
    except ValueError:
        return
    pool = get_pool()
    changed = await pool.fetchval(
        """UPDATE user_restrictions
           SET is_blacklisted = FALSE, blocked_until = NULL, reason = NULL, updated_by = $2, updated_at = NOW()
           WHERE user_id = $1 AND (is_blacklisted = TRUE OR blocked_until IS NOT NULL)
           RETURNING user_id""",
        user_id, callback.from_user.id,
    )
    if changed is not None:
        await pool.execute(
            """INSERT INTO audit_logs (actor_id, action, details)
               VALUES ($1, 'user_restriction_removed', jsonb_build_object('user_id', $2::bigint))""",
            callback.from_user.id, user_id,
        )
    text, keyboard = await _blacklist_view()
    if changed is None:
        text = "ℹ️ Пользователь уже разблокирован или не найден.\n\n" + text
    else:
        text = f"✅ Пользователь <code>{user_id}</code> разблокирован.\n\n" + text
    await _edit_callback_message(callback, text, reply_markup=keyboard)


@router.callback_query(F.data == "owner:toggle_intake")
async def owner_toggle_intake(callback: CallbackQuery) -> None:
    await callback.answer()
    if not await _is_owner(callback.from_user.id):
        if callback.message:
            await _edit_callback_message(callback,"⛔ Нет доступа.")
        return

    pool = get_pool()
    current = await pool.fetchval(
        "SELECT value FROM app_settings WHERE key = 'intake_paused'"
    )
    paused = current != "true"
    value = "true" if paused else "false"
    await pool.execute(
        """INSERT INTO app_settings (key, value, updated_by, updated_at)
           VALUES ('intake_paused', $1, $2, NOW())
           ON CONFLICT (key) DO UPDATE SET
             value = EXCLUDED.value, updated_by = EXCLUDED.updated_by,
             updated_at = NOW()""",
        value, callback.from_user.id,
    )
    await pool.execute(
        """INSERT INTO audit_logs (actor_id, action, details)
           VALUES ($1, 'ticket_intake_toggled',
                   jsonb_build_object('paused', $2::boolean))""",
        callback.from_user.id, paused,
    )
    if callback.message:
        await _edit_callback_message(callback,
            "⏸️ Приём новых обращений приостановлен."
            if paused else "✅ Приём новых обращений снова открыт.",
            reply_markup=_owner_keyboard(),
        )


@router.callback_query(F.data == "owner:staff_list")
async def owner_staff_list(callback: CallbackQuery) -> None:
    await callback.answer()
    if not await _is_owner(callback.from_user.id):
        if callback.message:
            await _edit_callback_message(callback,"⛔ Нет доступа.")
        return
    pool = get_pool()
    rows = await pool.fetch(
        """SELECT s.telegram_id, s.role, u.first_name, u.username
           FROM staff s
           LEFT JOIN users u ON u.telegram_id = s.telegram_id
           ORDER BY s.role, s.telegram_id"""
    )
    owner_ids = sorted(load_settings().owner_ids)
    owner_rows = await pool.fetch(
        """SELECT telegram_id, first_name, username
           FROM users
           WHERE telegram_id = ANY($1::bigint[])""",
        owner_ids,
    ) if owner_ids else []
    owner_info = {row["telegram_id"]: row for row in owner_rows}

    lines = ["👥 <b>Сотрудники KENT MOBILE</b>", ""]
    if owner_ids:
        lines.append("👑 <b>Владельцы</b>")
        for owner_id in owner_ids:
            owner = owner_info.get(owner_id)
            name = (owner["first_name"] if owner else None) or "Владелец"
            username = owner["username"] if owner else None
            if username:
                name += f" (@{username})"
            lines.append(
                f"• <b>{html.escape(name)}</b> — Владелец\n"
                f"ID: <code>{owner_id}</code>"
            )

    staff_rows = [row for row in rows if row["telegram_id"] not in owner_ids]
    if staff_rows:
        lines.extend(["", "🧩 <b>Сотрудники</b>"])
        for row in staff_rows:
            name = row["first_name"] or "Без имени"
            if row["username"]:
                name += f" (@{row['username']})"
            lines.append(
                f"• <b>{html.escape(name)}</b> — {html.escape(_role_label(row['role']))}\n"
                f"ID: <code>{row['telegram_id']}</code>"
            )
    if not owner_ids and not staff_rows:
        lines.append("Пока нет сотрудников и владельцев.")
    lines.append(
        "\nДобавить: <code>/staff_add ID specialist</code> или <code>/staff_add ID admin</code>\n"
        "Удалить: <code>/staff_remove ID</code>\n\n"
        "👑 Владелец — полный контроль.\n"
        "🛡 Администратор — все обращения, ответы и статусы.\n"
        "🧩 Специалист — только назначенные ему обращения."
    )
    if callback.message:
        await _edit_callback_message(callback,
            "\n\n".join(lines),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🔄 Обновить", callback_data="owner:staff_list")],
                [InlineKeyboardButton(text="⬅️ Панель владельца", callback_data="owner:panel")],
            ]),
        )


@router.message(Command("staff_add"))
async def owner_add_staff(message: Message) -> None:
    if not await _is_owner(message.from_user.id):
        await message.answer("⛔ Эта команда доступна только владельцу.")
        return
    parts = (message.text or "").split()
    if len(parts) != 3 or not parts[1].isdigit() or parts[2] not in ("admin", "specialist"):
        await message.answer(
            "Формат: <code>/staff_add ID specialist</code> или <code>/staff_add ID admin</code>"
        )
        return
    user_id = int(parts[1])
    role = parts[2]
    if user_id in load_settings().owner_ids:
        await message.answer("Этот пользователь уже является владельцем через OWNER_IDS.")
        return
    pool = get_pool()
    await pool.execute(
        """INSERT INTO staff (telegram_id, role, added_by)
           VALUES ($1, $2, $3)
           ON CONFLICT (telegram_id) DO UPDATE SET role = EXCLUDED.role, added_by = EXCLUDED.added_by""",
        user_id, role, message.from_user.id,
    )
    await pool.execute(
        """INSERT INTO audit_logs (actor_id, action, details)
           VALUES ($1, 'staff_added',
                   jsonb_build_object('staff_id', $2::bigint, 'role', $3::text))""",
        message.from_user.id, user_id, role,
    )
    await message.answer(
        f"✅ Сотрудник <code>{user_id}</code> добавлен. Роль: <b>{_role_label(role)}</b>.\n"
        + ("Доступ ко всем обращениям." if role == "admin" else "Доступ только к назначенным обращениям.")
    )


@router.message(Command("staff_remove"))
async def owner_remove_staff(message: Message) -> None:
    if not await _is_owner(message.from_user.id):
        await message.answer("⛔ Эта команда доступна только владельцу.")
        return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Формат: <code>/staff_remove ID</code>")
        return
    user_id = int(parts[1])
    if user_id in load_settings().owner_ids:
        await message.answer("Нельзя удалить владельца, заданного через OWNER_IDS.")
        return
    pool = get_pool()
    active_count = await pool.fetchval(
        """SELECT COUNT(*) FROM tickets
           WHERE assigned_to = $1 AND status IN ('new', 'in_progress', 'waiting')""",
        user_id,
    )
    if active_count:
        await message.answer(
            f"Нельзя удалить сотрудника: за ним закреплено активных обращений — <b>{active_count}</b>. "
            "Сначала завершите их или переназначьте."
        )
        return
    removed = await pool.fetchval(
        "DELETE FROM staff WHERE telegram_id = $1 RETURNING telegram_id",
        user_id,
    )
    if removed is None:
        await message.answer("Такого сотрудника нет в списке.")
        return
    await pool.execute(
        """INSERT INTO audit_logs (actor_id, action, details)
           VALUES ($1, 'staff_removed', jsonb_build_object('staff_id', $2::bigint))""",
        message.from_user.id, user_id,
    )
    await message.answer(f"✅ Сотрудник <code>{user_id}</code> удалён из списка.")


@router.message(Command("reassign"))
async def owner_reassign_ticket(message: Message) -> None:
    if not await _is_owner(message.from_user.id):
        await message.answer("⛔ Эта команда доступна только владельцу.")
        return
    parts = (message.text or "").split()
    if len(parts) != 3 or not parts[1].isdigit() or not parts[2].isdigit():
        await message.answer("Формат: <code>/reassign TICKET_ID STAFF_ID</code>")
        return
    ticket_id = int(parts[1])
    staff_id = int(parts[2])
    pool = get_pool()
    is_staff = staff_id in load_settings().owner_ids or await pool.fetchval(
        "SELECT telegram_id FROM staff WHERE telegram_id = $1",
        staff_id,
    ) is not None
    if not is_staff:
        await message.answer("Новый ответственный не найден в списке сотрудников.")
        return

    async with pool.acquire() as conn:
        async with conn.transaction():
            ticket = await conn.fetchrow(
                "SELECT status, assigned_to, user_id FROM tickets WHERE id = $1 FOR UPDATE",
                ticket_id,
            )
            if ticket is None:
                await message.answer("Обращение не найдено.")
                return
            if ticket["status"] not in ("new", "in_progress", "waiting"):
                await message.answer("Переназначать можно только активные обращения.")
                return
            old_assignee = ticket["assigned_to"]
            old_status = ticket["status"]
            await conn.execute(
                """UPDATE tickets
                   SET assigned_to = $1, status = 'in_progress', updated_at = NOW()
                   WHERE id = $2""",
                staff_id, ticket_id,
            )
            if old_status != "in_progress":
                await conn.execute(
                    """INSERT INTO ticket_status_history
                       (ticket_id, old_status, new_status, changed_by)
                       VALUES ($1, $2, 'in_progress', $3)""",
                    ticket_id, old_status, message.from_user.id,
                )
            await conn.execute(
                """INSERT INTO audit_logs (actor_id, action, ticket_id, details)
                   VALUES ($1, 'ticket_reassigned', $2,
                           jsonb_build_object(
                               'old_assignee', $3::bigint,
                               'new_assignee', $4::bigint,
                               'old_status', $5::text,
                               'new_status', 'in_progress'
                           ))""",
                message.from_user.id, ticket_id, old_assignee, staff_id, old_status,
            )

    try:
        await _refresh_card(message.bot, ticket_id)
    except Exception:
        pass
    await notify_ticket_assignment(message.bot, ticket_id, ticket["user_id"], staff_id)
    try:
        await message.bot.send_message(
            staff_id,
            f"📨 Вам назначено обращение <b>#{ticket_id}</b>. Откройте STAFF-канал для просмотра карточки.",
        )
    except Exception:
        pass
    await message.answer(
        f"✅ Обращение <b>#{ticket_id}</b> переназначено сотруднику <code>{staff_id}</code>."
    )


@router.callback_query(F.data == "owner:feedback")
async def owner_feedback(callback: CallbackQuery) -> None:
    await callback.answer()
    if not await _is_owner(callback.from_user.id):
        if callback.message:
            await _edit_callback_message(callback,"⛔ Нет доступа.")
        return
    pool = get_pool()
    rows = await pool.fetch(
        """SELECT r.ticket_id, r.rating, r.comment, r.staff_id, r.created_at,
                  u.first_name, u.username
           FROM ticket_ratings r
           LEFT JOIN users u ON u.telegram_id = r.user_id
           ORDER BY r.created_at DESC LIMIT 10"""
    )
    lines = ["💬 <b>Отзывы пользователей KENT MOBILE</b>", ""]
    for row in rows:
        author = row["first_name"] or row["username"] or "Пользователь"
        if row["username"]:
            author += f" (@{row['username']})"
        comment = html.escape((row["comment"] or "Комментарий не оставлен")[:180])
        lines.append(
            f"Обращение <b>#{row['ticket_id']}</b> · {'⭐' * row['rating']}\n"
            f"Пользователь: {html.escape(author)}\n"
            f"Сотрудник: <code>{row['staff_id'] or 'не назначен'}</code>\n"
            f"{comment}"
        )
    if not rows:
        lines.append("Пока нет оценок.")
    if callback.message:
        await _edit_callback_message(callback,
            "\n\n".join(lines),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🔄 Обновить", callback_data="owner:feedback")],
                [InlineKeyboardButton(text="⬅️ Панель владельца", callback_data="owner:panel")],
            ]),
        )


@router.callback_query(F.data == "owner:health")
async def owner_technical_health(callback: CallbackQuery) -> None:
    await callback.answer()
    if not await _is_owner(callback.from_user.id):
        if callback.message:
            await _edit_callback_message(callback, "⛔ Нет доступа.")
        return
    try:
        text = await _technical_health_text(callback.bot)
    except Exception as exc:
        text = "🔴 Не удалось собрать технические показатели.\n" + html.escape(str(exc)[:180])
    if callback.message:
        await _edit_callback_message(
            callback,
            text,
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🔄 Обновить показатели", callback_data="owner:health")],
                [InlineKeyboardButton(text="⬅️ Панель владельца", callback_data="owner:panel")],
            ]),
        )


@router.callback_query(F.data == "owner:audit")
async def owner_audit_log(callback: CallbackQuery) -> None:
    await callback.answer()
    if not await _is_owner(callback.from_user.id):
        if callback.message:
            await _edit_callback_message(callback, "⛔ Нет доступа.")
        return
    rows = await get_pool().fetch(
        """SELECT actor_id, action, ticket_id, details::text AS details, created_at
           FROM audit_logs
           ORDER BY created_at DESC LIMIT 15"""
    )
    lines = [
        "📜 <b>Журнал действий KENT MOBILE</b>",
        "<i>Последние 15 событий · сначала новые</i>",
        "",
    ]
    for index, row in enumerate(rows):
        action = str(row["action"] or "")
        icon, title = _audit_action_label(action)
        stamp = row["created_at"].strftime("%d.%m.%Y · %H:%M")
        actor_label = "Пользователь" if action in ("ticket_rated", "ticket_rating_comment_added") else "Сотрудник / владелец"
        context = f"Обращение <b>#{row['ticket_id']}</b>" if row["ticket_id"] else "Без привязки к обращению"
        details = _audit_details_text(action, row["details"])
        entry = (
            f"{icon} <b>{html.escape(title)}</b>\n"
            f"🕒 {stamp}\n"
            f"👤 {actor_label}: <code>{row['actor_id']}</code>\n"
            f"📁 {context}"
        )
        if details:
            entry += "\n" + "\n".join(details)
        lines.append(entry)
        if index != len(rows) - 1:
            lines.append("━━━━━━━━━━━━━━")
    if not rows:
        lines.append("Пока событий нет.")
    if callback.message:
        await _edit_callback_message(
            callback,
            "\n\n".join(lines),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🔄 Обновить журнал", callback_data="owner:audit")],
                [InlineKeyboardButton(text="⬅️ Панель владельца", callback_data="owner:panel")],
            ]),
        )


@router.callback_query(F.data == "owner:backup")
async def owner_create_backup(callback: CallbackQuery) -> None:
    global _BACKUP_RUNNING
    await callback.answer()
    if not await _is_owner(callback.from_user.id):
        if callback.message:
            await _edit_callback_message(callback, "⛔ Создавать резервные копии может только владелец.")
        return
    if _BACKUP_RUNNING:
        if callback.message:
            await _edit_callback_message(callback, "⏳ Резервное копирование уже выполняется. Подождите завершения.")
        return

    script_path = Path(__file__).resolve().parent.parent / "scripts" / "backup_to_staff.py"
    if not script_path.is_file():
        if callback.message:
            await _edit_callback_message(callback, "❌ Не найден файл scripts/backup_to_staff.py.")
        return

    _BACKUP_RUNNING = True
    if callback.message:
        await _edit_callback_message(callback, "⏳ <b>Создаю резервную копию KENT MOBILE…</b>\nЭто может занять несколько минут.")

    try:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            str(script_path),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, _ = await asyncio.wait_for(process.communicate(), timeout=900)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
            result_text = "⌛ Создание копии превысило лимит времени (15 минут). Проверьте доступность базы данных."
        else:
            result_text = (
                "✅ <b>Зашифрованная резервная копия отправлена в закрытый STAFF-канал.</b>"
                if process.returncode == 0
                else "❌ <b>Не удалось создать зашифрованную резервную копию.</b> Проверьте логи Render."
            )
    except Exception:
        result_text = "❌ <b>Не удалось запустить резервное копирование.</b> Проверьте логи Render."
    finally:
        _BACKUP_RUNNING = False

    try:
        await get_pool().execute(
            """INSERT INTO audit_logs (actor_id, action, details)
               VALUES ($1, $2, jsonb_build_object('encrypted', TRUE, 'destination', 'staff'))""",
            callback.from_user.id,
            "backup_created" if "process" in locals() and process.returncode == 0 else "backup_failed",
        )
    except Exception:
        pass

    if callback.message:
        await _edit_callback_message(
            callback,
            result_text,
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🔄 Создать ещё раз", callback_data="owner:backup")],
                [InlineKeyboardButton(text="⬅️ Панель владельца", callback_data="owner:panel")],
            ]),
        )
