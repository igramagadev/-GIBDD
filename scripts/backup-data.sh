#!/bin/sh
set -eu

src="${1:-./data}"
dest="${BACKUP_DIR:-}"

if [ -z "$dest" ]; then
    echo "Задайте BACKUP_DIR вне каталога бота, например BACKUP_DIR=/var/backups/gibdd" >&2
    exit 1
fi

mkdir -p "$dest"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
found=0

for name in bot_database.db bot.db database.sqlite; do
    if [ -f "$src/$name" ]; then
        cp -p "$src/$name" "$dest/${name%.db}-$stamp.db" 2>/dev/null || cp -p "$src/$name" "$dest/${name}-$stamp"
        if [ -f "$src/$name-wal" ]; then
            cp -p "$src/$name-wal" "$dest/${name%.db}-$stamp.db-wal"
        fi
        found=1
    fi
done

if [ "$found" -ne 1 ]; then
    echo "В $src нет файла базы" >&2
    exit 1
fi

echo "Копия базы записана в $dest"
