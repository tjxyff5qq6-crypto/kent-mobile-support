import html
from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from config import load_settings
from database.connection import get_pool

router = Router()
STATUS = {"new":"Новая","in_progress":"В работе","waiting":"Ожидает пользователя","resolved":"Решена","rejected":"Отклонена","closed":"Закрыта"}
FILTERS = {"all":"Все","new":"Новые","in_progress":"В работе","waiting":"Ожидают ответа","stale":"Без обновлений >24 ч","resolved":"Решённые","rejected":"Отклонённые","closed":"Закрытые"}

async def _owner(uid: int) -> bool:
    return uid in load_settings().owner_ids

async def _overview() -> str:
    p = get_pool()
    t = await p.fetchrow("""SELECT COUNT(*) total,
      COUNT(*) FILTER (WHERE status='new') new,
      COUNT(*) FILTER (WHERE status='in_progress') working,
      COUNT(*) FILTER (WHERE status='waiting') waiting,
      COUNT(*) FILTER (WHERE status='resolved') resolved,
      COUNT(*) FILTER (WHERE status='rejected') rejected,
      COUNT(*) FILTER (WHERE status='closed') closed,
      COUNT(*) FILTER (WHERE status IN ('new','in_progress','waiting') AND updated_at < NOW()-INTERVAL '24 hours') stale
      FROM tickets""")
    a = await p.fetchrow("""SELECT COUNT(*) FILTER (WHERE created_at >= NOW()-INTERVAL '24 hours') d1,
      COUNT(*) FILTER (WHERE created_at >= NOW()-INTERVAL '7 days') d7,
      COUNT(*) FILTER (WHERE status IN ('resolved','closed') AND updated_at >= NOW()-INTERVAL '7 days') done7
      FROM tickets""")
    r = await p.fetchrow("""WITH first_reply AS (
      SELECT t.id, EXTRACT(EPOCH FROM (MIN(m.created_at)-t.created_at)) seconds
      FROM tickets t JOIN ticket_messages m ON m.ticket_id=t.id AND m.sender_role <> 'user'
      GROUP BY t.id,t.created_at)
      SELECT ROUND(AVG(seconds)::numeric/60,1) minutes, COUNT(*) measured FROM first_reply WHERE seconds>=0""")
    rating = await p.fetchrow("SELECT ROUND(AVG(rating)::numeric,2) avg, COUNT(*) amount FROM ticket_ratings")
    team = await p.fetchrow("""SELECT COUNT(*) FILTER (WHERE status IN ('new','in_progress','waiting')) active,
      COUNT(DISTINCT assigned_to) FILTER (WHERE status IN ('new','in_progress','waiting')) people
      FROM tickets WHERE assigned_to IS NOT NULL""")
    team_members = await p.fetch("""SELECT t.assigned_to,
      COUNT(*) AS active_count,
      u.first_name, u.username
      FROM tickets t
      LEFT JOIN users u ON u.telegram_id=t.assigned_to
      WHERE t.status IN ('new','in_progress','waiting')
        AND t.assigned_to IS NOT NULL
      GROUP BY t.assigned_to, u.first_name, u.username
      ORDER BY active_count DESC, t.assigned_to""")
    return "\n".join([
      "📊 <b>Общая сводка KENT MOBILE</b>","","🎫 <b>Обращения</b>",
      f"Всего: <b>{t['total']}</b>",
      f"🆕 Новые: <b>{t['new']}</b> · 🛠 В работе: <b>{t['working']}</b>",
      f"⏳ Ожидают: <b>{t['waiting']}</b>",
      f"✅ Решены: <b>{t['resolved']}</b> · ❌ Отклонены: <b>{t['rejected']}</b>",
      f"🔒 Закрыты: <b>{t['closed']}</b>","","📈 <b>Динамика</b>",
      f"Создано за 24 часа: <b>{a['d1']}</b>",
      f"Создано за 7 дней: <b>{a['d7']}</b>",
      f"Решено/закрыто за 7 дней: <b>{a['done7']}</b>","","👥 <b>Команда</b>",
      f"Активных обращений у сотрудников: <b>{team['active']}</b>",
      f"Сотрудников с активными обращениями: <b>{team['people']}</b>",
      *([f"📌 <b>Загрузка сотрудников</b>"] +
        [f"• {html.escape(x['first_name'] or ('@'+x['username'] if x['username'] else 'Сотрудник'))} "
         f"({'@'+html.escape(x['username']) if x['username'] else 'ID '+str(x['assigned_to'])}) — "
         f"<b>{x['active_count']}</b> активн. обращ."
         for x in team_members] if team_members else ["📌 Сейчас нет сотрудников с активными обращениями."]),
      "","⏱ <b>Качество</b>",
      (f"Среднее время первого ответа: <b>{r['minutes']} мин.</b> (измерено по {r['measured']} заявкам)"
       if r["minutes"] is not None else "Среднее время первого ответа: <i>пока нет данных</i>"),
      (f"Средняя оценка: <b>{rating['avg']}/5</b> · оценок: <b>{rating['amount']}</b>"
       if rating["avg"] is not None else "Средняя оценка: <i>пока нет оценок</i>"),
      "","⚠️ <b>Требуют внимания</b>",
      f"Активных без обновлений более 24 часов: <b>{t['stale']}</b>"
    ])

