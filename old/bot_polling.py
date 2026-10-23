"""Бот записи к мастеру по бровям (Lii.vveta Brows)."""
import asyncio
import html
import logging
import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone, date, time

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup,
                           KeyboardButton, Message, ReplyKeyboardMarkup, ReplyKeyboardRemove)
from dotenv import load_dotenv

load_dotenv()
TOKEN = os.environ["BOT_TOKEN"]
MASTER_CODE = os.environ["MASTER_CODE"]
DB_PATH = os.environ.get("DB_PATH", os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot.db"))

TZ = timezone(timedelta(hours=3))  # Минск
WORK_START, WORK_END = time(11, 0), time(21, 0)
GAP = timedelta(minutes=15)       # перерыв между клиентками
STEP = timedelta(minutes=15)      # шаг сетки времени
DAYS_AHEAD = 30
CHANGE_LIMIT = timedelta(hours=12)
MIN_LEAD = timedelta(hours=1)     # нельзя записаться менее чем за час

SERVICES = {
    "full": ("Ламинирование + окрашивание + коррекция (воск/пинцет)", 40, 40),
    "lam2": ("Ламинирование + коррекция или окрашивание", 40, 35),
    "cor_col": ("Коррекция + окрашивание", 30, 35),
    "cor": ("Коррекция (воск/пинцет, прореживание бесплатно)", 15, 15),
    "hair": ("Удаление нежелательных волосков (над губой / межбровка / подбородок)", 5, 5),
}
WEEKDAYS = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
STATUS_RU = {"pending": "⏳ ждёт подтверждения", "confirmed": "✅ подтверждена"}

# ---------- база ----------
db = sqlite3.connect(DB_PATH)
db.row_factory = sqlite3.Row
db.executescript("""
CREATE TABLE IF NOT EXISTS bookings(
  id INTEGER PRIMARY KEY, user_id INTEGER, service TEXT, start TEXT, dur INTEGER,
  name TEXT, phone TEXT, comment TEXT, status TEXT,
  rem24 INTEGER DEFAULT 0, rem2 INTEGER DEFAULT 0, created TEXT);
CREATE TABLE IF NOT EXISTS blocks(id INTEGER PRIMARY KEY, start TEXT, end TEXT);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
""")
db.commit()


def now() -> datetime:
    return datetime.now(TZ).replace(tzinfo=None, second=0, microsecond=0)


def get_master() -> int | None:
    r = db.execute("SELECT value FROM settings WHERE key='master'").fetchone()
    return int(r["value"]) if r else None


def is_master(uid: int) -> bool:
    return uid == get_master()


def busy_intervals(d: date, exclude_id: int | None = None):
    lo, hi = datetime.combine(d, time(0)), datetime.combine(d, time(0)) + timedelta(days=1)
    res = []
    for b in db.execute("SELECT id,start,dur FROM bookings WHERE status IN ('pending','confirmed') "
                        "AND start>=? AND start<?", (lo.isoformat(), hi.isoformat())):
        if b["id"] == exclude_id:
            continue
        s = datetime.fromisoformat(b["start"])
        res.append((s - GAP, s + timedelta(minutes=b["dur"]) + GAP))
    for bl in db.execute("SELECT start,end FROM blocks WHERE end>? AND start<?", (lo.isoformat(), hi.isoformat())):
        res.append((datetime.fromisoformat(bl["start"]), datetime.fromisoformat(bl["end"])))
    return res


def free_slots(d: date, dur: int, exclude_id: int | None = None):
    busy = busy_intervals(d, exclude_id)
    t, end = datetime.combine(d, WORK_START), datetime.combine(d, WORK_END)
    earliest = now() + MIN_LEAD
    out = []
    while t + timedelta(minutes=dur) <= end:
        e = t + timedelta(minutes=dur)
        if t >= earliest and all(e <= bs or t >= be for bs, be in busy):
            out.append(t)
        t += STEP
    return out


def fmt_dt(dt: datetime) -> str:
    return f"{WEEKDAYS[dt.weekday()]} {dt:%d.%m} в {dt:%H:%M}"


def booking_text(b, for_master=False) -> str:
    name, dur, price = SERVICES.get(b["service"], (b["service"], b["dur"], 0))
    s = (f"<b>{name}</b>\n🗓 {fmt_dt(datetime.fromisoformat(b['start']))} ({b['dur']} мин)\n"
         f"💰 {price} BYN\nСтатус: {STATUS_RU.get(b['status'], b['status'])}")
    if for_master:
        s += f"\n👤 {html.escape(b['name'])}, 📞 {html.escape(b['phone'])}"
        if b["comment"]:
            s += f"\n💬 {html.escape(b['comment'])}"
    return s


# ---------- клавиатуры ----------
def main_kb(uid: int):
    rows = [[KeyboardButton(text="📝 Записаться")], [KeyboardButton(text="📋 Мои записи"),
                                                    KeyboardButton(text="💰 Услуги и цены")]]
    if is_master(uid):
        rows.append([KeyboardButton(text="👩‍🎨 Меню мастера")])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def services_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"{n} — {p} BYN, {d} мин", callback_data=f"svc:{k}")]
        for k, (n, d, p) in SERVICES.items()])


