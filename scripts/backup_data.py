"""Consistent, validated SQLite snapshots, including committed WAL pages."""
import os
import sqlite3
import sys
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def backup(source: Path, destination: Path) -> Path:
    source = source.resolve(strict=True)
    destination = destination.resolve()
    if destination == source.parent:
        raise ValueError("Выберите отдельный каталог для копий")
    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src:
        with tempfile.NamedTemporaryFile(dir=destination, delete=False) as file:
            tmp = Path(file.name)
        try:
            with closing(sqlite3.connect(tmp)) as copy:
                src.backup(copy)
                copy.execute("PRAGMA journal_mode=DELETE")
                tables = {r[0] for r in copy.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                required = {"users", "applications", "audit_records", "blacklist", "staff_requests"}
                if not required <= tables:
                    raise ValueError("Отсутствуют таблицы рабочей базы")
                if copy.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise ValueError("Нарушена целостность копии")
                if copy.execute("PRAGMA foreign_key_check").fetchone():
                    raise ValueError("Нарушены связи в копии")
            final = destination / f"{source.stem}-{stamp}.db"
            tmp.replace(final)
            return final
        finally:
            tmp.unlink(missing_ok=True)


if __name__ == "__main__":
    os.umask(0o077)
    if not os.getenv("BACKUP_DIR") or len(sys.argv) > 2:
        sys.exit("BACKUP_DIR=/path/to/backups python3 scripts/backup_data.py [файл БД или каталог]")
    if len(sys.argv) == 2:
        path = Path(sys.argv[1])
        if path.is_dir():
            candidates = [path / n for n in ("bot_database.db", "bot.db", "database.sqlite")
                          if (path / n).is_file() and (path / n).stat().st_size]
            if len(candidates) != 1:
                sys.exit("Укажите конкретный файл базы")
            path = candidates[0]
    else:
        from dotenv import load_dotenv
        load_dotenv(Path.cwd() / ".env")
        from database import DB_PATH
        path = Path(DB_PATH)
    print(backup(path, Path(os.environ["BACKUP_DIR"])))