@router.callback_query(F.data == "owner:overview")
async def owner_overview(c: CallbackQuery):
    await c.answer()
    if not await _owner(c.from_user.id):
        if c.message: await c.message.edit_text("⛔ Нет доступа.")
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[
      [InlineKeyboardButton(text="🔄 Обновить",callback_data="owner:overview")],
      [InlineKeyboardButton(text="🎫 К обращениям",callback_data="owner:tickets:all:0")],
      [InlineKeyboardButton(text="⬅️ Панель владельца",callback_data="owner:panel")]])
    if c.message: await c.message.edit_text(await _overview(),reply_markup=kb)

def _list_kb(filt: str,page: int,rows):
    buttons=[]
    for x in rows:
        label=f"#{x['id']} · {STATUS.get(x['status'],x['status'])} · {x['subject']}"
        buttons.append([InlineKeyboardButton(text=label[:62],callback_data=f"owner:ticket:{x['id']}:{filt}:{page}")])
    buttons.append([
      InlineKeyboardButton(text="⬅️",callback_data=f"owner:tickets:{filt}:{max(0,page-1)}"),
      InlineKeyboardButton(text=f"Стр. {page+1}",callback_data="owner:noop"),
      InlineKeyboardButton(text="➡️",callback_data=f"owner:tickets:{filt}:{page+1}")])
    buttons.extend([
      [InlineKeyboardButton(text="Все",callback_data="owner:tickets:all:0"),
       InlineKeyboardButton(text="🆕 Новые",callback_data="owner:tickets:new:0")],
      [InlineKeyboardButton(text="🛠 В работе",callback_data="owner:tickets:in_progress:0"),
       InlineKeyboardButton(text="⏳ Ожидают",callback_data="owner:tickets:waiting:0")],
      [InlineKeyboardButton(text="⚠️ >24 ч.",callback_data="owner:tickets:stale:0"),
       InlineKeyboardButton(text="✅ Решённые",callback_data="owner:tickets:resolved:0")],
      [InlineKeyboardButton(text="❌ Отклонённые",callback_data="owner:tickets:rejected:0"),
       InlineKeyboardButton(text="🔒 Закрытые",callback_data="owner:tickets:closed:0")],
      [InlineKeyboardButton(text="🔄 Обновить",callback_data=f"owner:tickets:{filt}:{page}"),
       InlineKeyboardButton(text="🔎 Поиск",callback_data="owner:ticket_search_help")],
      [InlineKeyboardButton(text="⬅️ Панель владельца",callback_data="owner:panel")]
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)

async def _ticket_list(filt: str,page: int):
    if filt not in FILTERS: filt="all"
    page=max(0,page); p=get_pool()
    base="""SELECT t.id,t.subject,t.status,t.created_at,t.updated_at,t.assigned_to,
      u.first_name,u.username FROM tickets t LEFT JOIN users u ON u.telegram_id=t.user_id"""
    if filt in ("new","in_progress","waiting","resolved","rejected","closed"):
        rows=await p.fetch(base+" WHERE t.status=$1 ORDER BY t.updated_at ASC LIMIT 8 OFFSET $2",filt,page*8)
        count=await p.fetchval("SELECT COUNT(*) FROM tickets WHERE status=$1",filt)
    elif filt=="stale":
        clause=" WHERE t.status IN ('new','in_progress','waiting') AND t.updated_at<NOW()-INTERVAL '24 hours'"
        rows=await p.fetch(base+clause+" ORDER BY t.updated_at ASC LIMIT 8 OFFSET $1",page*8)
        count=await p.fetchval("SELECT COUNT(*) FROM tickets"+clause)
    else:
        rows=await p.fetch(base+" ORDER BY CASE WHEN t.status IN ('new','in_progress','waiting') THEN 0 ELSE 1 END,t.updated_at ASC LIMIT 8 OFFSET $1",page*8)
        count=await p.fetchval("SELECT COUNT(*) FROM tickets")
    if not rows and page>0: return await _ticket_list(filt,page-1)
    lines=[f"🎫 <b>Обращения · {FILTERS[filt]}</b>",f"Найдено: <b>{count}</b> · Страница: <b>{page+1}</b>",""]
    for x in rows:
        who=x["first_name"] or ("@"+x["username"] if x["username"] else "Пользователь")
        assigned=f"<code>{x['assigned_to']}</code>" if x["assigned_to"] else "не назначен"
        hours=max(0,int((x["updated_at"]-x["created_at"]).total_seconds()//3600))
        lines.append(f"#{x['id']} · <b>{STATUS.get(x['status'],x['status'])}</b>\n{html.escape(who)} · ответственный: {assigned}\nОбновлено: {x['updated_at'].strftime('%d.%m %H:%M')} · возраст: {hours} ч.")
    if not rows: lines.append("В этой категории обращений нет.")
    return "\n\n".join(lines),rows,page

@router.callback_query(F.data.startswith("owner:tickets:"))
async def owner_tickets(c: CallbackQuery):
    await c.answer()
    if not await _owner(c.from_user.id):
        if c.message: await c.message.edit_text("⛔ Нет доступа.")
        return
    parts=(c.data or "").split(":")
    try: filt,page=parts[2],int(parts[3])
    except (IndexError,ValueError): filt,page="all",0
    text,rows,page=await _ticket_list(filt,page)
    if c.message: await c.message.edit_text(text,reply_markup=_list_kb(filt,page,rows))

@router.callback_query(F.data=="owner:noop")
async def owner_noop(c: CallbackQuery):
    await c.answer()

@router.callback_query(F.data=="owner:ticket_search_help")
async def owner_search_help(c: CallbackQuery):
    await c.answer("Отправьте команду /ticket НОМЕР",show_alert=True)

@router.message(Command("ticket"))
async def owner_ticket_search(m: Message):
    if not await _owner(m.from_user.id):
        await m.answer("⛔ Команда доступна только владельцу."); return
    parts=(m.text or "").split(maxsplit=1)
    if len(parts)!=2 or not parts[1].isdigit():
        await m.answer("Формат: <code>/ticket НОМЕР</code>"); return
    ticket_id=int(parts[1])
    await m.answer(await _ticket_detail(ticket_id),reply_markup=_detail_kb(ticket_id,"all",0))

def _detail_kb(ticket_id: int,filt: str,page: int):
    return InlineKeyboardMarkup(inline_keyboard=[
      [InlineKeyboardButton(text="🙋 Взять в работу",callback_data=f"staff:take:{ticket_id}")],
      [InlineKeyboardButton(text="⏳ Ждём пользователя",callback_data=f"staff:status:{ticket_id}:waiting"),
       InlineKeyboardButton(text="✅ Решено",callback_data=f"staff:status:{ticket_id}:resolved")],
      [InlineKeyboardButton(text="❌ Отклонить",callback_data=f"staff:status:{ticket_id}:rejected"),
       InlineKeyboardButton(text="🔒 Закрыть",callback_data=f"staff:status:{ticket_id}:closed")],
      [InlineKeyboardButton(text="✉️ Ответить",callback_data=f"staff:reply:{ticket_id}")],
      [InlineKeyboardButton(text="⬅️ К списку",callback_data=f"owner:tickets:{filt}:{page}")]])

async def _ticket_detail(ticket_id: int):
    p=get_pool()
    x=await p.fetchrow("""SELECT t.*,u.first_name,u.username,u.game_nick,
      s.first_name staff_name,s.username staff_username FROM tickets t
      LEFT JOIN users u ON u.telegram_id=t.user_id
      LEFT JOIN users s ON s.telegram_id=t.assigned_to WHERE t.id=$1""",ticket_id)
    if not x: return f"❌ Обращение #{ticket_id} не найдено."
    msgs=await p.fetch("SELECT sender_role,body,created_at FROM ticket_messages WHERE ticket_id=$1 ORDER BY created_at DESC LIMIT 5",ticket_id)
    hist=await p.fetch("SELECT old_status,new_status,created_at FROM ticket_status_history WHERE ticket_id=$1 ORDER BY created_at DESC LIMIT 5",ticket_id)
    who=x["first_name"] or ("@"+x["username"] if x["username"] else "Пользователь")
    staff=x["staff_name"] or ("@"+x["staff_username"] if x["staff_username"] else "не назначен")
    lines=[f"📨 <b>Обращение #{x['id']}</b>",f"Категория: <b>{html.escape(x['category'])}</b>",
      f"Тема: <b>{html.escape(x['subject'])}</b>",f"Статус: <b>{STATUS.get(x['status'],x['status'])}</b>",
      f"Пользователь: {html.escape(who)} · <code>{x['user_id']}</code>",
      f"Игровой ник: <b>{html.escape(x['game_nick'] or 'не указан')}</b>",
      f"Ответственный: {html.escape(staff)}"+(f" · <code>{x['assigned_to']}</code>" if x["assigned_to"] else ""),
      f"Создано: {x['created_at'].strftime('%d.%m.%Y %H:%M')} · обновлено: {x['updated_at'].strftime('%d.%m.%Y %H:%M')}","",
      "<b>Описание</b>",html.escape(x["description"][:1500]),"","<b>Последние сообщения</b>"]
    for m in reversed(msgs):
        body=(m["body"] or "[вложение]").strip()
        lines.append(f"• {m['created_at'].strftime('%d.%m %H:%M')} · {html.escape(m['sender_role'])}: {html.escape(body[:250])}")
    if not msgs: lines.append("Сообщений пока нет.")
    lines.append(""); lines.append("<b>История статусов</b>")
    for h in hist:
        old=STATUS.get(h["old_status"],h["old_status"] or "—")
        new=STATUS.get(h["new_status"],h["new_status"])
        lines.append(f"• {h['created_at'].strftime('%d.%m %H:%M')}: {old} → {new}")
    if not hist: lines.append("Истории изменений пока нет.")
    return "\n".join(lines)

@router.callback_query(F.data.startswith("owner:ticket:"))
async def owner_ticket_detail(c: CallbackQuery):
    await c.answer()
    if not await _owner(c.from_user.id):
        if c.message: await c.message.edit_text("⛔ Нет доступа.")
        return
    parts=(c.data or "").split(":")
    try: ticket_id,filt,page=int(parts[2]),parts[3],int(parts[4])
    except (IndexError,ValueError): return
    if c.message: await c.message.edit_text(await _ticket_detail(ticket_id),reply_markup=_detail_kb(ticket_id,filt,page))
