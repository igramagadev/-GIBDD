import logging
import sqlite3

import database
from config.settings import settings
from utils.role_policy import allowed_target, unsafe_bot

logger = logging.getLogger("bot.operations")
ERROR = "Операция остановлена. Перед повтором сверьте журнал операций и роли Discord."


def begin(guild, actor, target_id, member, intent, *, confirmation=None):
    if (guild.id != settings.guild_id or unsafe_bot(guild.me) or target_id == guild.me.id
            or (member is not None and (member.id != target_id or not allowed_target(member)))):
        logger.error("event=target_denied guild=%s actor=%s target=%s", guild.id, actor, target_id)
        return None
    try:
        return database.start_operation(guild.id, actor, target_id, intent, confirmation=confirmation)
    except (sqlite3.Error, database.DatabaseCheckError):
        logger.exception("event=start_failed guild=%s actor=%s target=%s", guild.id, actor, target_id)
        return None


async def prepare(interaction, target, intent):
    op = begin(interaction.guild, interaction.user.id, target.id, target, intent)
    if not op:
        await interaction.followup.send(ERROR, ephemeral=True)
    return op


def finish(op, errors, **changes):
    try:
        database.finish_operation(op, review=bool(errors), **changes)
        return True
    except (sqlite3.Error, database.DatabaseCheckError):
        logger.exception("event=commit_failed op=%s", op)
        return False


async def complete(interaction, op, errors, **changes):
    if finish(op, errors, **changes):
        return True
    await interaction.followup.send(f"{ERROR} ID {op}", ephemeral=True)
    return False
