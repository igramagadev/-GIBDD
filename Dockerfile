FROM python:3.11-slim@sha256:d53230baf257e695b3d3096b8bfe47bb24ebde171eb74b9d3c5164cf017849cf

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
