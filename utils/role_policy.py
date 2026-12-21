"""Single boundary for all member mutations performed by this bot."""
import logging

from config.settings import settings

TEMP_ADMIN_ID = 1369057291235496037
logger = logging.getLogger("bot.security")


def unsafe_bot(member):
    return (member is None or member.guild_permissions.administrator
            or any(r.id == TEMP_ADMIN_ID for r in member.roles))


def allowed_target(target):
    guild = target.guild
    me = guild.me
    return (guild.id == settings.guild_id and not unsafe_bot(me)
            and target.id != me.id and not target.bot)


def protected(role):
    return (
        role.id in (TEMP_ADMIN_ID, settings.ss_role_id)
        or role.id in settings.protected_role_ids
        or role.is_default() or role.managed
        or any(getattr(role.permissions, name) for name in (
            "administrator", "manage_guild", "manage_roles", "manage_channels",
            "manage_webhooks", "ban_members", "kick_members", "moderate_members",
            "mention_everyone",
        ))
    )


def grant_ids():
    return {
        settings.base_role_id, settings.cadet_role_id, settings.cadet_1_role_id,
        settings.recertification_role_id, settings.fired_role_id, settings.blacklist_role_id,
        settings.divider_position_id, settings.divider_department_id,
        settings.divider_rank_id, settings.divider_access_id,
        *settings.department_role_ids.values(), *settings.position_role_ids.values(),
        *settings.ranks_map.values(),
    } - {0}


def check_target(target):
    if not allowed_target(target):
        logger.error("event=target_denied guild=%s target=%s", target.guild.id, target.id)
        raise PermissionError("Кадровое действие над этим участником запрещено")


async def change_roles(target, *roles, reason, remove=False):
    check_target(target)
    guild = target.guild
    permitted = grant_ids()
    for role in roles:
        current = guild.get_role(role.id)
        if (current is None or current.id != role.id or current.guild.id != guild.id or protected(current)
                or current.position >= guild.me.top_role.position
                or (not remove and current.id not in permitted)):
            logger.error("event=role_denied guild=%s target=%s role=%s", guild.id, target.id, role.id)
            raise PermissionError("Защищённая или неразрешённая роль")
    if remove:
        await target.remove_roles(*roles, reason=reason)
    else:
        await target.add_roles(*roles, reason=reason)


async def change_nick(target, *, nick, reason):
    check_target(target)
    await target.edit(nick=nick, reason=reason)
