FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DATABASE_PATH=/data/aral_suwlari.sqlite3 \
    BOT_RUN_ENABLED=0

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY alerts.py telephony.py bot_language.py advertising.py payments.py routing.py reports.py bot.py config.py database.py delivery.py delivery_store.py locations.py run_service.py ./
COPY assets/bottles/ ./assets/bottles/
COPY miniapp/ ./miniapp/
CMD ["python", "run_service.py"]