def dates_kb(dur: int, prefix: str, exclude_id: int | None = None):
    today = now().date()
    btns = []
    for i in range(DAYS_AHEAD + 1):
        d = today + timedelta(days=i)
        if free_slots(d, dur, exclude_id):
            btns.append(InlineKeyboardButton(text=f"{WEEKDAYS[d.weekday()]} {d:%d.%m}",
                                             callback_data=f"{prefix}:{d.isoformat()}"))
    rows = [btns[i:i + 4] for i in range(0, len(btns), 4)]
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


def times_kb(d: date, dur: int, prefix: str, back: str, exclude_id: int | None = None):
    slots = free_slots(d, dur, exclude_id)
    btns = [InlineKeyboardButton(text=f"{t:%H:%M}", callback_data=f"{prefix}:{t:%Y-%m-%dT%H:%M}") for t in slots]
    rows = [btns[i:i + 4] for i in range(0, len(btns), 4)]
    rows.append([InlineKeyboardButton(text="⬅️ Другая дата", callback_data=back)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ---------- состояния ----------
class Book(StatesGroup):
    name = State()
    phone = State()
    comment = State()
    confirm = State()


class Master(StatesGroup):
    close_day = State()
    open_day = State()
    close_hours = State()
    view_day = State()


router = Router()
bot: Bot


@router.message(CommandStart())
async def start(m: Message, state: FSMContext):
    await state.clear()
    await m.answer("Здравствуйте! 👋 Это бот записи к мастеру по бровям <b>Lii.vveta Brows</b>.\n"
                   "Выберите, что нужно, в меню ниже.", reply_markup=main_kb(m.from_user.id))


@router.message(F.text == f"/master {MASTER_CODE}")
async def become_master(m: Message, state: FSMContext):
    await state.clear()
    db.execute("INSERT OR REPLACE INTO settings VALUES('master',?)", (str(m.from_user.id),))
    db.commit()
    await m.answer("Готово! Теперь вы мастер: сюда будут приходить заявки.", reply_markup=main_kb(m.from_user.id))


@router.message(F.text == "💰 Услуги и цены")
async def prices(m: Message):
    lines = [f"• {n} — <b>{p} BYN</b>, {d} мин" for n, d, p in SERVICES.values()]
    await m.answer("Услуги:\n\n" + "\n".join(lines) + "\n\nЧасы работы: ежедневно 11:00–21:00")


# ---------- запись клиента ----------
@router.message(F.text == "📝 Записаться")
async def book_start(m: Message, state: FSMContext):
    await state.clear()
    await m.answer("Выберите услугу:", reply_markup=services_kb())


@router.callback_query(F.data.startswith("svc:"))
async def book_service(c: CallbackQuery, state: FSMContext):
    key = c.data[4:]
    await state.clear()
    await state.update_data(service=key)
    kb = dates_kb(SERVICES[key][1], "day")
    await c.message.edit_text(f"<b>{SERVICES[key][0]}</b>\nВыберите дату:" if kb else
                              "К сожалению, свободных дат нет. Напишите мастеру напрямую.", reply_markup=kb)
    await c.answer()


@router.callback_query(F.data.startswith("day:"))
async def book_day(c: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    if "service" not in data:
        return await c.answer("Начните запись заново", show_alert=True)
    d = date.fromisoformat(c.data[4:])
    await c.message.edit_text(f"{WEEKDAYS[d.weekday()]} {d:%d.%m}. Выберите время:",
                              reply_markup=times_kb(d, SERVICES[data["service"]][1], "tm", f"svc:{data['service']}"))
    await c.answer()


@router.callback_query(F.data.startswith("tm:"))
async def book_time(c: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    if "service" not in data:
        return await c.answer("Начните запись заново", show_alert=True)
    await state.update_data(start=c.data[3:])
    await c.message.edit_text(f"Время: {fmt_dt(datetime.fromisoformat(c.data[3:]))}")
    last = db.execute("SELECT name,phone FROM bookings WHERE user_id=? ORDER BY id DESC LIMIT 1",
                      (c.from_user.id,)).fetchone()
    if last:
        await state.update_data(name=last["name"], phone=last["phone"])
        await state.set_state(Book.comment)
        await c.message.answer(f"Записываю на имя {last['name']}, тел. {last['phone']}.\n"
                               "Есть комментарий для мастера? Напишите его или нажмите «Без комментария».",
                               reply_markup=skip_kb())
    else:
        await state.set_state(Book.name)
        await c.message.answer("Как вас зовут?")
    await c.answer()


def skip_kb():
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="Без комментария")]], resize_keyboard=True)


