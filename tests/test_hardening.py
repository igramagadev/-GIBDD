import ast
import logging
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import disnake

import database as db
import main
from scripts.backup_data import backup
from utils import operations, role_policy as policy
from utils.logging_setup import SafeFormatter


class IsolatedDB(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "source.db"
        self.enterContext(patch.object(db, "DB_PATH", str(self.path)))
        db.init_db()
        self.audit = dict(action="Принять", target_user_id=7, target_user_name="user",
                          performed_by_id=4, performed_by_name="actor")

    def application(self):
        app = db.add_application(7, "user", "nick", "10", "rank", "method", 123)
        self.assertTrue(db.claim_application(123))
        return app, db.start_operation(1, 4, 7, "accept")

    def test_application_commits_once(self):
        app, op = self.application()
        db.finish_operation(op, audit=self.audit, application=app, parent=4,
                            employee=("nick", "10", "rank", "active"))
        self.assertEqual(db.get_user(7)["parent_id"], 4)
        self.assertEqual(db.get_application_by_message_id(123)[7], "issued")
        self.assertFalse(db.pending_operations())
        with self.assertRaises(db.DatabaseCheckError):
            db.finish_operation(op, audit=self.audit)
        self.assertEqual(len(db.get_recent_audit_records()), 1)

    def test_rollback_and_restart(self):
        app, op = self.application()
        with patch.object(db, "add_audit_record", return_value=False):
            with self.assertLogs("bot.operations", level="ERROR"):
                self.assertFalse(operations.finish(op, [], audit=self.audit, application=app,
                                                  employee=("nick", "10", "rank", "active")))
        db.init_db()
        self.assertEqual(db.reopen_stuck_claims(None), (0, 0))
        self.assertIsNone(db.get_user(7))
        self.assertEqual(db.pending_operations()[0]["id"], op)
        with self.assertRaises(sqlite3.IntegrityError):
            db.start_operation(1, 4, 7, "retry")

    def test_staff_status_is_atomic(self):
        db.add_staff_request(message_id=24, target_id=7, target_mention="u", action="Fire",
                             reason="test", old_rank="r", new_rank="", want_bl=False, bl_duration="")
        self.assertTrue(db.claim_staff_request(24))
        op = db.start_operation(1, 4, 7, "fire")
        with self.assertRaises(db.DatabaseCheckError):
            db.finish_operation(op, audit=self.audit, staff=25)
        self.assertFalse(db.get_recent_audit_records())
        self.assertEqual(db.reopen_stuck_claims(None), (0, 0))
        db.finish_operation(op, audit=self.audit, staff=24, dismiss=True)
        self.assertEqual(db.get_staff_request_by_message_id(24)["status"], "approved")

    def test_blacklist_and_review(self):
        op = db.start_operation(1, 4, 7, "blacklist")
        with self.assertLogs("bot.database", level="ERROR"):
            db.finish_operation(op, audit=self.audit, review=True, blacklist=dict(
                nickname="name", static_id="1", reason="test", added_by_id=4, added_by_name="a"))
        self.assertTrue(db.is_blacklisted(7))
        self.assertEqual(db.pending_operations()[0]["state"], "review")

    def test_review_blocks_sync_until_reconciled(self):
        op = db.start_operation(1, 4, 7, "accept")
        self.assertEqual(db.sync_employee_records([(7, "nick", "rank")]), 0)
        db.acknowledge_review(op, "reviewer", "T-1")
        self.assertFalse(db.pending_operations())
        self.assertEqual(db.sync_employee_records([(7, "nick", "rank")]), 1)
        with self.assertRaises(db.DatabaseCheckError):
            db.acknowledge_review(op, "reviewer", "T-2")

    def test_confirmation_and_intent_share_transaction(self):
        db.add_staff_request(message_id=52, target_id=7, target_mention="u", action="Fire",
                             reason="test", old_rank="r", new_rank="", want_bl=True, bl_duration="")
        db.update_staff_request_status(52, "approved")
        op = db.start_operation(1, 4, 7, "fire")
        with self.assertRaises(sqlite3.IntegrityError):
            db.start_operation(1, 4, 7, "blacklist", confirmation=52)
        self.assertTrue(db.get_staff_request_by_message_id(52)["want_bl"])
        db.finish_operation(op, audit=self.audit)
        db.start_operation(1, 4, 7, "blacklist", confirmation=52)
        self.assertFalse(db.get_staff_request_by_message_id(52)["want_bl"])
        with self.assertRaises(db.DatabaseCheckError):
            db.start_operation(1, 4, 7, "blacklist", confirmation=52)

    def test_restore_with_open_writer(self):
        with closing(db._connect()) as writer:
            writer.execute("PRAGMA wal_autocheckpoint=0")
            db.add_or_update_user(7, "committed", "1", "rank", "active")
            writer.execute("UPDATE users SET nickname='uncommitted'")
            snapshot = backup(self.path, self.root / "copies")
            writer.rollback()
        self.assertEqual(snapshot.stat().st_mode & 0o777, 0o600)
        with closing(sqlite3.connect(snapshot)) as restored:
            self.assertEqual(restored.execute("SELECT nickname FROM users").fetchone()[0], "committed")
            self.assertEqual(restored.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_invalid_source_never_published(self):
        path = self.root / "missing.db"
        with self.assertRaises(FileNotFoundError):
            backup(path, self.root / "copies")
        self.assertFalse(path.exists())
        path.touch()
        with self.assertRaises(ValueError):
            backup(path, self.root / "copies")
        self.assertFalse(list((self.root / "copies").iterdir()))


class DiscordControls(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        config = replace(main.settings, guild_id=1, base_role_id=42, protected_role_ids=[],
                         ss_role_id=10, ranks_map={"rank": policy.TEMP_ADMIN_ID})
        for module in (main, operations, policy):
            self.enterContext(patch.object(module, "settings", config))
        self.me = NS(id=5, roles=[], guild_permissions=disnake.Permissions.none(), top_role=NS(position=10))
        self.guild = NS(id=1, me=self.me)
        self.target = NS(guild=self.guild, bot=False, id=7, add_roles=AsyncMock(),
                         remove_roles=AsyncMock(), edit=AsyncMock())
        self.role = NS(id=42, permissions=disnake.Permissions.none(), position=2,
                       guild=self.guild, managed=False, is_default=lambda: False)
        self.guild.get_role = lambda role_id: self.role

    async def test_allowed_role(self):
        await policy.change_roles(self.target, self.role, reason="test")
        self.target.add_roles.assert_awaited_once_with(self.role, reason="test")

    async def test_forbidden_role_even_if_configured(self):
        self.role.id = policy.TEMP_ADMIN_ID
        with self.assertRaises(PermissionError):
            await policy.change_roles(self.target, self.role, reason="test")
        self.target.add_roles.assert_not_awaited()

    async def test_protected_and_unconfigured_roles(self):
        for key, value in [("managed", True), ("position", 10), ("id", 999999999),
                           ("permissions", disnake.Permissions(administrator=True))]:
            with patch.object(self.role, key, value), self.assertRaises(PermissionError):
                await policy.change_roles(self.target, self.role, reason="test")
        self.target.add_roles.assert_not_awaited()

    async def test_self_and_bot_never_modified(self):
        for self.target.id, self.target.bot in [(5, False), (6, True)]:
            for remove in (True, False):
                with self.assertRaises(PermissionError):
                    await policy.change_roles(self.target, self.role, remove=remove, reason="test")
            with self.assertRaises(PermissionError):
                await policy.change_nick(self.target, nick="nick", reason="test")
        self.target.add_roles.assert_not_awaited()
        self.target.remove_roles.assert_not_awaited()
        self.target.edit.assert_not_awaited()

    async def test_incident_stops_bot(self):
        bot = NS(user=self.me, close=AsyncMock())
        for self.me.roles, self.me.guild_permissions.administrator in [
            ([NS(id=policy.TEMP_ADMIN_ID)], False), ([], True)
        ]:
            self.assertFalse(await main.GibddBot.check_privileges(bot, self.guild))
            self.assertFalse(policy.allowed_target(self.target))
        self.assertEqual(bot.close.await_count, 2)

    async def test_intent_failure_stops_action(self):
        interaction = NS(guild=self.guild, user=NS(id=4), followup=AsyncMock())
        with patch.object(db, "start_operation", side_effect=sqlite3.OperationalError()), self.assertLogs():
            self.assertIsNone(await operations.prepare(interaction, self.target, "accept"))
        interaction.followup.send.assert_awaited_once()
        self.target.add_roles.assert_not_awaited()

    async def test_unsafe_config_refused_before_login(self):
        with patch.object(main, "setup_logging"), patch.object(main.os, "umask"), \
                patch.object(type(main.settings), "startup_errors", return_value=[]), \
                patch.object(main, "GibddBot") as bot, self.assertLogs(), self.assertRaises(SystemExit):
            await main.main()
        bot.assert_not_called()

    async def test_real_disnake_setup_and_dispatch(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(db, "DB_PATH", str(Path(tmp) / "test.db")):
            bot = main.GibddBot()
            try:
                original = Mock()
                bot._connection.parsers["INTERACTION_CREATE"] = original
                bot.setup_bot()
                self.assertEqual(len(bot.cogs), 3)
                dispatch = bot._connection.parsers["INTERACTION_CREATE"]
                dispatch({"guild_id": "1"})
                original.assert_called_once_with({"guild_id": "1"})
                with patch.object(main, "_reject_foreign_interaction", new_callable=AsyncMock) as reject:
                    dispatch({"guild_id": "2"})
                    await main.asyncio.sleep(0)
                    reject.assert_awaited_once()
                self.assertEqual(original.call_count, 1)
            finally:
                await bot.close()

    async def test_required_extension_failure(self):
        with patch.object(main, "init_db"), patch.object(main, "pending_operations", return_value=[]):
            bot = Mock()
            bot.load_extension.side_effect = RuntimeError("test")
            with self.assertLogs(), self.assertRaises(RuntimeError):
                main.GibddBot.setup_bot(bot)


class RuntimeControls(unittest.TestCase):
    def test_only_policy_mutates_roles(self):
        for folder in ("cogs", "views", "utils"):
            for path in Path(folder).glob("*.py"):
                if path.name == "role_policy.py":
                    continue
                for node in ast.walk(ast.parse(path.read_text())):
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                        self.assertNotIn(node.func.attr, {"add_roles", "remove_roles"}, str(path))
                        if node.func.attr == "edit":
                            self.assertFalse({"roles", "nick"} & {k.arg for k in node.keywords}, str(path))

    def test_clean_start_without_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run([sys.executable, "-c",
                "import dotenv; dotenv.load_dotenv=lambda:None; import main; main.asyncio.run(main.main())"],
                env={"PATH": os.environ["PATH"], "LOG_DIR": tmp + "/data/logs"},
                capture_output=True, timeout=20)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertTrue((Path(tmp) / "data/logs/bot.log").exists())

    def test_logging_redaction(self):
        record = logging.makeLogRecord({"msg": "token123\nhttps://example.org/doc"})
        with patch.dict(os.environ, DISCORD_BOT_TOKEN="token123"):
            self.assertEqual(SafeFormatter().format(record), r"[secret]\n[url]")
