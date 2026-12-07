import pytest

from conftest import bot


@pytest.fixture
def client():
    bot.app.config["TESTING"] = True
    return bot.app.test_client()


def test_webhook_rejects_wrong_secret(client, db, sent):
    r = client.post("/api/webhook", json={"message": {}}, headers={"X-Telegram-Bot-Api-Secret-Token": "nope"})
    assert r.status_code == 403
    assert sent == []


def test_webhook_rejects_missing_secret(client):
    assert client.post("/api/webhook", json={}).status_code == 403


def test_webhook_survives_empty_body(client):
    r = client.post("/api/webhook", data="not json",
                    headers={"X-Telegram-Bot-Api-Secret-Token": bot.WEBHOOK_SECRET})
    assert r.status_code == 200


def test_prices_message(client, db, sent):
    upd = {"message": {"from": {"id": 7}, "chat": {"id": 7}, "text": "💰 Услуги и цены"}}
    r = client.post("/api/webhook", json=upd, headers={"X-Telegram-Bot-Api-Secret-Token": bot.WEBHOOK_SECRET})
    assert r.status_code == 200
    method, params = sent[-1]
    assert method == "sendMessage" and params["chat_id"] == 7
    assert "40 BYN" in params["text"] and "11:00–21:00" in params["text"]


def test_master_menu_only_for_master(db, sent):
    db.master = 1
    assert any("Меню мастера" in str(row) for row in bot.main_kb(1)["keyboard"])
    assert not any("Меню мастера" in str(row) for row in bot.main_kb(2)["keyboard"])


def test_master_actions_forbidden_for_client(db, sent):
    db.master = 1
    msg = {"chat": {"id": 2}, "message_id": 10}
    assert bot.handle_callback(2, msg, "acc:5") == "Только для мастера"


def test_old_callback_without_message(sent):
    bot.on_callback({"id": "cb1", "from": {"id": 2}, "data": "ok"})
    assert sent == [("answerCallbackQuery", {"callback_query_id": "cb1"})]


@pytest.mark.parametrize("path", ["/api/cron", "/api/setup"])
def test_service_endpoints_need_key(client, path):
    assert client.get(path).status_code == 403
    assert client.get(path + "?key=wrong").status_code == 403