@router.message(Book.name, F.text)
async def book_name(m: Message, state: FSMContext):
    await state.update_data(name=m.text.strip()[:60])
    await state.set_state(Book.phone)
    await m.answer("Ваш номер телефона? Можно нажать кнопку ниже.", reply_markup=ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="📱 Отправить мой номер", request_contact=True)]], resize_keyboard=True))


@router.message(Book.phone)
async def book_phone(m: Message, state: FSMContext):
    phone = m.contact.phone_number if m.contact else (m.text or "").strip()
    if len(re.sub(r"\D", "", phone)) < 7:
        return await m.answer("Похоже, номер неполный. Введите, например: +375 29 123-45-67")
    await state.update_data(phone=phone)
    await state.set_state(Book.comment)
    await m.answer("Есть комментарий для мастера? Напишите его или нажмите «Без комментария».", reply_markup=skip_kb())


@router.message(Book.comment, F.text)
async def book_comment(m: Message, state: FSMContext):
    comment = "" if m.text == "Без комментария" else m.text.strip()[:300]
    await state.update_data(comment=comment)
    d = await state.get_data()
    n, dur, p = SERVICES[d["service"]]
    await state.set_state(Book.confirm)
    await m.answer("Проверьте запись:", reply_markup=main_kb(m.from_user.id))
    await m.answer(f"<b>{n}</b>\n🗓 {fmt_dt(datetime.fromisoformat(d['start']))}\n💰 {p} BYN\n"
                   f"👤 {html.escape(d['name'])}, 📞 {html.escape(d['phone'])}" + (f"\n💬 {html.escape(comment)}" if comment else ""),
                   reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                       InlineKeyboardButton(text="✅ Записаться", callback_data="ok"),
                       InlineKeyboardButton(text="❌ Отмена", callback_data="no")]]))


