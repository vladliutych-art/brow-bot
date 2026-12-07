"""Бот записи к мастеру по бровям (Lii.vveta Brows) — версия для Vercel (webhook + Postgres)."""
import hmac
import html
import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone, date, time

import psycopg
import requests
from flask import Flask, request
from psycopg.rows import dict_row

TOKEN = os.environ["BOT_TOKEN"]
MASTER_CODE = os.environ["MASTER_CODE"]
WEBHOOK_SECRET = os.environ["WEBHOOK_SECRET"]
CRON_KEY = os.environ["CRON_KEY"]
DATABASE_URL = os.environ["DATABASE_URL"]
API = f"https://api.telegram.org/bot{TOKEN}/"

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
STATUS_RU = {"pending": "⏳ ждёт подтверждения", "confirmed": "✅ подтверждена",
             "rejected": "❌ отклонена", "cancelled": "❌ отменена"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS bookings(
  id SERIAL PRIMARY KEY, user_id BIGINT, service TEXT, start TEXT, dur INTEGER,
  name TEXT, phone TEXT, comment TEXT, status TEXT,
  rem24 INTEGER DEFAULT 0, rem2 INTEGER DEFAULT 0, created TEXT);
CREATE TABLE IF NOT EXISTS blocks(id SERIAL PRIMARY KEY, start TEXT, "end" TEXT);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS states(user_id BIGINT PRIMARY KEY, state TEXT, data TEXT);
"""

app = Flask(__name__)
_conn = None


def conn():
    global _conn
    if _conn is None or _conn.closed:
        _conn = psycopg.connect(DATABASE_URL, row_factory=dict_row, autocommit=True, prepare_threshold=None)
    return _conn


def q(sql, params=(), one=False):
    cur = conn().execute(sql, params)
    if cur.description is None:
        return cur.rowcount
    return cur.fetchone() if one else cur.fetchall()


# ---------- Telegram ----------
def tg(method, **params):
    try:
        r = requests.post(API + method, json=params, timeout=10).json()
        if not r.get("ok"):
            logging.warning("%s failed: %s", method, r)
        return r.get("result")
    except Exception as e:
        logging.warning("%s error: %s", method, e)


def send(chat, text, kb=None):
    p = {"chat_id": chat, "text": text, "parse_mode": "HTML"}
    if kb:
        p["reply_markup"] = kb
    return tg("sendMessage", **p)


def edit(msg, text, kb=None):
    p = {"chat_id": msg["chat"]["id"], "message_id": msg["message_id"], "text": text, "parse_mode": "HTML"}
    if kb:
        p["reply_markup"] = kb
    tg("editMessageText", **p)


def edit_kb(msg, kb=None):
    tg("editMessageReplyMarkup", chat_id=msg["chat"]["id"], message_id=msg["message_id"],
       reply_markup=kb or {"inline_keyboard": []})


def ibtn(text, data):
    return {"text": text, "callback_data": data}


def ikb(rows):
    return {"inline_keyboard": rows}


# ---------- состояние диалога ----------
def get_state(uid):
    r = q("SELECT state,data FROM states WHERE user_id=%s", (uid,), one=True)
    return (r["state"], json.loads(r["data"] or "{}")) if r else (None, {})


def set_state(uid, state, data):
    q("INSERT INTO states VALUES(%s,%s,%s) ON CONFLICT(user_id) DO UPDATE SET state=EXCLUDED.state, data=EXCLUDED.data",
      (uid, state, json.dumps(data, ensure_ascii=False)))


def clear_state(uid):
    q("DELETE FROM states WHERE user_id=%s", (uid,))


# ---------- логика времени ----------
def now() -> datetime:
    return datetime.now(TZ).replace(tzinfo=None, second=0, microsecond=0)


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def same_secret(given, expected) -> bool:
    return hmac.compare_digest((given or "").encode(), expected.encode())


def get_master():
    r = q("SELECT value FROM settings WHERE key='master'", one=True)
    return int(r["value"]) if r else None


def busy_intervals(d: date, exclude_id=None):
    lo = datetime.combine(d, time(0))
    hi = lo + timedelta(days=1)
    res = []
    for b in q("SELECT id,start,dur FROM bookings WHERE status IN ('pending','confirmed') AND start>=%s AND start<%s",
               (iso(lo - timedelta(hours=2)), iso(hi))):
        if b["id"] == exclude_id:
            continue
        s = datetime.fromisoformat(b["start"])
        res.append((s - GAP, s + timedelta(minutes=b["dur"]) + GAP))
    for bl in q('SELECT start,"end" FROM blocks WHERE "end">%s AND start<%s', (iso(lo), iso(hi))):
        res.append((datetime.fromisoformat(bl["start"]), datetime.fromisoformat(bl["end"])))
    return res


def free_slots(d: date, dur: int, exclude_id=None):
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


def svc_name(key):
    return SERVICES.get(key, (key,))[0]


def booking_text(b, for_master=False) -> str:
    name, _, price = SERVICES.get(b["service"], (b["service"], b["dur"], 0))
    s = (f"<b>{name}</b>\n🗓 {fmt_dt(datetime.fromisoformat(b['start']))} ({b['dur']} мин)\n"
         f"💰 {price} BYN\nСтатус: {STATUS_RU.get(b['status'], b['status'])}")
    if for_master:
        s += f"\n👤 {html.escape(b['name'])}, 📞 {html.escape(b['phone'])}"
        if b["comment"]:
            s += f"\n💬 {html.escape(b['comment'])}"
    return s


# ---------- клавиатуры ----------
def main_kb(uid):
    rows = [[{"text": "📝 Записаться"}], [{"text": "📋 Мои записи"}, {"text": "💰 Услуги и цены"}]]
    if uid == get_master():
        rows.append([{"text": "👩‍🎨 Меню мастера"}])
    return {"keyboard": rows, "resize_keyboard": True}


SKIP_KB = {"keyboard": [[{"text": "Без комментария"}]], "resize_keyboard": True}


def services_kb():
    return ikb([[ibtn(f"{n} — {p} BYN, {d} мин", f"svc:{k}")] for k, (n, d, p) in SERVICES.items()])


def dates_kb(dur, prefix, exclude_id=None):
    today = now().date()
    btns = []
    for i in range(DAYS_AHEAD + 1):
        d = today + timedelta(days=i)
        if free_slots(d, dur, exclude_id):
            btns.append(ibtn(f"{WEEKDAYS[d.weekday()]} {d:%d.%m}", f"{prefix}:{d.isoformat()}"))
    rows = [btns[i:i + 4] for i in range(0, len(btns), 4)]
    return ikb(rows) if rows else None


def times_kb(d, dur, prefix, back, exclude_id=None):
    btns = [ibtn(f"{t:%H:%M}", f"{prefix}:{t:%Y-%m-%dT%H:%M}") for t in free_slots(d, dur, exclude_id)]
    rows = [btns[i:i + 4] for i in range(0, len(btns), 4)]
    rows.append([ibtn("⬅️ Другая дата", back)])
    return ikb(rows)


MASTER_KB = ikb([
    [ibtn("📅 Сегодня", "m:today"), ibtn("📅 Завтра", "m:tomorrow")],
    [ibtn("🗓 Неделя", "m:week"), ibtn("🔎 На дату", "m:date")],
    [ibtn("⏳ Ждут подтверждения", "m:pending")],
    [ibtn("🚫 Закрыть день", "m:close"), ibtn("⏱ Закрыть часы", "m:hours")],
    [ibtn("🔓 Открыть день/часы", "m:open")]])


# ---------- уведомления ----------
def notify_master(bid, title):
    mid = get_master()
    if not mid:
        return
    b = q("SELECT * FROM bookings WHERE id=%s", (bid,), one=True)
    kb = ikb([[ibtn("✅ Подтвердить", f"acc:{bid}"), ibtn("❌ Отклонить", f"rej:{bid}")]]) \
        if b["status"] == "pending" else None
    send(mid, f"{title}\n\n{booking_text(b, True)}", kb)


def send_list(chat, lo, hi, title, only_pending=False):
    statuses = "('pending')" if only_pending else "('pending','confirmed')"
    rows = q(f"SELECT * FROM bookings WHERE start>=%s AND start<%s AND status IN {statuses} ORDER BY start",
             (iso(lo), iso(hi)))
    blocks = q('SELECT * FROM blocks WHERE "end">%s AND start<%s ORDER BY start', (iso(lo), iso(hi)))
    send(chat, f"<b>{title}</b>: записей {len(rows)}" + "".join(
        f"\n🚫 закрыто {datetime.fromisoformat(x['start']):%d.%m %H:%M}–{datetime.fromisoformat(x['end']):%H:%M}"
        for x in blocks))
    for b in rows:
        btns = [ibtn("❌ Отменить запись", f"mcan:{b['id']}")]
        if b["status"] == "pending":
            btns = [ibtn("✅ Подтвердить", f"acc:{b['id']}"), ibtn("❌ Отклонить", f"rej:{b['id']}")]
        send(chat, booking_text(b, True), ikb([btns]))


def parse_date(s):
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


def add_block(s, e):
    q('INSERT INTO blocks(start,"end") VALUES(%s,%s)', (iso(s), iso(e)))
    rows = q("SELECT start,dur FROM bookings WHERE status IN ('pending','confirmed') AND start<%s AND start>=%s",
             (iso(e), iso(s - timedelta(hours=2))))
    return sum(1 for b in rows if datetime.fromisoformat(b["start"]) + timedelta(minutes=b["dur"]) > s)


# ---------- сообщения ----------
def on_message(m):
    uid = m["from"]["id"]
    text = (m.get("text") or "").strip()
    state, data = get_state(uid)
    is_master = uid == get_master()

    if text.startswith("/start"):
        clear_state(uid)
        return send(uid, "Здравствуйте! 👋 Это бот записи к мастеру по бровям <b>Lii.vveta Brows</b>.\n"
                         "Выберите, что нужно, в меню ниже.", main_kb(uid))
    if text == f"/master {MASTER_CODE}":
        clear_state(uid)
        q("INSERT INTO settings VALUES('master',%s) ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value", (str(uid),))
        return send(uid, "Готово! Теперь вы мастер: сюда будут приходить заявки.", main_kb(uid))
    if text == "💰 Услуги и цены":
        lines = [f"• {n} — <b>{p} BYN</b>, {d} мин" for n, d, p in SERVICES.values()]
        return send(uid, "Услуги:\n\n" + "\n".join(lines) + "\n\nЧасы работы: ежедневно 11:00–21:00")
    if text == "📝 Записаться":
        clear_state(uid)
        return send(uid, "Выберите услугу:", services_kb())
    if text == "📋 Мои записи":
        clear_state(uid)
        rows = q("SELECT * FROM bookings WHERE user_id=%s AND status IN ('pending','confirmed') AND start>=%s "
                 "ORDER BY start", (uid, iso(now())))
        if not rows:
            return send(uid, "У вас нет предстоящих записей.")
        for b in rows:
            send(uid, booking_text(b), ikb([[ibtn("🔁 Перенести", f"mv:{b['id']}"),
                                             ibtn("❌ Отменить", f"cc:{b['id']}")]]))
        return
    if text == "👩‍🎨 Меню мастера" and is_master:
        clear_state(uid)
        return send(uid, "Меню мастера:", MASTER_KB)

    # шаги записи
    if state == "name" and text:
        data["name"] = text[:60]
        set_state(uid, "phone", data)
        return send(uid, "Ваш номер телефона? Можно нажать кнопку ниже.", {
            "keyboard": [[{"text": "📱 Отправить мой номер", "request_contact": True}]], "resize_keyboard": True})
    if state == "phone":
        phone = m["contact"]["phone_number"] if m.get("contact") else text
        if len(re.sub(r"\D", "", phone)) < 7:
            return send(uid, "Похоже, номер неполный. Введите, например: +375 29 123-45-67")
        data["phone"] = phone
        set_state(uid, "comment", data)
        return send(uid, "Есть комментарий для мастера? Напишите его или нажмите «Без комментария».", SKIP_KB)
    if state == "comment" and text:
        data["comment"] = "" if text == "Без комментария" else text[:300]
        set_state(uid, "confirm", data)
        n, _, p = SERVICES[data["service"]]
        send(uid, "Проверьте запись:", main_kb(uid))
        return send(uid, f"<b>{n}</b>\n🗓 {fmt_dt(datetime.fromisoformat(data['start']))}\n💰 {p} BYN\n"
                         f"👤 {html.escape(data['name'])}, 📞 {html.escape(data['phone'])}"
                         + (f"\n💬 {html.escape(data['comment'])}" if data["comment"] else ""),
                    ikb([[ibtn("✅ Записаться", "ok"), ibtn("❌ Отмена", "no")]]))

    # шаги мастера
    if is_master and state in ("view_day", "close_day", "open_day") and text:
        d = parse_date(text)
        if not d:
            return send(uid, "Не поняла дату. Пример: 25.10")
        clear_state(uid)
        lo = datetime.combine(d, time(0))
        if state == "view_day":
            return send_list(uid, lo, lo + timedelta(days=1), f"{WEEKDAYS[d.weekday()]} {d:%d.%m}")
        if state == "close_day":
            n = add_block(lo, lo + timedelta(days=1))
            return send(uid, f"День {d:%d.%m} закрыт для записи." +
                        (f"\n⚠️ На этот день уже есть записей: {n}. Их можно отменить через «🔎 На дату»." if n else ""))
        cnt = q("DELETE FROM blocks WHERE start>=%s AND start<%s", (iso(lo), iso(lo + timedelta(days=1))))
        return send(uid, f"{d:%d.%m}: снято закрытий — {cnt}.")
    if is_master and state == "close_hours" and text:
        x = re.fullmatch(r"\s*(\S+)\s+(\d{1,2})[:.](\d{2})\s*[-–]\s*(\d{1,2})[:.](\d{2})\s*", text)
        d = parse_date(x[1]) if x else None
        if not d:
            return send(uid, "Не поняла. Пример: 25.10 14:00-16:00")
        try:
            s = datetime.combine(d, time(int(x[2]), int(x[3])))
            e = datetime.combine(d, time(int(x[4]), int(x[5])))
        except ValueError:
            return send(uid, "Не поняла время. Пример: 25.10 14:00-16:00")
        if e <= s:
            return send(uid, "Конец должен быть позже начала. Пример: 25.10 14:00-16:00")
        clear_state(uid)
        n = add_block(s, e)
        return send(uid, f"Закрыто: {d:%d.%m} {s:%H:%M}–{e:%H:%M}." +
                    (f"\n⚠️ В это время уже есть записей: {n}." if n else ""))

    send(uid, "Выберите действие в меню ниже 👇", main_kb(uid))


# ---------- кнопки ----------
def own_changeable(uid, bid):
    b = q("SELECT * FROM bookings WHERE id=%s AND user_id=%s AND status IN ('pending','confirmed')",
          (int(bid), uid), one=True)
    if not b:
        return None, "Запись не найдена"
    if datetime.fromisoformat(b["start"]) - now() < CHANGE_LIMIT:
        return None, "Менее чем за 12 часов изменить запись в боте нельзя — напишите мастеру напрямую."
    return b, None


def on_callback(c):
    uid = c["from"]["id"]
    msg = c.get("message")
    if not msg:  # сообщение слишком старое, Telegram его не прислал
        return tg("answerCallbackQuery", callback_query_id=c["id"])
    d = c.get("data", "")
    alert = None
    try:
        alert = handle_callback(uid, msg, d)
    finally:
        tg("answerCallbackQuery", callback_query_id=c["id"],
           **({"text": alert, "show_alert": True} if alert else {}))


def handle_callback(uid, msg, d):
    state, data = get_state(uid)

    if d.startswith("svc:"):
        key = d[4:]
        set_state(uid, "booking", {"service": key})
        kb = dates_kb(SERVICES[key][1], "day")
        return edit(msg, f"<b>{SERVICES[key][0]}</b>\nВыберите дату:" if kb else
                    "К сожалению, свободных дат нет. Напишите мастеру напрямую.", kb)
    if d.startswith("day:"):
        if "service" not in data:
            return "Начните запись заново"
        day = date.fromisoformat(d[4:])
        return edit(msg, f"{WEEKDAYS[day.weekday()]} {day:%d.%m}. Выберите время:",
                    times_kb(day, SERVICES[data["service"]][1], "tm", f"svc:{data['service']}"))
    if d.startswith("tm:"):
        if "service" not in data:
            return "Начните запись заново"
        data["start"] = iso(datetime.fromisoformat(d[3:]))
        edit(msg, f"Время: {fmt_dt(datetime.fromisoformat(data['start']))}")
        last = q("SELECT name,phone FROM bookings WHERE user_id=%s ORDER BY id DESC LIMIT 1", (uid,), one=True)
        if last:
            data.update(name=last["name"], phone=last["phone"])
            set_state(uid, "comment", data)
            return send(uid, f"Записываю на имя {html.escape(last['name'])}, тел. {html.escape(last['phone'])}.\n"
                             "Есть комментарий для мастера? Напишите его или нажмите «Без комментария».", SKIP_KB)
        set_state(uid, "name", data)
        return send(uid, "Как вас зовут?")
    if d == "no" and state == "confirm":
        clear_state(uid)
        return edit(msg, "Запись отменена.")
    if d == "ok" and state == "confirm":
        clear_state(uid)
        start = datetime.fromisoformat(data["start"])
        dur = SERVICES[data["service"]][1]
        if start not in free_slots(start.date(), dur):
            return edit(msg, "Увы, это время только что заняли. Выберите другое: «📝 Записаться».")
        r = q("INSERT INTO bookings(user_id,service,start,dur,name,phone,comment,status,created) "
              "VALUES(%s,%s,%s,%s,%s,%s,%s,'pending',%s) RETURNING id",
              (uid, data["service"], data["start"], dur, data["name"], data["phone"], data["comment"], iso(now())),
              one=True)
        edit(msg, "Заявка отправлена мастеру ✨\nКак только она подтвердит запись, я пришлю сообщение.")
        return notify_master(r["id"], "🆕 Новая заявка")
    if d in ("ok", "no"):
        return edit(msg, "Эта запись устарела. Начните заново: «📝 Записаться».")

    # мастер подтверждает / отклоняет / отменяет
    if d.startswith(("acc:", "rej:", "mcan:")):
        if uid != get_master():
            return "Только для мастера"
        act, bid = d.split(":")
        b = q("SELECT * FROM bookings WHERE id=%s", (int(bid),), one=True)
        if not b or b["status"] not in ("pending", "confirmed"):
            edit_kb(msg)
            return "Запись уже неактуальна"
        when = fmt_dt(datetime.fromisoformat(b["start"]))
        if act == "acc":
            q("UPDATE bookings SET status='confirmed' WHERE id=%s", (b["id"],))
            send(b["user_id"], f"✅ Ваша запись подтверждена!\n{svc_name(b['service'])}\n🗓 {when}\nЖдём вас 💕")
            mark = "✅ Подтверждено"
        else:
            q("UPDATE bookings SET status=%s WHERE id=%s", ("rejected" if act == "rej" else "cancelled", b["id"]))
            send(b["user_id"], f"😔 К сожалению, мастер {'не может принять' if act == 'rej' else 'отменила'} "
                               f"запись на {when}.\nВыберите другое время: «📝 Записаться».")
            mark = "❌ Отклонено" if act == "rej" else "❌ Отменено"
        b = q("SELECT * FROM bookings WHERE id=%s", (b["id"],), one=True)
        return edit(msg, f"{booking_text(b, True)}\n\n<b>{mark}</b>")

    # клиент: отмена / перенос
    if d.startswith("cc:"):
        b, err = own_changeable(uid, d[3:])
        if err:
            return err
        return edit_kb(msg, ikb([[ibtn("Да, отменить", f"ccy:{b['id']}"), ibtn("Нет", "noop")]]))
    if d == "noop":
        return edit_kb(msg)
    if d.startswith("ccy:"):
        b, err = own_changeable(uid, d[4:])
        if err:
            return err
        q("UPDATE bookings SET status='cancelled' WHERE id=%s", (b["id"],))
        edit(msg, "Запись отменена.")
        return notify_master(b["id"], "🚫 Клиентка отменила запись")
    if d.startswith("mv:"):
        b, err = own_changeable(uid, d[3:])
        if err:
            return err
        kb = dates_kb(b["dur"], f"mvd:{b['id']}", b["id"])
        return edit(msg, "Выберите новую дату:" if kb else "Свободных дат нет.", kb)
    if d.startswith("mvd:"):
        _, bid, ds = d.split(":", 2)
        b, err = own_changeable(uid, bid)
        if err:
            return err
        day = date.fromisoformat(ds)
        return edit(msg, f"{WEEKDAYS[day.weekday()]} {day:%d.%m}. Выберите время:",
                    times_kb(day, b["dur"], f"mvt:{bid}", f"mv:{bid}", b["id"]))
    if d.startswith("mvt:"):
        _, bid, ts = d.split(":", 2)
        b, err = own_changeable(uid, bid)
        if err:
            return err
        start = datetime.fromisoformat(ts)
        if start not in free_slots(start.date(), b["dur"], b["id"]):
            return "Это время уже заняли, выберите другое"
        old = fmt_dt(datetime.fromisoformat(b["start"]))
        q("UPDATE bookings SET start=%s, status='pending', rem24=0, rem2=0 WHERE id=%s", (iso(start), b["id"]))
        edit(msg, f"Запрос на перенос отправлен мастеру: {fmt_dt(start)}.\nЖдите подтверждения.")
        return notify_master(b["id"], f"🔁 Перенос записи (было: {old})")

    # меню мастера
    if d.startswith("m:") and uid == get_master():
        act = d[2:]
        today = datetime.combine(now().date(), time(0))
        lists = {"today": (0, 1, "Сегодня"), "tomorrow": (1, 2, "Завтра"), "week": (0, 7, "Ближайшие 7 дней")}
        if act in lists:
            a, z, title = lists[act]
            return send_list(uid, today + timedelta(days=a), today + timedelta(days=z), title)
        if act == "pending":
            return send_list(uid, today, today + timedelta(days=400), "Ждут подтверждения", True)
        prompts = {"date": ("view_day", "Напишите дату, например 25.10"),
                   "close": ("close_day", "Какой день закрыть? Напишите дату, например 25.10"),
                   "hours": ("close_hours", "Напишите дату и часы, например: 25.10 14:00-16:00"),
                   "open": ("open_day", "Какой день открыть (снять все закрытия)? Напишите дату, например 25.10")}
        if act in prompts:
            set_state(uid, prompts[act][0], {})
            return send(uid, prompts[act][1])


# ---------- напоминания ----------
def when_word(st: datetime, t: datetime) -> str:
    if st.date() == t.date():
        return "сегодня"
    if st.date() == t.date() + timedelta(days=1):
        return "завтра"
    return ""


def reminder_text(b, t: datetime) -> str:
    st = datetime.fromisoformat(b["start"])
    word = when_word(st, t)
    return (f"⏰ Напоминаю: вы записаны{' ' + word if word else ''} — {fmt_dt(st)}.\n"
            f"{svc_name(b['service'])}\nЖдём вас 💕")


def run_reminders():
    t = now()
    sent = 0
    for col, delta in (("rem24", timedelta(hours=24)), ("rem2", timedelta(hours=2))):
        rows = q(f"SELECT * FROM bookings WHERE status='confirmed' AND {col}=0 AND start>%s AND start<=%s",
                 (iso(t), iso(t + delta)))
        for b in rows:
            q(f"UPDATE bookings SET {col}=1 WHERE id=%s", (b["id"],))
            st = datetime.fromisoformat(b["start"])
            if col == "rem24" and st - t < timedelta(hours=3):
                continue  # запись совсем скоро — хватит напоминания за 2 часа
            send(b["user_id"], reminder_text(b, t))
            sent += 1
    return sent


# ---------- HTTP ----------
@app.post("/api/webhook")
def webhook():
    if not same_secret(request.headers.get("X-Telegram-Bot-Api-Secret-Token"), WEBHOOK_SECRET):
        return "forbidden", 403
    upd = request.get_json(force=True, silent=True) or {}
    try:
        if "message" in upd:
            on_message(upd["message"])
        elif "callback_query" in upd:
            on_callback(upd["callback_query"])
    except Exception:
        logging.exception("update failed")
    return "ok"


@app.get("/api/cron")
def cron():
    if not same_secret(request.args.get("key"), CRON_KEY):
        return "forbidden", 403
    return {"sent": run_reminders()}


@app.get("/api/setup")
def setup():
    if not same_secret(request.args.get("key"), CRON_KEY):
        return "forbidden", 403
    conn().execute(SCHEMA)
    return "schema ok"


@app.get("/")
def home():
    return "Lii.vveta Brows bot is running"
