import asyncio
import os
import logging

import disnake
from disnake.ext import commands

from config.settings import settings
from utils.role_policy import unsafe_bot, grant_ids, TEMP_ADMIN_ID
from database import pending_operations, checkpoint_db, init_db, reopen_stuck_claims
from utils.logging_setup import log_access, setup_logging
from views.persistent_panels import PERSISTENT_VIEWS

logger = logging.getLogger("bot")

COGS = (
    "cogs.applications",
    "cogs.audit",
    "cogs.staff_requests",
)

def install_guild_gate(bot: commands.Bot) -> None:
    state = bot._connection
    original = state.parsers["INTERACTION_CREATE"]

    def parse_interaction_create(data: dict) -> None:
        raw_guild = data.get("guild_id")
        guild_id = int(raw_guild) if raw_guild else 0
        if guild_id == settings.guild_id:
            original(data)
            return
        user_id = int(((data.get("member") or {}).get("user") or data.get("user") or {}).get("id") or 0)
        log_access("foreign_guild", actor_id=user_id, allowed=False, detail=str(guild_id))
        asyncio.get_running_loop().create_task(_reject_foreign_interaction(bot, data))

    state.parsers["INTERACTION_CREATE"] = parse_interaction_create

async def _reject_foreign_interaction(bot: commands.Bot, data: dict) -> None:
    try:
        await bot.http.create_interaction_response(
            int(data["id"]),
            data["token"],
            type=disnake.InteractionResponseType.channel_message,
            data={"content": "Бот обслуживает только один сервер.", "flags": 64},
        )
    except Exception:
        logger.exception("Не удалось отклонить interaction чужого сервера")