@router.callback_query(Book.confirm, F.data == "no")
async def book_no(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.message.edit_text("Запись отменена.")
    await c.answer()


@router.callback_query(Book.confirm, F.data == "ok")
async def book_ok(c: CallbackQuery, state: FSMContext):
    d = await state.get_data()
    await state.clear()
    start = datetime.fromisoformat(d["start"])
    dur = SERVICES[d["service"]][1]
    if start not in free_slots(start.date(), dur):
        await c.message.edit_text("Увы, это время только что заняли. Выберите другое: «📝 Записаться».")
        return await c.answer()
    cur = db.execute("INSERT INTO bookings(user_id,service,start,dur,name,phone,comment,status,created) "
                     "VALUES(?,?,?,?,?,?,?,'pending',?)",
                     (c.from_user.id, d["service"], d["start"], dur, d["name"], d["phone"], d["comment"],
                      now().isoformat()))
    db.commit()
    await c.message.edit_text("Заявка отправлена мастеру ✨\nКак только она подтвердит запись, я пришлю сообщение.")
    await c.answer()
    await notify_master(cur.lastrowid, "🆕 Новая заявка")


async def notify_master(bid: int, title: str):
    mid = get_master()
    if not mid:
        return
    b = db.execute("SELECT * FROM bookings WHERE id=?", (bid,)).fetchone()
    kb = None
    if b["status"] == "pending":
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="✅ Подтвердить", callback_data=f"acc:{bid}"),
            InlineKeyboardButton(text="❌ Отклонить", callback_data=f"rej:{bid}")]])
    try:
        await bot.send_message(mid, f"{title}\n\n{booking_text(b, True)}", reply_markup=kb)
    except Exception as e:
        logging.warning("master notify failed: %s", e)


async def tell_client(uid: int, text: str):
    try:
        await bot.send_message(uid, text)
    except Exception as e:
        logging.warning("client notify failed: %s", e)


# ---------- мастер: подтверждение ----------
@router.callback_query(F.data.startswith(("acc:", "rej:", "mcan:")))
async def master_decide(c: CallbackQuery):
    if not is_master(c.from_user.id):
        return await c.answer("Только для мастера", show_alert=True)
    act, bid = c.data.split(":")
    b = db.execute("SELECT * FROM bookings WHERE id=?", (int(bid),)).fetchone()
    if not b or b["status"] not in ("pending", "confirmed"):
        await c.message.edit_reply_markup(reply_markup=None)
        return await c.answer("Запись уже неактуальна", show_alert=True)
    when = fmt_dt(datetime.fromisoformat(b["start"]))
    svc = SERVICES.get(b["service"], (b["service"],))[0]
    if act == "acc":
        db.execute("UPDATE bookings SET status='confirmed' WHERE id=?", (b["id"],))
        await tell_client(b["user_id"], f"✅ Ваша запись подтверждена!\n{svc}\n🗓 {when}\nЖдём вас 💕")
        mark = "✅ Подтверждено"
    else:
        db.execute("UPDATE bookings SET status=? WHERE id=?",
                   ("rejected" if act == "rej" else "cancelled", b["id"]))
        await tell_client(b["user_id"], f"😔 К сожалению, мастер {'не может принять' if act == 'rej' else 'отменила'} "
                                        f"запись на {when}.\nВыберите другое время: «📝 Записаться».")
        mark = "❌ Отклонено" if act == "rej" else "❌ Отменено"
    db.commit()
    await c.message.edit_text(c.message.html_text + f"\n\n<b>{mark}</b>")
    await c.answer()


# ---------- клиент: мои записи ----------
@router.message(F.text == "📋 Мои записи")
async def my_bookings(m: Message, state: FSMContext):
    await state.clear()
    rows = db.execute("SELECT * FROM bookings WHERE user_id=? AND status IN ('pending','confirmed') AND start>=? "
                      "ORDER BY start", (m.from_user.id, now().isoformat())).fetchall()
    if not rows:
        return await m.answer("У вас нет предстоящих записей.")
    for b in rows:
        await m.answer(booking_text(b), reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🔁 Перенести", callback_data=f"mv:{b['id']}"),
            InlineKeyboardButton(text="❌ Отменить", callback_data=f"cc:{b['id']}")]]))


