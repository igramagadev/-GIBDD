import logging
from contextlib import closing, contextmanager
from uuid import uuid4
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

logger = logging.getLogger("bot.database")


class DatabaseCheckError(Exception):
    """Состояние базы прочитать не удалось. Кадровое действие нужно остановить."""


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def parse_stored_time(value: str | None) -> datetime | None:
    text = (value or "").strip()
    if not text:
        return None
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        try:
            moment = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None
    if moment.tzinfo is not None:
        return moment
    if "T" in text:
        return moment.replace(tzinfo=datetime.now().astimezone().tzinfo)
    return moment.replace(tzinfo=timezone.utc)

def _resolve_db_path() -> str:
    configured = os.getenv("DATABASE_PATH", "").strip()
    if configured:
        return configured
    preferred = os.path.join("data", "bot_database.db")
    legacy = "bot_database.db"
    if os.path.exists(preferred) or not os.path.exists(legacy):
        return preferred
    return legacy

DB_PATH = _resolve_db_path()

def _connect() -> sqlite3.Connection:
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn

def checkpoint_db() -> None:
    try:
        conn = _connect()
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            conn.close()
    except sqlite3.Error as exc:
        logger.error("Ошибка checkpoint базы: %s", exc)

def init_db() -> None:
    conn = _connect()
    cursor = conn.cursor()

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            nickname TEXT NOT NULL,
            static_id TEXT NOT NULL,
            rank TEXT NOT NULL,
            status TEXT DEFAULT 'active',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS applications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            user_name TEXT NOT NULL,
            nickname TEXT NOT NULL,
            static_id TEXT NOT NULL,
            rank TEXT NOT NULL,
            method TEXT NOT NULL,
            status TEXT DEFAULT 'pending',
            reviewer_id INTEGER,
            reviewer_name TEXT,
            message_id INTEGER,
            docs TEXT,
            reason TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS blacklist (
            user_id INTEGER PRIMARY KEY,
            nickname TEXT,
            static_id TEXT,
            reason TEXT,
            added_by_id INTEGER,
            added_by_name TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            expires_at TIMESTAMP
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS audit_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            action TEXT NOT NULL,
            target_user_id INTEGER NOT NULL,
            target_user_name TEXT NOT NULL,
            target_static_id TEXT,
            target_rank TEXT,
            target_position TEXT,
            method TEXT,
            reason TEXT,
            performed_by_id INTEGER NOT NULL,
            performed_by_name TEXT NOT NULL,
            issued_roles TEXT,
            removed_roles TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS staff_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            message_id INTEGER,
            target_id INTEGER,
            target_mention TEXT,
            action TEXT,
            reason TEXT,
            old_rank TEXT,
            new_rank TEXT,
            want_bl BOOLEAN,
            bl_duration TEXT,
            status TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    for column, column_type in (
        ("submitter_id", "INTEGER"),
        ("submitter_mention", "TEXT"),
        ("updated_at", "TIMESTAMP"),
    ):
        try:
            cursor.execute(f"ALTER TABLE staff_requests ADD COLUMN {column} {column_type}")
        except sqlite3.OperationalError:
            pass

    try:
        cursor.execute("ALTER TABLE users ADD COLUMN parent_id INTEGER")
    except sqlite3.OperationalError:
        pass

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS user_tree (
            ancestor_id INTEGER NOT NULL,
            descendant_id INTEGER NOT NULL,
            depth INTEGER NOT NULL,
            PRIMARY KEY (ancestor_id, descendant_id)
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS record_tree (
            ancestor_user_id INTEGER NOT NULL,
            record_kind TEXT NOT NULL,
            record_id INTEGER NOT NULL,
            depth INTEGER NOT NULL,
            PRIMARY KEY (ancestor_user_id, record_kind, record_id)
        )
    """)
    cursor.execute("""
        INSERT OR IGNORE INTO user_tree (ancestor_id, descendant_id, depth)
        SELECT user_id, user_id, 0 FROM users
    """)
    cursor.executescript("""
        CREATE TABLE IF NOT EXISTS operations (
            id TEXT PRIMARY KEY, guild_id INTEGER NOT NULL, actor_id INTEGER NOT NULL,
            target_id INTEGER NOT NULL, intent TEXT NOT NULL, created_at TEXT NOT NULL,
            state TEXT NOT NULL, audit_id INTEGER REFERENCES audit_records(id),
            finished_at TEXT
        );
        CREATE TABLE IF NOT EXISTS operation_reviews (
            operation_id TEXT PRIMARY KEY REFERENCES operations(id),
            reviewed_at TEXT NOT NULL, reviewer TEXT NOT NULL, ticket TEXT NOT NULL
        );
        CREATE UNIQUE INDEX IF NOT EXISTS one_pending_per_target
        ON operations(target_id) WHERE state IN ('started', 'review');
    """)
    _backfill_record_tree(conn)

    conn.commit()
    conn.close()
    logger.info("База данных инициализирована")

def _ensure_self(conn: sqlite3.Connection, user_id: int) -> None:
    conn.execute(
        """
        INSERT OR IGNORE INTO user_tree (ancestor_id, descendant_id, depth)
        VALUES (?, ?, 0)
        """,
        (user_id, user_id),
    )

def _is_ancestor(conn: sqlite3.Connection, ancestor_id: int, descendant_id: int) -> bool:
    row = conn.execute(
        """
        SELECT 1 FROM user_tree
        WHERE ancestor_id = ? AND descendant_id = ? AND depth > 0
        """,
        (ancestor_id, descendant_id),
    ).fetchone()
    return row is not None

def _has_parent(conn: sqlite3.Connection, user_id: int) -> bool:
    row = conn.execute(
        "SELECT parent_id FROM users WHERE user_id = ?",
        (user_id,),
    ).fetchone()
    if row and row["parent_id"]:
        return True
    ancestor = conn.execute(
        "SELECT 1 FROM user_tree WHERE descendant_id = ? AND depth > 0",
        (user_id,),
    ).fetchone()
    return ancestor is not None

def _link_parent(conn: sqlite3.Connection, user_id: int, parent_id: int) -> bool:
    if not user_id or not parent_id or user_id == parent_id:
        return False
    _ensure_self(conn, user_id)
    _ensure_self(conn, parent_id)
    if _is_ancestor(conn, user_id, parent_id):
        return False
    descendants = [
        row["descendant_id"]
        for row in conn.execute(
            "SELECT descendant_id FROM user_tree WHERE ancestor_id = ?",
            (user_id,),
        )
    ]
    ancestors = [
        row["ancestor_id"]
        for row in conn.execute(
            "SELECT ancestor_id FROM user_tree WHERE descendant_id = ? AND depth > 0",
            (user_id,),
        )
    ]
    conn.executemany(
        "DELETE FROM user_tree WHERE ancestor_id = ? AND descendant_id = ?",
        [(ancestor_id, descendant_id) for ancestor_id in ancestors for descendant_id in descendants],
    )
    conn.execute(
        """
        INSERT OR IGNORE INTO user_tree (ancestor_id, descendant_id, depth)
        SELECT sup.ancestor_id, sub.descendant_id, sup.depth + sub.depth + 1
        FROM user_tree AS sup
        JOIN user_tree AS sub
          ON sup.descendant_id = ? AND sub.ancestor_id = ?
        """,
        (parent_id, user_id),
    )
    conn.execute(
        """
        INSERT INTO users (user_id, nickname, static_id, rank, status, parent_id, updated_at)
        VALUES (?, '—', '—', '—', 'pending', ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            parent_id = excluded.parent_id,
            updated_at = excluded.updated_at
        """,
        (user_id, parent_id, _now()),
    )
    for descendant_id in descendants:
        _relink_records(conn, descendant_id)
    return True

def _make_root(conn: sqlite3.Connection, user_id: int) -> None:
    _ensure_self(conn, user_id)
    descendants = [
        row["descendant_id"]
        for row in conn.execute(
            "SELECT descendant_id FROM user_tree WHERE ancestor_id = ?",
            (user_id,),
        )
    ]
    ancestors = [
        row["ancestor_id"]
        for row in conn.execute(
            "SELECT ancestor_id FROM user_tree WHERE descendant_id = ? AND depth > 0",
            (user_id,),
        )
    ]
    conn.executemany(
        "DELETE FROM user_tree WHERE ancestor_id = ? AND descendant_id = ?",
        [(ancestor_id, descendant_id) for ancestor_id in ancestors for descendant_id in descendants],
    )
    conn.execute(
        "UPDATE users SET parent_id = NULL, updated_at = ? WHERE user_id = ?",
        (_now(), user_id),
    )
    for descendant_id in descendants:
        _relink_records(conn, descendant_id)

def _link_record(conn: sqlite3.Connection, kind: str, record_id: int, subject_user_id: int) -> None:
    if not record_id or not subject_user_id:
        return
    _ensure_self(conn, subject_user_id)
    ancestors = conn.execute(
        "SELECT ancestor_id, depth FROM user_tree WHERE descendant_id = ?",
        (subject_user_id,),
    ).fetchall()
    conn.execute(
        "DELETE FROM record_tree WHERE record_kind = ? AND record_id = ?",
        (kind, record_id),
    )
    conn.executemany(
        """
        INSERT OR REPLACE INTO record_tree
            (ancestor_user_id, record_kind, record_id, depth)
        VALUES (?, ?, ?, ?)
        """,
        [(row["ancestor_id"], kind, record_id, row["depth"]) for row in ancestors],
    )

def _relink_records(conn: sqlite3.Connection, user_id: int) -> None:
    applications = conn.execute(
        "SELECT id FROM applications WHERE user_id = ?",
        (user_id,),
    ).fetchall()
    audits = conn.execute(
        "SELECT id FROM audit_records WHERE target_user_id = ?",
        (user_id,),
    ).fetchall()
    requests = conn.execute(
        "SELECT id FROM staff_requests WHERE target_id = ?",
        (user_id,),
    ).fetchall()
    for row in applications:
        _link_record(conn, "application", row["id"], user_id)
    for row in audits:
        _link_record(conn, "audit", row["id"], user_id)
    for row in requests:
        _link_record(conn, "request", row["id"], user_id)
    if conn.execute("SELECT user_id FROM blacklist WHERE user_id = ?", (user_id,)).fetchone():
        _link_record(conn, "blacklist", user_id, user_id)

def _backfill_record_tree(conn: sqlite3.Connection) -> None:
    subjects = {
        row["user_id"]
        for row in conn.execute(
            """
            SELECT user_id FROM applications
            UNION SELECT target_user_id AS user_id FROM audit_records
            UNION SELECT target_id AS user_id FROM staff_requests
            UNION SELECT user_id FROM blacklist
            """
        )
    }
    for user_id in subjects:
        if user_id:
            _relink_records(conn, user_id)

@contextmanager
def _write(existing):
    if existing is not None:
        yield existing
    else:
        with closing(_connect()) as conn, conn:
            yield conn


def start_operation(guild_id, actor_id, target_id, intent, *, confirmation=None):
    op = uuid4().hex
    with _write(None) as conn:
        if confirmation is not None:
            result = conn.execute(
                "UPDATE staff_requests SET want_bl=0, updated_at=? WHERE message_id=? "
                "AND target_id=? AND status='approved' AND want_bl=1", (_now(), confirmation, target_id))
            if result.rowcount != 1:
                raise DatabaseCheckError("Подтверждение уже использовано")
        conn.execute(
            "INSERT INTO operations(id,guild_id,actor_id,target_id,intent,created_at,state) "
            "VALUES (?,?,?,?,?,?,'started')", (op, guild_id, actor_id, target_id, intent, _now())
        )
    logger.info("event=started op=%s guild=%s actor=%s target=%s intent=%s",
                op, guild_id, actor_id, target_id, intent)
    return op


def pending_operations():
    with closing(_connect()) as conn:
        return conn.execute(
            "SELECT id, guild_id, actor_id, target_id, state FROM operations "
            "WHERE state IN ('started','review')"
        ).fetchall()


def acknowledge_review(op, reviewer, ticket):
    """Only after manual reconciliation. Never repeat a Discord action here."""
    with _write(None) as conn:
        result = conn.execute(
            "UPDATE operations SET state='reconciled' WHERE id=? AND state IN ('started','review')",
            (op,))
        if result.rowcount != 1:
            raise DatabaseCheckError("Нет незакрытой операции с таким ID")
        conn.execute("INSERT INTO operation_reviews VALUES (?,?,?,?)", (op, _now(), reviewer, ticket))


def finish_operation(op, *, audit, employee=None, parent=None, dismiss=False,
                     application=None, staff=None, blacklist=None, unlist=False,
                     review=False):
    """No Discord I/O here. On any failure the durable intent remains unresolved."""
    state = "review" if review else "done"
    with _write(None) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM operations WHERE id=? AND state='started'", (op,)).fetchone()
        target = audit["target_user_id"]
        actor = audit["performed_by_id"]
        if not row or row["target_id"] != target or row["actor_id"] != actor:
            raise DatabaseCheckError("Несовпадение операции и аудита")
        if employee:
            add_or_update_user(target, *employee, connection=conn)
        if parent and not link_user_parent(target, parent, connection=conn):
            raise DatabaseCheckError("Не удалось записать подчинение")
        if dismiss:
            release_user(target, connection=conn)
        if blacklist:
            add_to_blacklist(user_id=target, connection=conn, **blacklist)
        if unlist:
            remove_from_blacklist(target, connection=conn)
        audit_id = add_audit_record(connection=conn, **audit)
        if not audit_id:
            raise DatabaseCheckError("Не удалось сохранить аудит")
        if application is not None:
            result = conn.execute(
                "UPDATE applications SET status='issued',reviewer_id=?,reviewer_name=?,updated_at=? "
                "WHERE id=? AND user_id=? AND status='processing'",
                (actor, audit["performed_by_name"], _now(), application, target))
            if result.rowcount != 1:
                raise DatabaseCheckError("Статус заявки изменён")
        if staff is not None:
            result = conn.execute(
                "UPDATE staff_requests SET status='approved',updated_at=? "
                "WHERE message_id=? AND target_id=? AND status='processing'", (_now(), staff, target))
            if result.rowcount != 1:
                raise DatabaseCheckError("Статус рапорта изменён")
        conn.execute("UPDATE operations SET state=?,audit_id=?,finished_at=? WHERE id=?",
                     (state, audit_id, _now(), op))
    logger.log(logging.ERROR if review else logging.INFO,
               "event=%s op=%s guild=%s actor=%s target=%s audit=%s",
               state, op, row["guild_id"], actor, target, audit_id)


def link_user_parent(user_id: int, parent_id: int, connection=None) -> bool:
    from config.settings import settings
    if settings.leader_id and user_id == settings.leader_id:
        return True
    with _write(connection) as conn:
        linked = _link_parent(conn, user_id, parent_id)
        return linked

def release_user(user_id: int, connection=None) -> None:
    with _write(connection) as conn:
        parent = conn.execute(
            "SELECT parent_id FROM users WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        parent_id = parent["parent_id"] if parent else None
        children = [
            row["user_id"]
            for row in conn.execute(
                "SELECT user_id FROM users WHERE parent_id = ?",
                (user_id,),
            )
        ]
        for child_id in children:
            if parent_id:
                _link_parent(conn, child_id, parent_id)
            else:
                _make_root(conn, child_id)
        _make_root(conn, user_id)
        conn.execute(
            "UPDATE users SET status = ?, updated_at = ? WHERE user_id = ?",
            ("fired", _now(), user_id),
        )

def command_refusal(actor_id: int, target_id: int, *, actor_is_ss: bool) -> str | None:
    from config.settings import settings
    if settings.leader_id and actor_id == settings.leader_id:
        actor_is_ss = True
    if not actor_id or not target_id:
        return "Сотрудник не найден в дереве подчинения."
    if actor_id == target_id:
        return "Нельзя проводить действие над собой."
    conn = _connect()
    try:
        if _is_ancestor(conn, target_id, actor_id):
            if actor_is_ss:
                return None
            logger.info("ОТКАЗ подчинения | actor=%s target=%s reason=ancestor", actor_id, target_id)
            return "Нельзя проводить действие над своим предком."
        if _is_ancestor(conn, actor_id, target_id):
            return None
        status_row = conn.execute(
            "SELECT status FROM users WHERE user_id = ?",
            (target_id,),
        ).fetchone()
        status = status_row["status"] if status_row else None
        has_parent = _has_parent(conn, target_id)
        if status == "active" and not has_parent:
            if actor_is_ss:
                return None
            logger.info("ОТКАЗ подчинения | actor=%s target=%s reason=unlinked", actor_id, target_id)
            return "Сотрудник не входит в дерево подчинения. Действие доступно старшему составу."
        if actor_is_ss or not has_parent:
            return None
        logger.info("ОТКАЗ подчинения | actor=%s target=%s reason=not_subordinate", actor_id, target_id)
        return "Сотрудник вам не подчиняется."
    except sqlite3.Error as exc:
        logger.error("Ошибка command_refusal(%s, %s): %s", actor_id, target_id, exc)
        return "Не удалось проверить дерево подчинения."
    finally:
        conn.close()

def add_or_update_user(user_id: int, nickname: str, static_id: str,
                       rank: str, status: str, connection=None) -> None:
    with _write(connection) as conn:
        conn.execute(
            """
            INSERT INTO users (user_id, nickname, static_id, rank, status, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                nickname = excluded.nickname,
                static_id = excluded.static_id,
                rank = excluded.rank,
                status = excluded.status,
                updated_at = excluded.updated_at
            """,
            (user_id, nickname, static_id, rank, status,
             _now()),
        )
        _ensure_self(conn, user_id)

def sync_employee_records(members: list[tuple[int, str, str | None]]) -> int:
    """Обновить кадровые записи по ролям, сохранив анкету и подчинение."""
    conn = _connect()
    changed = 0
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            blocked = {
                row["user_id"] for row in conn.execute("SELECT user_id, expires_at FROM blacklist")
                if _blacklist_active(row["expires_at"])
            }
            blocked.update(row[0] for row in conn.execute(
                "SELECT target_id FROM operations WHERE state IN ('started','review')"
            ))
            now = _now()
            for user_id, nickname, rank in members:
                if user_id in blocked:
                    continue
                row = conn.execute(
                    "SELECT nickname, rank, status FROM users WHERE user_id = ?", (user_id,)
                ).fetchone()
                if row is None:
                    conn.execute(
                        "INSERT INTO users (user_id, nickname, static_id, rank, status, updated_at) "
                        "VALUES (?, ?, 'Не указан', ?, 'active', ?)",
                        (user_id, nickname, rank or "Неизвестно", now),
                    )
                    _ensure_self(conn, user_id)
                else:
                    name = nickname if row["nickname"] in ("", "—", "Не указан") else row["nickname"]
                    current_rank = rank or row["rank"]
                    if (name, current_rank, "active") == tuple(row):
                        continue
                    conn.execute(
                        "UPDATE users SET nickname = ?, rank = ?, status = 'active', updated_at = ? "
                        "WHERE user_id = ?", (name, current_rank, now, user_id),
                    )
                changed += 1
        return changed
    finally:
        conn.close()

def get_user(user_id: int) -> dict | None:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM users WHERE user_id = ?", (user_id,)
        ).fetchone()
        return dict(row) if row else None
    except sqlite3.Error as exc:
        logger.error("Ошибка get_user(%s): %s", user_id, exc)
        return None
    finally:
        conn.close()

def set_user_status(user_id: int, status: str) -> None:
    conn = _connect()
    try:
        conn.execute(
            "UPDATE users SET status = ?, updated_at = ? WHERE user_id = ?",
            (status, _now(), user_id),
        )
        conn.commit()
    except sqlite3.Error as exc:
        logger.error("Ошибка set_user_status(%s, %s): %s", user_id, status, exc)
    finally:
        conn.close()

def add_application(user_id: int, user_name: str, nickname: str,
                    static_id: str, rank: str, method: str,
                    message_id: int, docs: str = "", reason: str = "") -> int:
    conn = _connect()
    try:
        cursor = conn.execute(
            """
            INSERT INTO applications
                (user_id, user_name, nickname, static_id, rank, method, message_id, docs, reason)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (user_id, user_name, nickname, static_id, rank, method,
             message_id, docs, reason),
        )
        _link_record(conn, "application", cursor.lastrowid, user_id)
        conn.commit()
        return cursor.lastrowid
    except sqlite3.Error as exc:
        logger.error("Ошибка add_application(%s): %s", user_id, exc)
        return 0
    finally:
        conn.close()

def claim_application(message_id: int) -> tuple | None:
    conn = _connect()
    try:
        cursor = conn.execute(
            """
            UPDATE applications
            SET status = 'processing', updated_at = ?
            WHERE message_id = ? AND status = 'pending'
            """,
            (_now(), message_id),
        )
        conn.commit()
        if cursor.rowcount != 1:
            return None
        row = conn.execute(
            "SELECT * FROM applications WHERE message_id = ?",
            (message_id,),
        ).fetchone()
        return tuple(row) if row else None
    except sqlite3.Error as exc:
        logger.error("Ошибка claim_application(%s): %s", message_id, exc)
        return None
    finally:
        conn.close()

def update_application_status(app_id: int, status: str,
                              reviewer_id: int, reviewer_name: str) -> None:
    conn = _connect()
    try:
        conn.execute(
            """
            UPDATE applications
            SET status = ?, reviewer_id = ?, reviewer_name = ?, updated_at = ?
            WHERE id = ?
            """,
            (status, reviewer_id, reviewer_name,
             _now(), app_id),
        )
        conn.commit()
    except sqlite3.Error as exc:
        logger.error("Ошибка update_application_status(%s): %s", app_id, exc)
    finally:
        conn.close()

def get_application_by_message_id(message_id: int) -> tuple | None:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM applications WHERE message_id = ?", (message_id,)
        ).fetchone()
        return tuple(row) if row else None
    except sqlite3.Error as exc:
        logger.error("Ошибка get_application_by_message_id(%s): %s",
                      message_id, exc)
        return None
    finally:
        conn.close()

def get_user_latest_application(user_id: int) -> tuple | None:
    conn = _connect()
    try:
        row = conn.execute(
            """
            SELECT nickname, static_id, rank FROM applications
            WHERE user_id = ?
            ORDER BY id DESC LIMIT 1
            """,
            (user_id,),
        ).fetchone()
        return tuple(row) if row else None
    except sqlite3.Error as exc:
        logger.error("Ошибка get_user_latest_application(%s): %s",
                      user_id, exc)
        return None
    finally:
        conn.close()

def add_to_blacklist(user_id: int, nickname: str, static_id: str,
                     reason: str, added_by_id: int, added_by_name: str,
                     expires_at: str | None = None, connection=None) -> None:
    with _write(connection) as conn:
        conn.execute(
            """
            INSERT INTO blacklist
                (user_id, nickname, static_id, reason, added_by_id, added_by_name, expires_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                nickname = excluded.nickname,
                static_id = excluded.static_id,
                reason = excluded.reason,
                added_by_id = excluded.added_by_id,
                added_by_name = excluded.added_by_name,
                expires_at = excluded.expires_at
            """,
            (user_id, nickname, static_id, reason, added_by_id,
             added_by_name, expires_at),
        )
        _link_record(conn, "blacklist", user_id, user_id)

def get_last_promotion_time(user_id: int) -> datetime | None:
    try:
        conn = _connect()
    except sqlite3.Error as exc:
        logger.error("Ошибка get_last_promotion_time(%s): %s", user_id, exc)
        raise DatabaseCheckError(f"promotion:{user_id}") from exc
    try:
        row = conn.execute(
            """
            SELECT created_at FROM audit_records
            WHERE target_user_id = ? AND action IN ('Повысить', 'Принять')
            ORDER BY created_at DESC LIMIT 1
            """,
            (user_id,)
        ).fetchone()
        if not row or not row["created_at"]:
            return None
        parsed = parse_stored_time(row["created_at"])
        if parsed is None:
            raise DatabaseCheckError(f"promotion-time:{user_id}")
        return parsed
    except DatabaseCheckError:
        raise
    except sqlite3.Error as exc:
        logger.error("Ошибка get_last_promotion_time(%s): %s", user_id, exc)
        raise DatabaseCheckError(f"promotion:{user_id}") from exc
    finally:
        conn.close()

def remove_from_blacklist(user_id: int, connection=None) -> None:
    with _write(connection) as conn:
        conn.execute("DELETE FROM blacklist WHERE user_id = ?", (user_id,))

def _blacklist_active(expires_at: str | None) -> bool:
    if expires_at is None or str(expires_at).strip() == "":
        return True
    moment = parse_stored_time(str(expires_at))
    if moment is None:
        return True
    return moment > datetime.now(timezone.utc)

def is_blacklisted(user_id: int) -> bool:
    try:
        conn = _connect()
    except sqlite3.Error as exc:
        logger.error("Ошибка is_blacklisted(%s): %s", user_id, exc)
        raise DatabaseCheckError(f"blacklist:{user_id}") from exc
    try:
        row = conn.execute(
            "SELECT expires_at FROM blacklist WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        if row is None:
            return False
        return _blacklist_active(row["expires_at"])
    except sqlite3.Error as exc:
        logger.error("Ошибка is_blacklisted(%s): %s", user_id, exc)
        raise DatabaseCheckError(f"blacklist:{user_id}") from exc
    finally:
        conn.close()

_RECENT_SQL = {
    "application": """
        SELECT created_at FROM applications
        WHERE user_id = ? AND method != 'Увольнение'
        ORDER BY id DESC LIMIT 100
    """,
    "resignation": """
        SELECT created_at FROM applications
        WHERE user_id = ? AND method = 'Увольнение'
        ORDER BY id DESC LIMIT 100
    """,
    "staff": """
        SELECT created_at FROM staff_requests
        WHERE submitter_id = ?
        ORDER BY id DESC LIMIT 100
    """,
}

def count_recent(kind: str, user_id: int, hours: int = 24) -> int:
    sql = _RECENT_SQL.get(kind)
    if sql is None:
        raise ValueError(kind)
    try:
        conn = _connect()
    except sqlite3.Error as exc:
        logger.error("Ошибка count_recent(%s, %s): %s", kind, user_id, exc)
        raise DatabaseCheckError(kind) from exc
    try:
        rows = conn.execute(sql, (user_id,)).fetchall()
    except sqlite3.Error as exc:
        logger.error("Ошибка count_recent(%s, %s): %s", kind, user_id, exc)
        raise DatabaseCheckError(kind) from exc
    finally:
        conn.close()
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    total = 0
    for row in rows:
        moment = parse_stored_time(row["created_at"])
        if moment is not None and moment >= cutoff:
            total += 1
    return total

def reopen_stuck_claims(max_age_minutes: int | None = 15) -> tuple[int, int]:
    cutoff = None
    if max_age_minutes is not None:
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=max_age_minutes)
    conn = _connect()
    try:
        app_ids = []
        for row in conn.execute(
            "SELECT id, updated_at FROM applications WHERE status = 'processing' "
            "AND NOT EXISTS (SELECT 1 FROM operations WHERE target_id = applications.user_id "
            "AND state IN ('started', 'review'))"
        ):
            moment = parse_stored_time(row["updated_at"])
            if cutoff is None or moment is None or moment <= cutoff:
                app_ids.append(row["id"])
        req_ids = []
        for row in conn.execute(
            "SELECT id, updated_at, created_at FROM staff_requests WHERE status = 'processing' "
            "AND NOT EXISTS (SELECT 1 FROM operations WHERE target_id = staff_requests.target_id "
            "AND state IN ('started', 'review'))"
        ):
            moment = parse_stored_time(row["updated_at"]) or parse_stored_time(row["created_at"])
            if cutoff is None or moment is None or moment <= cutoff:
                req_ids.append(row["id"])
        stamp = _now()
        if app_ids:
            conn.executemany(
                "UPDATE applications SET status = 'pending', updated_at = ? WHERE id = ?",
                [(stamp, item_id) for item_id in app_ids],
            )
        if req_ids:
            conn.executemany(
                "UPDATE staff_requests SET status = 'pending', updated_at = ? WHERE id = ?",
                [(stamp, item_id) for item_id in req_ids],
            )
        conn.commit()
        return len(app_ids), len(req_ids)
    except sqlite3.Error as exc:
        logger.error("Ошибка reopen_stuck_claims: %s", exc)
        return 0, 0
    finally:
        conn.close()

def list_expired_blacklist() -> list[dict]:
    conn = _connect()
    try:
        rows = conn.execute(
            """
            SELECT * FROM blacklist
            WHERE expires_at IS NOT NULL AND expires_at != ''
            """
        ).fetchall()
        return [dict(row) for row in rows if not _blacklist_active(row["expires_at"])]
    except sqlite3.Error as exc:
        logger.error("Ошибка list_expired_blacklist: %s", exc)
        return []
    finally:
        conn.close()

def get_blacklist() -> list[tuple]:
    conn = _connect()
    try:
        rows = conn.execute(
            """
            SELECT user_id, nickname, static_id, reason,
                   added_by_name, created_at, expires_at
            FROM blacklist
            ORDER BY created_at DESC
            """
        ).fetchall()
        return [tuple(r) for r in rows]
    except sqlite3.Error as exc:
        logger.error("Ошибка get_blacklist: %s", exc)
        return []
    finally:
        conn.close()

def add_audit_record(*, action: str, target_user_id: int,
                     target_user_name: str, target_static_id: str = "",
                     target_rank: str = "", target_position: str = "",
                     method: str = "", reason: str = "",
                     performed_by_id: int, performed_by_name: str,
                     issued_roles: str = "", removed_roles: str = "", connection=None) -> int:
    with _write(connection) as conn:
        cursor = conn.execute(
            """
            INSERT INTO audit_records
                (action, target_user_id, target_user_name, target_static_id,
                 target_rank, target_position, method, reason,
                 performed_by_id, performed_by_name, issued_roles, removed_roles)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (action, target_user_id, target_user_name, target_static_id,
             target_rank, target_position, method, reason,
             performed_by_id, performed_by_name, issued_roles, removed_roles),
        )
        _link_record(conn, "audit", cursor.lastrowid, target_user_id)
        return cursor.lastrowid

def get_recent_audit_records(limit: int = 20) -> list[tuple]:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM audit_records ORDER BY created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [tuple(r) for r in rows]
    except sqlite3.Error as exc:
        logger.error("Ошибка get_recent_audit_records: %s", exc)
        return []
    finally:
        conn.close()

def get_last_promotion(target_user_id: int) -> dict | None:
    conn = _connect()
    row = None
    try:
        row = conn.execute(
            """
            SELECT reason, performed_by_name, created_at FROM audit_records
            WHERE action = 'Повысить' AND target_user_id = ?
            ORDER BY created_at DESC LIMIT 1
            """,
            (target_user_id,),
        ).fetchone()
        if not row:
            return None
        reason, performer_name, created_at_str = row
    except sqlite3.Error as exc:
        logger.error("Ошибка get_last_promotion(%s): %s", target_user_id, exc)
        return None
    finally:
        conn.close()

    try:
        dt = parse_stored_time(created_at_str)
        if dt is None:
            return None
        dt_local = dt.astimezone()

        today_local = datetime.now().date()
        if dt_local.date() == today_local:
            old_rank = "Неизвестно"
            new_rank = "Неизвестно"

            import re
            m = re.match(r"С (.*?) на (.*?)\.(.*)", reason)
            if m:
                old_rank = m.group(1).strip()
                new_rank = m.group(2).strip()
            elif "С " in reason and " на " in reason:
                parts = reason.split(" на ")
                old_rank = parts[0].replace("С ", "").strip()
                new_rank = parts[1].split(".")[0].strip()

            return {
                "old_rank": old_rank,
                "new_rank": new_rank,
                "performer": performer_name,
                "date": dt_local.strftime("%Y-%m-%d")
            }
    except Exception as e:
        logger.error("Ошибка при проверке даты повышения: %s", e)

    return None

def add_staff_request(*, message_id: int, target_id: int, target_mention: str,
                      action: str, reason: str, old_rank: str, new_rank: str,
                      want_bl: bool | None, bl_duration: str | None,
                      submitter_id: int = 0, submitter_mention: str = "") -> int:
    conn = _connect()
    try:
        cursor = conn.execute(
            """
            INSERT INTO staff_requests
                (message_id, target_id, target_mention, action, reason,
                 old_rank, new_rank, want_bl, bl_duration, status,
                 submitter_id, submitter_mention)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
            """,
            (message_id, target_id, target_mention, action, reason,
             old_rank, new_rank or "", 1 if want_bl else 0, bl_duration or "",
             submitter_id, submitter_mention),
        )
        _link_record(conn, "request", cursor.lastrowid, target_id)
        conn.commit()
        return cursor.lastrowid
    except sqlite3.Error as exc:
        logger.error("Ошибка add_staff_request(%s): %s", target_id, exc)
        return 0
    finally:
        conn.close()

def get_staff_request_by_message_id(message_id: int) -> dict | None:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM staff_requests WHERE message_id = ?", (message_id,)
        ).fetchone()
        return dict(row) if row else None
    except sqlite3.Error as exc:
        logger.error("Ошибка get_staff_request_by_message_id(%s): %s", message_id, exc)
        return None
    finally:
        conn.close()

def claim_staff_request(message_id: int) -> dict | None:
    conn = _connect()
    try:
        cursor = conn.execute(
            """
            UPDATE staff_requests
            SET status = 'processing', updated_at = ?
            WHERE message_id = ? AND status = 'pending'
            """,
            (_now(), message_id),
        )
        conn.commit()
        if cursor.rowcount != 1:
            return None
        row = conn.execute(
            "SELECT * FROM staff_requests WHERE message_id = ?",
            (message_id,),
        ).fetchone()
        return dict(row) if row else None
    except sqlite3.Error as exc:
        logger.error("Ошибка claim_staff_request(%s): %s", message_id, exc)
        return None
    finally:
        conn.close()

def update_staff_request_status(message_id: int, status: str) -> None:
    conn = _connect()
    try:
        conn.execute(
            "UPDATE staff_requests SET status = ?, updated_at = ? WHERE message_id = ?",
            (status, _now(), message_id),
        )
        conn.commit()
    except sqlite3.Error as exc:
        logger.error("Ошибка update_staff_request_status(%s): %s", message_id, exc)
    finally:
        conn.close()

def consume_staff_blacklist(message_id: int) -> dict | None:
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """
            SELECT * FROM staff_requests
            WHERE message_id = ? AND status = 'approved' AND want_bl = 1
            """,
            (message_id,),
        ).fetchone()
        if row is None:
            conn.rollback()
            return None
        cursor = conn.execute(
            """
            UPDATE staff_requests
            SET want_bl = 0, updated_at = ?
            WHERE message_id = ? AND status = 'approved' AND want_bl = 1
            """,
            (_now(), message_id),
        )
        if cursor.rowcount != 1:
            conn.rollback()
            return None
        conn.commit()
        return dict(row)
    except sqlite3.Error as exc:
        logger.error("Ошибка consume_staff_blacklist(%s): %s", message_id, exc)
        return None
    finally:
        conn.close()
