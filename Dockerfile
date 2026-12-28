FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    DATABASE_PATH=/app/data/bot_database.db \
    LOG_DIR=/app/data/logs

WORKDIR /app

RUN useradd --create-home --uid 1000 --shell /usr/sbin/nologin bot

COPY requirements.txt .
RUN pip install --require-hashes --no-cache-dir -r requirements.txt

COPY . .
RUN mkdir -p /app/data/logs && chown -R bot:bot /app/data

USER bot
ENTRYPOINT ["python", "-u", "main.py"]