def own_changeable(c: CallbackQuery, bid: str):
    b = db.execute("SELECT * FROM bookings WHERE id=? AND user_id=? AND status IN ('pending','confirmed')",
                   (int(bid), c.from_user.id)).fetchone()
    if not b:
        return None, "Запись не найдена"
    if datetime.fromisoformat(b["start"]) - now() < CHANGE_LIMIT:
        return None, "Менее чем за 12 часов изменить запись в боте нельзя — напишите мастеру напрямую."
    return b, None


@router.callback_query(F.data.startswith("cc:"))
async def client_cancel(c: CallbackQuery):
    b, err = own_changeable(c, c.data[3:])
    if err:
        return await c.answer(err, show_alert=True)
    await c.message.edit_reply_markup(reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Да, отменить", callback_data=f"ccy:{b['id']}"),
        InlineKeyboardButton(text="Нет", callback_data="noop")]]))
    await c.answer()


@router.callback_query(F.data == "noop")
async def noop(c: CallbackQuery):
    await c.message.edit_reply_markup(reply_markup=None)
    await c.answer()


@router.callback_query(F.data.startswith("ccy:"))
async def client_cancel_yes(c: CallbackQuery):
    b, err = own_changeable(c, c.data[4:])
    if err:
        return await c.answer(err, show_alert=True)
    db.execute("UPDATE bookings SET status='cancelled' WHERE id=?", (b["id"],))
    db.commit()
    await c.message.edit_text("Запись отменена.")
    await c.answer()
    await notify_master(b["id"], "🚫 Клиентка отменила запись")


@router.callback_query(F.data.startswith("mv:"))
async def client_move(c: CallbackQuery):
    b, err = own_changeable(c, c.data[3:])
    if err:
        return await c.answer(err, show_alert=True)
    kb = dates_kb(b["dur"], f"mvd:{b['id']}", b["id"])
    await c.message.edit_text("Выберите новую дату:" if kb else "Свободных дат нет.", reply_markup=kb)
    await c.answer()


@router.callback_query(F.data.startswith("mvd:"))
async def client_move_day(c: CallbackQuery):
    _, bid, ds = c.data.split(":", 2)
    b, err = own_changeable(c, bid)
    if err:
        return await c.answer(err, show_alert=True)
    d = date.fromisoformat(ds)
    await c.message.edit_text(f"{WEEKDAYS[d.weekday()]} {d:%d.%m}. Выберите время:",
                              reply_markup=times_kb(d, b["dur"], f"mvt:{bid}", f"mv:{bid}", b["id"]))
    await c.answer()


@router.callback_query(F.data.startswith("mvt:"))
async def client_move_time(c: CallbackQuery):
    _, bid, ts = c.data.split(":", 2)
    b, err = own_changeable(c, bid)
    if err:
        return await c.answer(err, show_alert=True)
    start = datetime.fromisoformat(ts)
    if start not in free_slots(start.date(), b["dur"], b["id"]):
        return await c.answer("Это время уже заняли, выберите другое", show_alert=True)
    old = fmt_dt(datetime.fromisoformat(b["start"]))
    db.execute("UPDATE bookings SET start=?, status='pending', rem24=0, rem2=0 WHERE id=?", (ts, b["id"]))
    db.commit()
    await c.message.edit_text(f"Запрос на перенос отправлен мастеру: {fmt_dt(start)}.\nЖдите подтверждения.")
    await c.answer()
    await notify_master(b["id"], f"🔁 Перенос записи (было: {old})")


# ---------- меню мастера ----------
def master_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📅 Сегодня", callback_data="m:today"),
         InlineKeyboardButton(text="📅 Завтра", callback_data="m:tomorrow")],
        [InlineKeyboardButton(text="🗓 Неделя", callback_data="m:week"),
         InlineKeyboardButton(text="🔎 На дату", callback_data="m:date")],
        [InlineKeyboardButton(text="⏳ Ждут подтверждения", callback_data="m:pending")],
        [InlineKeyboardButton(text="🚫 Закрыть день", callback_data="m:close"),
         InlineKeyboardButton(text="⏱ Закрыть часы", callback_data="m:hours")],
        [InlineKeyboardButton(text="🔓 Открыть день/часы", callback_data="m:open")]])


