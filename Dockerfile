FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    DATABASE_PATH=/app/data/bot_database.db \
    LOG_DIR=/app/data/logs

WORKDIR /app

RUN useradd --create-home --uid 1000 --shell /usr/sbin/nologin bot

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
RUN chmod 755 /app/docker-entrypoint.sh \
    && mkdir -p /app/data/logs \
    && chown -R bot:bot /app

USER bot

ENTRYPOINT ["/app/docker-entrypoint.sh"]
