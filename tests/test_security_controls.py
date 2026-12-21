import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch


class SecurityControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.env = patch.dict(os.environ)
        cls.env.start()
        cls.addClassCleanup(cls.env.stop)
        os.environ["DATABASE_PATH"] = str(Path(cls._tmp.name) / "bot.db")
        os.environ["DISCORD_BOT_TOKEN"] = "test"
        os.environ["GUILD_ID"] = "1"
        import database
        import utils.helpers as helpers
        path = patch.object(database, "DB_PATH", os.environ["DATABASE_PATH"])
        path.start()
        cls.addClassCleanup(path.stop)
        cls.database = database
        cls.helpers = helpers
        database.init_db()

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_sanitize_breaks_mentions_and_fences(self):
        text = self.helpers.sanitize_user_text("```@everyone <@123> <\u202eabc")
        self.assertNotIn("```", text)
        self.assertNotIn("@everyone", text)
        self.assertNotIn("<@123>", text)
        self.assertNotIn("\u202e", text)

    def test_docs_url_allows_https_only(self):
        self.assertTrue(self.helpers.validate_docs_url("https://example.com/a"))
        self.assertFalse(self.helpers.validate_docs_url("javascript:alert(1)"))
        self.assertFalse(self.helpers.validate_docs_url("data:text/html,hi"))
        self.assertFalse(self.helpers.validate_docs_url("https://localhost"))

    def test_rank_ceiling_protects_leader_and_higher_rank(self):
        refusal = self.helpers.rank_ceiling_refusal
        self.assertIsNone(refusal(5, 3, actor_is_leader=False, target_is_leader=False))
        self.assertIsNotNone(refusal(3, 5, actor_is_leader=False, target_is_leader=False))
        self.assertIsNotNone(refusal(9, 1, actor_is_leader=False, target_is_leader=True))
        self.assertIsNone(refusal(-1, 9, actor_is_leader=True, target_is_leader=True))

    def test_command_refusal_does_not_write_and_lets_senior_past_ancestor(self):
        database = self.database
        self.assertTrue(database.link_user_parent(2, 1))
        before = self._tree_count()
        blocked = database.command_refusal(2, 1, actor_is_ss=False)
        allowed = database.command_refusal(2, 1, actor_is_ss=True)
        self.assertIn("предком", blocked)
        self.assertIsNone(allowed)
        self.assertEqual(before, self._tree_count())
        database.command_refusal(99, 100, actor_is_ss=False)
        self.assertIsNone(database.get_user(99))

    def test_blacklist_check_fails_closed_when_database_is_closed(self):
        database = self.database
        database.add_to_blacklist(5, "Ник", "1", "причина", 9, "actor")
        self.assertTrue(database.is_blacklisted(5))
        original = database._connect
        def broken():
            raise database.sqlite3.OperationalError("locked")
        database._connect = broken
        try:
            with self.assertRaises(database.DatabaseCheckError):
                database.is_blacklisted(5)
            with self.assertRaises(database.DatabaseCheckError):
                database.get_last_promotion_time(5)
        finally:
            database._connect = original

    def test_recent_limit_and_stuck_claims_reopen(self):
        database = self.database
        message_id = 50
        app_id = database.add_application(7, "user", "ник", "10", "Рядовой", "Собеседование", message_id)
        self.assertGreater(app_id, 0)
        self.assertEqual(database.count_recent("application", 7, 24), 1)
        claimed = database.claim_application(message_id)
        self.assertIsNotNone(claimed)
        apps, _requests = database.reopen_stuck_claims(None)
        self.assertGreaterEqual(apps, 1)
        current = database.get_application_by_message_id(message_id)
        self.assertEqual(current[7], "pending")

    def test_employee_sync_recovers_after_downtime(self):
        from cogs import applications
        db = self.database
        base, rank, fired, blocked = [SimpleNamespace(id=i) for i in range(10, 14)]
        guild = Mock(chunked=False, chunk=AsyncMock())
        guild.get_role.side_effect = {10: base, 11: rank}.get
        config = SimpleNamespace(guild_id=1, base_role_id=10, ranks=["Сержант"],
                                 ranks_map={"Сержант": 11}, fired_role_id=12,
                                 blacklist_role_id=13, recertification_role_id=14)
        base.members = [
            SimpleNamespace(id=i, roles=[base, rank, *extra], bot=i == 106, display_name="Отдел | Иван")
            for i, extra in [(101, []), (102, []), (103, [fired]), (104, [blocked]),
                             (105, []), (106, [])]
        ]
        db.add_or_update_user(102, "Имя из анкеты", "123", "Рядовой", "fired")
        db.link_user_parent(102, 110)
        db.add_to_blacklist(105, "Иван", "1", "причина", 9, "actor")
        bot = Mock(wait_until_ready=AsyncMock())
        bot.get_guild.return_value = guild
        with patch.object(applications, "settings", config), patch.object(self.helpers, "settings", config):
            asyncio.run(applications.ApplicationsCog.sync_db_task.coro(SimpleNamespace(bot=bot)))
        guild.chunk.assert_awaited_once()
        self.assertEqual(db.get_user(101)["nickname"], "Иван")
        restored = db.get_user(102)
        self.assertEqual([restored[k] for k in ("status", "rank", "nickname", "static_id", "parent_id")],
                         ["active", "Сержант", "Имя из анкеты", "123", 110])
        for user_id in (103, 104, 105, 106):
            self.assertIsNone(db.get_user(user_id))
        self.assertEqual(db.sync_employee_records([(102, "Иван", "Сержант")]), 0)

    def test_promotion_request_outside_tree(self):
        from cogs import staff_requests as requests
        target = SimpleNamespace(id=120, roles=[])
        guild = Mock()
        guild.get_member.return_value = target
        interaction = SimpleNamespace(user=SimpleNamespace(id=121, roles=[]), guild=guild,
                                      response=AsyncMock())
        self.database.add_or_update_user(120, "Иван", "1", "Рядовой", "active")
        self.database.link_user_parent(120, 122)
        config = SimpleNamespace(ranks=["Рядовой", "Старшина"], base_role_id=0,
                                 fired_role_id=0, ss_role_id=0, leader_id=0)
        async def exercise():
            requests._set_req_session(121, {"target_id": 120, "old_rank": "Старшина"})
            view = requests.StaffRequestActionSelectView()
            for action in ("Promote", "Demote", "Fire"):
                view.select_action._selected_values = [action]
                await view.action_callback(interaction)
        with patch.object(requests, "settings", config), patch.object(self.helpers, "settings", config), \
                patch.object(requests, "member_rank_name", return_value="Рядовой"), \
                patch.object(requests, "get_member_rank_index", return_value=1), \
                patch.object(requests, "promotion_cooldown_notice", return_value=""), \
                patch.object(requests, "_ephemeral_v2", new_callable=AsyncMock) as show_ranks, \
                patch.object(requests, "_request_sessions", {}):
            asyncio.run(exercise())
            show_ranks.assert_awaited_once()
            self.assertEqual(interaction.response.send_message.await_count, 2)
            self.assertEqual(requests._get_req_session(121)["action"], "Promote")

    def test_staff_blacklist_flag_is_single_use(self):
        database = self.database
        message_id = 80
        saved = database.add_staff_request(
            message_id=message_id,
            target_id=7,
            target_mention="<@7>",
            action="Fire",
            reason="рапорт",
            old_rank="Сержант",
            new_rank="",
            want_bl=True,
            bl_duration="15 дней",
            submitter_id=3,
        )
        self.assertGreater(saved, 0)
        database.update_staff_request_status(message_id, "approved")
        first = database.consume_staff_blacklist(message_id)
        second = database.consume_staff_blacklist(message_id)
        self.assertIsNotNone(first)
        self.assertEqual(first["target_id"], 7)
        self.assertIsNone(second)

    def _tree_count(self) -> int:
        conn = self.database._connect()
        try:
            return conn.execute("SELECT COUNT(*) FROM user_tree").fetchone()[0]
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