@router.message(F.text == "👩‍🎨 Меню мастера")
async def master_menu(m: Message, state: FSMContext):
    if not is_master(m.from_user.id):
        return
    await state.clear()
    await m.answer("Меню мастера:", reply_markup=master_kb())


async def send_list(chat: int, lo: datetime, hi: datetime, title: str, only_pending=False):
    q = "SELECT * FROM bookings WHERE start>=? AND start<? AND status IN " + \
        ("('pending')" if only_pending else "('pending','confirmed')") + " ORDER BY start"
    rows = db.execute(q, (lo.isoformat(), hi.isoformat())).fetchall()
    blocks = db.execute("SELECT * FROM blocks WHERE end>? AND start<? ORDER BY start",
                        (lo.isoformat(), hi.isoformat())).fetchall()
    await bot.send_message(chat, f"<b>{title}</b>: записей {len(rows)}" + "".join(
        f"\n🚫 закрыто {datetime.fromisoformat(x['start']):%d.%m %H:%M}–{datetime.fromisoformat(x['end']):%H:%M}"
        for x in blocks))
    for b in rows:
        btns = [InlineKeyboardButton(text="❌ Отменить запись", callback_data=f"mcan:{b['id']}")]
        if b["status"] == "pending":
            btns = [InlineKeyboardButton(text="✅ Подтвердить", callback_data=f"acc:{b['id']}"),
                    InlineKeyboardButton(text="❌ Отклонить", callback_data=f"rej:{b['id']}")]
        await bot.send_message(chat, booking_text(b, True), reply_markup=InlineKeyboardMarkup(inline_keyboard=[btns]))


def parse_date(s: str) -> date | None:
    m = re.fullmatch(r"\s*(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?\s*", s)
    if not m:
        return None
    d, mo, y = int(m[1]), int(m[2]), m[3]
    today = now().date()
    year = (int(y) + 2000 if len(y) == 2 else int(y)) if y else today.year
    try:
        res = date(year, mo, d)
    except ValueError:
        return None
    if not y and res < today - timedelta(days=1):
        res = res.replace(year=year + 1)
    return res


@router.callback_query(F.data.startswith("m:"))
async def master_actions(c: CallbackQuery, state: FSMContext):
    if not is_master(c.from_user.id):
        return await c.answer()
    act = c.data[2:]
    today = datetime.combine(now().date(), time(0))
    await c.answer()
    if act == "today":
        await send_list(c.from_user.id, today, today + timedelta(days=1), "Сегодня")
    elif act == "tomorrow":
        await send_list(c.from_user.id, today + timedelta(days=1), today + timedelta(days=2), "Завтра")
    elif act == "week":
        await send_list(c.from_user.id, today, today + timedelta(days=7), "Ближайшие 7 дней")
    elif act == "pending":
        await send_list(c.from_user.id, today, today + timedelta(days=400), "Ждут подтверждения", True)
    elif act == "date":
        await state.set_state(Master.view_day)
        await c.message.answer("Напишите дату, например 25.10")
    elif act == "close":
        await state.set_state(Master.close_day)
        await c.message.answer("Какой день закрыть? Напишите дату, например 25.10")
    elif act == "hours":
        await state.set_state(Master.close_hours)
        await c.message.answer("Напишите дату и часы, например: 25.10 14:00-16:00")
    elif act == "open":
        await state.set_state(Master.open_day)
        await c.message.answer("Какой день открыть (снять все закрытия)? Напишите дату, например 25.10")


@router.message(Master.view_day, F.text)
async def m_view_day(m: Message, state: FSMContext):
    d = parse_date(m.text)
    if not d:
        return await m.answer("Не поняла дату. Пример: 25.10")
    await state.clear()
    lo = datetime.combine(d, time(0))
    await send_list(m.from_user.id, lo, lo + timedelta(days=1), f"{WEEKDAYS[d.weekday()]} {d:%d.%m}")


