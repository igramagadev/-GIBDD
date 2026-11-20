#!/bin/sh
set -eu
mkdir -p /app/data/logs
if ! touch /app/data/.write_test 2>/dev/null; then
    echo "Нет прав на /app/data. На хосте выполните: chown -R 1000:1000 data" >&2
    exit 1
fi
rm -f /app/data/.write_test
cd /app
exec python -u main.py
