from datetime import date, datetime

import pytest

from conftest import bot


@pytest.mark.parametrize("text, expected", [
    ("25.12", date(2026, 12, 25)),
    ("8/12", date(2026, 12, 8)),
    (" 05.01 ", date(2027, 1, 5)),      # январь уже прошёл — значит следующий год
    ("06.12", date(2026, 12, 6)),       # вчера — ещё этот год
    ("1.2.27", date(2027, 2, 1)),
    ("01.02.2028", date(2028, 2, 1)),
    ("31.02", None),
    ("завтра", None),
    ("", None),
])
def test_parse_date(clock, text, expected):
    assert bot.parse_date(text) == expected


def test_fmt_dt():
    assert bot.fmt_dt(datetime(2026, 12, 8, 14, 30)) == "Вт 08.12 в 14:30"


@pytest.mark.parametrize("status, label", [
    ("pending", "ждёт подтверждения"),
    ("confirmed", "подтверждена"),
    ("rejected", "отклонена"),
    ("cancelled", "отменена"),
])
def test_booking_status_is_human_readable(status, label):
    b = {"service": "cor", "start": "2026-12-08T14:30:00", "dur": 15, "status": status,
         "name": "Анна", "phone": "+375291234567", "comment": ""}
    assert label in bot.booking_text(b)


def test_master_sees_contacts_escaped():
    b = {"service": "full", "start": "2026-12-08T14:30:00", "dur": 40, "status": "pending",
         "name": "<b>Анна</b>", "phone": "+375291234567", "comment": "a & b"}
    text = bot.booking_text(b, for_master=True)
    assert "&lt;b&gt;Анна&lt;/b&gt;" in text
    assert "a &amp; b" in text
    assert "Анна" not in bot.booking_text(b)


@pytest.mark.parametrize("start, word", [
    ("2026-12-07T20:00:00", "вы записаны сегодня"),
    ("2026-12-08T10:00:00", "вы записаны завтра"),
])
def test_reminder_names_the_right_day(start, word):
    b = {"service": "cor", "start": start}
    assert word in bot.reminder_text(b, datetime(2026, 12, 7, 8, 0))