def add_block(s: datetime, e: datetime) -> int:
    db.execute("INSERT INTO blocks(start,end) VALUES(?,?)", (s.isoformat(), e.isoformat()))
    db.commit()
    return db.execute("SELECT COUNT(*) FROM bookings WHERE status IN ('pending','confirmed') AND start<? AND "
                      "datetime(start, '+'||dur||' minutes')>?", (e.isoformat(), s.isoformat())).fetchone()[0]


@router.message(Master.close_day, F.text)
async def m_close_day(m: Message, state: FSMContext):
    d = parse_date(m.text)
    if not d:
        return await m.answer("Не поняла дату. Пример: 25.10")
    await state.clear()
    n = add_block(datetime.combine(d, time(0)), datetime.combine(d, time(0)) + timedelta(days=1))
    await m.answer(f"День {d:%d.%m} закрыт для записи." +
                   (f"\n⚠️ На этот день уже есть записей: {n}. Их можно отменить через «🔎 На дату»." if n else ""))


@router.message(Master.close_hours, F.text)
async def m_close_hours(m: Message, state: FSMContext):
    x = re.fullmatch(r"\s*(\S+)\s+(\d{1,2})[:.](\d{2})\s*[-–]\s*(\d{1,2})[:.](\d{2})\s*", m.text)
    d = parse_date(x[1]) if x else None
    if not d:
        return await m.answer("Не поняла. Пример: 25.10 14:00-16:00")
    s = datetime.combine(d, time(int(x[2]), int(x[3])))
    e = datetime.combine(d, time(int(x[4]), int(x[5])))
    if e <= s:
        return await m.answer("Конец должен быть позже начала. Пример: 25.10 14:00-16:00")
    await state.clear()
    n = add_block(s, e)
    await m.answer(f"Закрыто: {d:%d.%m} {s:%H:%M}–{e:%H:%M}." +
                   (f"\n⚠️ В это время уже есть записей: {n}." if n else ""))


@router.message(Master.open_day, F.text)
async def m_open_day(m: Message, state: FSMContext):
    d = parse_date(m.text)
    if not d:
        return await m.answer("Не поняла дату. Пример: 25.10")
    await state.clear()
    lo = datetime.combine(d, time(0))
    cur = db.execute("DELETE FROM blocks WHERE start>=? AND start<?", (lo.isoformat(),
                                                                       (lo + timedelta(days=1)).isoformat()))
    db.commit()
    await m.answer(f"{d:%d.%m}: снято закрытий — {cur.rowcount}.")


# ---------- напоминания ----------
async def reminders():
    while True:
        try:
            t = now()
            for col, delta, text in (("rem24", timedelta(hours=24), "завтра"), ("rem2", timedelta(hours=2), "через 2 часа")):
                rows = db.execute(f"SELECT * FROM bookings WHERE status='confirmed' AND {col}=0 AND start>? AND start<=?",
                                  (t.isoformat(), (t + delta).isoformat())).fetchall()
                for b in rows:
                    db.execute(f"UPDATE bookings SET {col}=1 WHERE id=?", (b["id"],))
                    db.commit()
                    if col == "rem24" and datetime.fromisoformat(b["start"]) - t < timedelta(hours=3):
                        continue  # запись совсем скоро — хватит напоминания за 2 часа
                    st = datetime.fromisoformat(b["start"])
                    await tell_client(b["user_id"], f"⏰ Напоминаю: вы записаны {text} — {fmt_dt(st)}.\n"
                                                    f"{SERVICES.get(b['service'], (b['service'],))[0]}\nЖдём вас 💕")
        except Exception:
            logging.exception("reminders")
        await asyncio.sleep(60)


@router.message()
async def fallback(m: Message):
    await m.answer("Выберите действие в меню ниже 👇", reply_markup=main_kb(m.from_user.id))


async def main():
    global bot
    logging.basicConfig(level=logging.INFO)
    from aiogram.client.default import DefaultBotProperties
    bot = Bot(TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
    dp = Dispatcher()
    dp.include_router(router)
    asyncio.create_task(reminders())
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
