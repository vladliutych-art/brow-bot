from datetime import date, datetime

from conftest import bot

DAY = date(2026, 12, 8)


def times(slots):
    return [f"{t:%H:%M}" for t in slots]


def test_empty_day_from_open_to_close(db, clock):
    slots = times(bot.free_slots(DAY, 40))
    assert slots[0] == "11:00"
    assert slots[-1] == "20:15"  # шаг 15 минут, 40 минут должны закончиться до 21:00
    assert len(slots) == 38


def test_booking_blocks_time_with_gap(db, clock):
    db.add_booking("2026-12-08T12:00:00", 40)  # 12:00–12:40, плюс по 15 минут перерыва
    slots = times(bot.free_slots(DAY, 15))
    assert "11:30" in slots       # 11:30–11:45 заканчивается ровно к началу перерыва
    assert "11:45" not in slots
    assert "12:40" not in slots
    assert "13:00" in slots


def test_cancelled_booking_frees_time(db, clock):
    db.add_booking("2026-12-08T12:00:00", 40, status="cancelled")
    assert "12:00" in times(bot.free_slots(DAY, 40))


def test_rescheduled_booking_does_not_block_itself(db, clock):
    b = db.add_booking("2026-12-08T12:00:00", 40)
    assert "12:00" not in times(bot.free_slots(DAY, 40))
    assert "12:00" in times(bot.free_slots(DAY, 40, exclude_id=b["id"]))


def test_closed_hours(db, clock):
    db.blocks.append({"start": "2026-12-08T14:00:00", "end": "2026-12-08T16:00:00"})
    slots = times(bot.free_slots(DAY, 30))
    assert "13:30" in slots
    assert "13:45" not in slots
    assert "15:45" not in slots
    assert "16:00" in slots


def test_no_booking_less_than_hour_ahead(db, clock):
    clock("2026-12-08T13:10")
    slots = times(bot.free_slots(DAY, 15))
    assert slots[0] == "14:15"


def test_past_day_has_no_slots(db, clock):
    clock("2026-12-09T09:00")
    assert bot.free_slots(DAY, 15) == []


def test_add_block_counts_overlapping_bookings(db):
    db.add_booking("2026-12-08T13:40:00", 40)   # заканчивается в 14:20, задевает закрытие
    db.add_booking("2026-12-08T15:00:00", 15)
    n = bot.add_block(datetime(2026, 12, 8, 14), datetime(2026, 12, 8, 16))
    assert n == 2