class GibddBot(commands.Bot):
    def __init__(self) -> None:
        intents = disnake.Intents.default()
        intents.members = True
        intents.message_content = False
        super().__init__(command_prefix=commands.when_mentioned, intents=intents)
        self._panels_initialized = False
        self.security_stop = False

    def setup_bot(self) -> None:
        init_db()

        for row in pending_operations():
            logger.error("event=reconcile op=%s guild=%s actor=%s target=%s state=%s", *row)

        for cog in COGS:
            try:
                self.load_extension(cog)
                logger.info("Ког загружен: %s", cog)
            except Exception as exc:
                logger.exception("Ошибка загрузки %s: %s", cog, exc)
                raise

        for view_cls in PERSISTENT_VIEWS:
            self.add_view(view_cls())

        from cogs.applications import ApplicationActionView, ResignationActionView
        self.add_view(ApplicationActionView())
        self.add_view(ResignationActionView())

        from cogs.staff_requests import StaffBlacklistConfirmView, StaffRequestApprovalView
        self.add_view(StaffRequestApprovalView())
        self.add_view(StaffBlacklistConfirmView())

        from cogs.audit import (
            AuditActionView,
            AuditDemoteUserSelectView,
            AuditPromoteUserSelectView,
            AuditAcceptUserSelectView,
            AuditDismissUserSelectView,
        )
        self.add_view(AuditActionView())
        self.add_view(AuditDemoteUserSelectView())
        self.add_view(AuditPromoteUserSelectView())
        self.add_view(AuditAcceptUserSelectView())
        self.add_view(AuditDismissUserSelectView())
        install_guild_gate(self)
        applications, requests = reopen_stuck_claims(None)
        if applications or requests:
            logger.warning(
                "При запуске возвращены зависшие заявки: %s, рапорты: %s",
                applications,
                requests,
            )

    async def close(self) -> None:
        checkpoint_db()
        await super().close()

    async def check_privileges(self, guild):
        if guild.id != settings.guild_id:
            return False
        if unsafe_bot(guild.me):
            self.security_stop = True
            logger.critical("event=unsafe_bot guild=%s bot=%s temp_admin=%s administrator=%s",
                            guild.id, self.user.id,
                            bool(guild.me and any(r.id == TEMP_ADMIN_ID for r in guild.me.roles)),
                            bool(guild.me and guild.me.guild_permissions.administrator))
            await self.close()
            return False
        return True

    async def on_member_update(self, before, after):
        if after.id == self.user.id:
            await self.check_privileges(after.guild)

    async def on_guild_role_update(self, before, after):
        await self.check_privileges(after.guild)

    async def on_ready(self) -> None:
        guild = self.get_guild(settings.guild_id)
        if guild is None:
            self.security_stop = True
            logger.error("event=guild_unavailable guild=%s", settings.guild_id)
            await self.close()
            return
        if not await self.check_privileges(guild):
            return
        temp_role = guild.get_role(TEMP_ADMIN_ID)
        if temp_role is not None and temp_role.position <= guild.me.top_role.position:
            logger.warning("event=check_hierarchy guild=%s role=%s", guild.id, TEMP_ADMIN_ID)
        logger.info("%s запущен (ID: %s), серверов: %d", self.user, self.user.id, len(self.guilds))

        for warning in settings.validate():
            logger.warning("Конфиг: %s", warning)

        for guild in list(self.guilds):
            if guild.id == settings.guild_id:
                continue
            log_access("foreign_guild", actor_id=0, allowed=False, detail=str(guild.id))
            try:
                await guild.leave()
            except Exception:
                logger.exception("Не удалось выйти с сервера %s", guild.id)

        if self._panels_initialized:
            return
        self._panels_initialized = True

        await asyncio.sleep(2)

        panel_jobs = [
            ("ApplicationsCog", "init_panel"),
            ("AuditCog", "init_panel"),
            ("StaffRequestsCog", "init_panel"),
        ]
        for cog_name, method_name in panel_jobs:
            cog = self.get_cog(cog_name)
            if not cog:
                logger.error("Ког %s не найден для %s", cog_name, method_name)
                continue
            try:
                await getattr(cog, method_name)()
            except Exception as exc:
                logger.exception("Ошибка %s.%s: %s", cog_name, method_name, exc)
        asyncio.create_task(self._roster_update_loop())

    async def _roster_update_loop(self) -> None:
        await self.wait_until_ready()
        while not self.is_closed():
            guild = self.get_guild(settings.guild_id)
            if guild is not None:
                try:
                    from utils.roster_generator import update_blacklist_roster, update_cpps_roster
                    await update_cpps_roster(guild)
                    await update_blacklist_roster(guild)
                except Exception as exc:
                    logger.exception("Ошибка обновления состава: %s", exc)
            await asyncio.sleep(1800)

    async def on_guild_join(self, guild: disnake.Guild) -> None:
        if guild.id == settings.guild_id:
            return
        log_access("foreign_guild_join", actor_id=0, allowed=False, detail=str(guild.id))
        try:
            await guild.leave()
        except Exception:
            logger.exception("Не удалось выйти с сервера %s", guild.id)

    async def on_error(self, event: str, *args, **kwargs) -> None:
        logger.exception("Ошибка в событии %s", event)

    async def on_command_error(self, ctx: commands.Context, error: commands.CommandError) -> None:
        if isinstance(error, commands.CommandNotFound):
            return
        logger.error("Ошибка выполнения команды '%s': %s", ctx.command, error, exc_info=error)

async def main():
    os.umask(0o077)
    setup_logging()
    logger.info("Инициализация бота...")
    startup_errors = settings.startup_errors()
    if TEMP_ADMIN_ID in grant_ids():
        startup_errors.append("Временная админская роль запрещена в настройках выдачи")
    if startup_errors:
        for item in startup_errors:
            logger.error("Конфиг: %s", item)
        raise SystemExit(2)

    bot = GibddBot()
    try:
        bot.setup_bot()
        logger.info("Запуск бота и подключение к Discord API...")
        await bot.start(settings.discord_token)
        if bot.security_stop:
            raise SystemExit(3)
    finally:
        if not bot.is_closed():
            await bot.close()

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
