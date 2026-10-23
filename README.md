# Бот записи Lii.vveta Brows (@LiivvetaBot)

## Мастер
Мастер один раз отправляет боту фразу из файла `.env` в виде `/master КОД` (код там записан в `MASTER_CODE`).
После этого в меню появится кнопка «👩‍🎨 Меню мастера», и туда начнут приходить заявки.

## Запуск на Oracle Cloud Free (Ubuntu)
1. Зарегистрироваться на cloud.oracle.com (Always Free), создать VM `VM.Standard.E2.1.Micro` или Ampere, образ Ubuntu.
2. Скопировать папку на сервер (без `.venv` и `bot.db`):
   `scp -r bot.py requirements.txt .env ubuntu@IP:~/brow-bot/`
3. На сервере:
```
sudo apt update && sudo apt install -y python3-venv
cd ~/brow-bot && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
sudo tee /etc/systemd/system/browbot.service <<'EOF'
[Unit]
Description=Brow booking bot
After=network-online.target
[Service]
WorkingDirectory=/home/ubuntu/brow-bot
ExecStart=/home/ubuntu/brow-bot/.venv/bin/python bot.py
Restart=always
User=ubuntu
[Install]
WantedBy=multi-user.target
EOF
sudo systemctl enable --now browbot
```
Важно: бот должен работать только в одном месте. Перед запуском на сервере остановите его на компьютере.

## Настройки
Услуги, цены, часы и перерыв задаются в начале `bot.py` (`SERVICES`, `WORK_START`, `GAP` и т.д.).
