from utils.role_policy import change_nick, change_roles
from utils.operations import ERROR, begin, finish
from utils.role_policy import protected as is_protected_role
import re
import time
import datetime
import logging
from urllib.parse import urlparse

import disnake

from config.settings import settings, MIN_MANAGE_RANK, SERGEANT_RANK

logger = logging.getLogger("bot.helpers")
_MENTION_MARKUP = re.compile(r"<@[!&]?[0-9]+>")
_HIDDEN_CHARS = re.compile(
    r"[\u0000-\u0008\u000b-\u001f\u007f\u200c-\u200f\u202a-\u202e\u2066-\u2069\ufeff]"
)

SEPARATE_BATTALION = "1-й Отдельный Батальон"
SECOND_BATTALION = "2-й Отдельный Батальон"

_ACADEMY_DEPTS = frozenset({"", "нет", "академия гибдд", "академия"})
# БМТО больше нет
_REMOVED_DEPTS = frozenset({"бмто", "мто"})
_LEGACY_BATTALIONS = frozenset({
    "1-й батальон 1 полка",
    "2-й батальон 1 полка",
    "3-й батальон 1 полка",
    "1бп", "2бп", "3бп",
})

def canonical_dept(name: str | None) -> str:
    cleaned = (name or "").strip()
    if cleaned in _LEGACY_BATTALIONS or cleaned.lower() in _LEGACY_BATTALIONS:
        return SEPARATE_BATTALION
    if cleaned.lower() in _REMOVED_DEPTS:
        return "Нет"
    return cleaned or "Нет"

def resolve_department_role_id(name: str | None) -> int | None:
    if not name:
        return None
    canon = canonical_dept(name)
    for key in (name, canon):
        role_id = settings.department_role_ids.get(key)
        if role_id:
            return role_id
    if canon == SEPARATE_BATTALION:
        for legacy in ("1БП", "1-й батальон 1 полка"):
            legacy_id = settings.department_role_ids.get(legacy)
            if legacy_id:
                return legacy_id
    return None

def list_departments() -> list[str]:
    seen: list[str] = []
    for name in settings.department_role_ids:
        # БМТО больше нет
        if name.strip().lower() in _REMOVED_DEPTS:
            continue
        canon = canonical_dept(name)
        if not canon or canon == "Нет" or canon in seen:
            continue
        seen.append(canon)
    return seen

def member_department(member: disnake.Member, guild: disnake.Guild) -> str:
    fallback = None
    for dept_name, role_id in settings.department_role_ids.items():
        # БМТО больше нет
        if dept_name.strip().lower() in _REMOVED_DEPTS:
            continue
        role = guild.get_role(role_id)
        if role and role in member.roles:
            canon = canonical_dept(dept_name)
            if canon == SEPARATE_BATTALION:
                return canon
            if fallback is None:
                fallback = canon
    return fallback or "Нет"

def separate_battalion_pings(dept: str | None) -> str:
    if canonical_dept(dept) != SEPARATE_BATTALION:
        return ""
    parts = []
    if settings.cmdr_1_role_id:
        parts.append(f"<@&{settings.cmdr_1_role_id}>")
    if settings.dep_cmdr_1_role_id:
        parts.append(f"<@&{settings.dep_cmdr_1_role_id}>")
    return " ".join(parts)

_MODAL_CACHE_TTL = 1800
_MODAL_CACHE_MAX_SIZE = 1000

MODAL_CACHE: dict[int, dict] = {}

def _cleanup_modal_cache() -> None:
    now = time.monotonic()
    expired = [
        uid for uid, data in MODAL_CACHE.items()
        if now - data.get("_ts", 0) > _MODAL_CACHE_TTL
    ]
    for uid in expired:
        del MODAL_CACHE[uid]

    if len(MODAL_CACHE) > _MODAL_CACHE_MAX_SIZE:
        sorted_entries = sorted(
            MODAL_CACHE.items(), key=lambda x: x[1].get("_ts", 0)
        )
        to_remove = len(MODAL_CACHE) - _MODAL_CACHE_MAX_SIZE
        for uid, _ in sorted_entries[:to_remove]:
            del MODAL_CACHE[uid]

_BLOCKED_SCHEMES = frozenset({"javascript", "data", "file", "vbscript", "ftp"})
_MAX_URL_LENGTH = 2048

def validate_docs_url(url: str) -> bool:
    if not url or not url.strip():
        return False

    url = url.strip()

    if len(url) > _MAX_URL_LENGTH:
        return False

    try:
        parsed = urlparse(url)
    except Exception:
        return False

    if parsed.scheme.lower() not in ("http", "https"):
        return False

    if not parsed.netloc or "." not in parsed.netloc:
        return False

    full_lower = url.lower()
    for scheme in _BLOCKED_SCHEMES:
        if f"{scheme}:" in full_lower:
            return False

    return True

def can_manage_role(bot_member: disnake.Member | None, role: disnake.Role | None) -> bool:
    if not role or not bot_member:
        return False
    return bot_member.top_role.position > role.position

def has_staff_role(member: disnake.Member, guild: disnake.Guild) -> bool:
    role_id = settings.ss_role_id
    if not role_id:
        return False
    staff_role = guild.get_role(role_id)
    if not staff_role:
        return False
    return staff_role in member.roles

def promotion_cooldown_deadline(last_promo: datetime.datetime, rank: str, now: datetime.datetime | None = None) -> datetime.datetime | None:
    lowest = settings.ranks[0].strip().casefold() if settings.ranks else ""
    if lowest and (rank or "").strip().casefold() == lowest:
        return None
    msk = datetime.timezone(datetime.timedelta(hours=3))
    if last_promo.tzinfo is None:
        last_promo = last_promo.replace(tzinfo=datetime.datetime.now().astimezone().tzinfo)
    current = now or datetime.datetime.now(msk)
    if current.tzinfo is None:
        current = current.replace(tzinfo=datetime.datetime.now().astimezone().tzinfo)
    last_msk = last_promo.astimezone(msk)
    now_msk = current.astimezone(msk)
    midnight = (last_msk + datetime.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    if now_msk >= midnight:
        return None
    return midnight

def promotion_cooldown_notice(user_id: int, rank: str) -> str:
    from database import DatabaseCheckError, get_last_promotion_time
    try:
        last_promo = get_last_promotion_time(user_id)
    except DatabaseCheckError:
        return "Не удалось проверить кулдаун повышения. Действие остановлено."
    if last_promo is None:
        return ""
    deadline = promotion_cooldown_deadline(last_promo, rank)
    if deadline is None:
        return ""
    stamp = int(deadline.timestamp())
    return (
        "### Кулдаун\n"
        "У сотрудника действует **1КД**.\n"
        f"Повысить можно после полуночи, <t:{stamp}:t> МСК · <t:{stamp}:R>."
    )

def employee_refusal(member, user_db: dict | None, *, self_target: bool) -> str | None:
    employed = bool(user_db) and (user_db.get("status") or "") == "active"
    roles = getattr(member, "roles", ())
    if employed and settings.fired_role_id and any(role.id == settings.fired_role_id for role in roles):
        employed = False
    if employed and settings.base_role_id and not any(role.id == settings.base_role_id for role in roles):
        employed = False
    if employed and member is None:
        employed = False
    if employed:
        return None
    if self_target:
        return "Вы не являетесь сотрудником."
    return "Он не является сотрудником."

def get_member_rank_index(member: disnake.Member, guild: disnake.Guild | None = None) -> int:
    ranks = settings.ranks
    target_guild = guild or getattr(member, "guild", None)
    for idx in range(len(ranks) - 1, -1, -1):
        rank_name = ranks[idx]
        if not target_guild:
            continue
        role_id = settings.ranks_map.get(rank_name)
        if not role_id:
            continue
        role = target_guild.get_role(role_id)
        if role and role in member.roles:
            return idx
    return -1

def can_manage_staff(member: disnake.Member, guild: disnake.Guild) -> bool:
    if not has_staff_role(member, guild):
        return False
    ranks = settings.ranks
    captain_idx = -1
    for i, r in enumerate(ranks):
        if r == MIN_MANAGE_RANK:
            captain_idx = i
            break
    if captain_idx == -1:
        return False
    return get_member_rank_index(member, guild) >= captain_idx

def is_ss(member: disnake.Member) -> bool:
    if not settings.ss_role_id:
        return False
    return any(r.id == settings.ss_role_id for r in member.roles)

def is_leader(member: disnake.abc.User) -> bool:
    return bool(settings.leader_id) and member.id == settings.leader_id

def is_senior(member: disnake.Member) -> bool:
    return is_leader(member) or is_ss(member)

def role_can_be_granted(bot_member: disnake.Member | None, role: disnake.Role | None) -> bool:
    return can_manage_role(bot_member, role) and not is_protected_role(role)

def can_manage_applications(member: disnake.Member, guild: disnake.Guild | None = None) -> bool:
    return is_senior(member)

def can_manage_audit(member: disnake.Member) -> bool:
    return is_senior(member)

def can_manage_resignations(member: disnake.Member) -> bool:
    return is_senior(member)

def get_staff_title(member: disnake.Member, guild: disnake.Guild) -> str:
    ranks = settings.ranks
    for idx in range(len(ranks) - 1, -1, -1):
        rank_name = ranks[idx]
        role_id = settings.ranks_map.get(rank_name)
        if not role_id:
            continue
        role = guild.get_role(role_id)
        if role and role in member.roles:
            return f"{rank_name} {member.display_name}"
    return member.display_name

_RANK_ALIASES = {
    "мл. сержант": "младший сержант",
    "мл.сержант": "младший сержант",
    "мл.сержант полиции": "младший сержант",
    "ст. сержант": "старший сержант",
    "ст.сержант": "старший сержант",
    "ст. прапорщик": "старший прапорщик",
    "ст.прапорщик": "старший прапорщик",
    "мл. лейтенант": "младший лейтенант",
    "мл.лейтенант": "младший лейтенант",
    "ст. лейтенант": "старший лейтенант",
    "ст.лейтенант": "старший лейтенант",
}

def canonical_rank(rank_name: str | None) -> str | None:
    cleaned = (rank_name or "").strip().lower()
    if not cleaned:
        return None
    cleaned = _RANK_ALIASES.get(cleaned, cleaned)
    for rank in settings.ranks:
        if rank.strip().lower() == cleaned:
            return rank
    return None

def get_rank_index(rank_name: str) -> int:
    official = canonical_rank(rank_name)
    if not official:
        return -1
    for index, rank in enumerate(settings.ranks):
        if rank == official:
            return index
    return -1

def member_rank_name(member: disnake.Member, guild: disnake.Guild | None = None) -> str | None:
    index = get_member_rank_index(member, guild)
    if index < 0:
        return None
    return settings.ranks[index]

def rank_grant_refusal(member: disnake.Member, rank_name: str, guild: disnake.Guild | None = None) -> str | None:
    official = canonical_rank(rank_name)
    if not official:
        return "Звание не из списка. Роль не выдана."
    if is_leader(member):
        return None
    performer_index = get_member_rank_index(member, guild or getattr(member, "guild", None))
    if performer_index < 0:
        return "У вас нет роли звания. Выдать роль нельзя."
    if get_rank_index(official) > performer_index:
        return "Нельзя выдать звание выше своего."
    return None

def is_rank_sergeant_or_above(rank_name: str) -> bool:
    sgt_idx = get_rank_index(SERGEANT_RANK)
    rank_idx = get_rank_index(rank_name)
    if sgt_idx == -1 or rank_idx == -1:
        return False
    return rank_idx >= sgt_idx

async def send_dm(user: disnake.abc.User, embed: disnake.Embed = None, components: list = None) -> bool:
    try:
        await user.send(
            embed=embed,
            components=components,
            allowed_mentions=disnake.AllowedMentions.none(),
        )
        return True
    except (disnake.Forbidden, disnake.HTTPException):
        return False

def plain_name(name: str) -> str:
    text = (name or "").strip()
    if " | " in text:
        text = text.rsplit(" | ", 1)[-1].strip()
    return text or "Сотрудник"

def status_nick(prefix: str, name: str) -> str:
    base = plain_name(name)
    nick = f"{prefix} | {base}"
    if len(nick) <= 32:
        return nick
    room = 32 - len(prefix) - 3
    if room > 0:
        return f"{prefix} | {base[:room]}"
    return prefix[:32]

def sanitize_user_text(text: str) -> str:
    cleaned = _HIDDEN_CHARS.sub("", text or "")
    cleaned = cleaned.replace("`", "")
    cleaned = _MENTION_MARKUP.sub(lambda match: match.group(0).replace("@", "@\u200b"), cleaned)
    return (
        cleaned
        .replace("@everyone", "@\u200beveryone")
        .replace("@here", "@\u200bhere")
        .strip()
    )


def discord_reason(action: str, actor_id: int, target_id: int = 0) -> str:
    text = f"{action} actor:{actor_id}"
    if target_id:
        text += f" target:{target_id}"
    return text[:512]


def channel_matches(interaction, *allowed: int) -> bool:
    channel = getattr(interaction, "channel", None)
    found = set()
    channel_id = getattr(channel, "id", None)
    if channel_id:
        found.add(int(channel_id))
    parent_id = getattr(channel, "parent_id", None)
    if parent_id:
        found.add(int(parent_id))
    allowed_ids = {item for item in allowed if item}
    return bool(allowed_ids) and bool(found & allowed_ids)


def official_method(value: str) -> str | None:
    cleaned = (value or "").strip()
    if not cleaned:
        return None
    for name in settings.application_methods:
        if name.casefold() == cleaned.casefold():
            return name
    return None


def rank_ceiling_refusal(
    actor_index: int,
    target_index: int,
    *,
    actor_is_leader: bool,
    target_is_leader: bool,
) -> str | None:
    if target_is_leader and not actor_is_leader:
        return "Лидер защищён от увольнения и чёрного списка."
    if actor_is_leader:
        return None
    if actor_index < 0:
        return "У вас нет роли звания. Действие остановлено."
    if target_index > actor_index:
        return "Нельзя применить взыскание к званию выше своего."
    return None


def punitive_refusal(
    actor: disnake.Member,
    guild: disnake.Guild | None,
    target: disnake.Member | None,
    target_id: int,
    stored_rank: str | None = None,
) -> str | None:
    actor_index = get_member_rank_index(actor, guild) if guild is not None else -1
    target_index = -1
    if target is not None and guild is not None:
        target_index = get_member_rank_index(target, guild)
    if target_index < 0 and stored_rank:
        target_index = get_rank_index(stored_rank)
    return rank_ceiling_refusal(
        actor_index,
        target_index,
        actor_is_leader=is_leader(actor),
        target_is_leader=bool(settings.leader_id) and target_id == settings.leader_id,
    )


def blacklist_block_message(user_id: int) -> str | None:
    from database import DatabaseCheckError, is_blacklisted
    try:
        listed = is_blacklisted(user_id)
    except DatabaseCheckError:
        return "Не удалось проверить чёрный список. Действие остановлено."
    if listed:
        return "Пользователь в Чёрном Списке. Обработка остановлена."
    return None


def intake_limit_message(kind: str, user_id: int) -> str | None:
    from database import DatabaseCheckError, count_recent
    limits = {
        "application": settings.application_daily_limit,
        "resignation": settings.resignation_daily_limit,
        "staff": settings.staff_request_daily_limit,
    }
    limit = limits.get(kind, 0)
    if limit <= 0:
        return None
    try:
        count = count_recent(kind, user_id, 24)
    except DatabaseCheckError:
        return "Не удалось проверить лимит отправок. Действие остановлено."
    if count >= limit:
        return f"Лимит на 24 часа исчерпан ({limit})."
    return None


async def report_security(guild: disnake.Guild | None, text: str) -> None:
    logger.warning("БЕЗОПАСНОСТЬ | %s", text)
    if guild is None or not settings.audit_log_channel_id:
        return
    channel = guild.get_channel(settings.audit_log_channel_id)
    if channel is None:
        try:
            channel = await guild.fetch_channel(settings.audit_log_channel_id)
        except Exception:
            logger.exception("Канал аудита недоступен для сигнала безопасности")
            return
    try:
        await send_notice(channel, sanitize_user_text(text)[:1500])
    except Exception:
        logger.exception("Не удалось отправить сигнал безопасности")

async def send_notice(channel, text: str, *, mentions: disnake.AllowedMentions | None = None) -> None:
    container = disnake.ui.Container(
        disnake.ui.TextDisplay(text[:4000]),
        accent_colour=disnake.Colour(0x2C2F33),
    )
    await channel.send(
        components=[container],
        allowed_mentions=mentions or disnake.AllowedMentions.none(),
    )

async def _blacklist_channel(guild: disnake.Guild):
    if not settings.blacklist_channel_id:
        return None
    channel = guild.get_channel(settings.blacklist_channel_id)
    if channel is not None:
        return channel
    try:
        return await guild.fetch_channel(settings.blacklist_channel_id)
    except Exception as exc:
        logger.error("Канал ЧС %s недоступен: %s", settings.blacklist_channel_id, exc)
        return None

async def give_blacklist(
    guild: disnake.Guild,
    member: disnake.Member | None,
    *,
    user_id: int,
    nickname: str,
    static_id: str,
    reason: str,
    duration_str: str,
    added_by: disnake.abc.User,
    confirmation: int | None = None,
) -> list[str]:

    errors: list[str] = []
    expires_at_dt, duration_error = blacklist_deadline(duration_str)
    if duration_error:
        return [duration_error]
    expires_at = expires_at_dt.isoformat() if expires_at_dt else None
    duration_display = "Навсегда" if expires_at_dt is None else duration_str.strip()
    nickname = sanitize_user_text(nickname)
    static_id = sanitize_user_text(static_id)
    reason = sanitize_user_text(reason)

    op = begin(guild, added_by.id, user_id, member, "blacklist", confirmation=confirmation)
    if not op:
        return [ERROR]
    blacklist = dict(
        nickname=plain_name(nickname),
        static_id=static_id or "Не указан",
        reason=reason,
        added_by_id=added_by.id,
        added_by_name=str(added_by),
        expires_at=expires_at,
    )

    if member is not None:
        bot_member = guild.me
        role = guild.get_role(settings.blacklist_role_id) if settings.blacklist_role_id else None
        if role is None:
            errors.append("Роль ЧС не найдена")
        elif role_can_be_granted(bot_member, role):
            try:
                if role not in member.roles:
                    await change_roles(member, role, reason=discord_reason("ЧС", added_by.id, user_id) + f" op:{op}")
            except Exception as exc:
                errors.append(f"Роль ЧС: {exc}")
        else:
            errors.append("Роль ЧС выше роли бота")
        try:
            await change_nick(member,
                nick=status_nick("Уволен + ЧС", nickname or member.display_name),
                reason=discord_reason("ЧС ник", added_by.id, user_id) + f" op:{op}",
            )
        except Exception as exc:
            errors.append(f"Ник ЧС: {exc}")

    if not finish(op, errors, blacklist=blacklist, audit=dict(
            action="Чёрный список",
            target_user_id=user_id,
            target_user_name=nickname or str(user_id),
            target_static_id=static_id,
            reason=f"{duration_display}. {reason}",
            performed_by_id=added_by.id,
            performed_by_name=str(added_by),
    )):
        return [ERROR]
    pings = " ".join(f"<@&{role_id}>" for role_id in settings.blacklist_ping_roles if role_id)
    mention = member.mention if member is not None else f"<@{user_id}>"
    text = (
        (f"{pings}\n" if pings else "")
        + "**Чёрный список**\n"
        + f"**Сотрудник:** {plain_name(nickname)} | {static_id or 'Не указан'} | {mention}\n"
        + f"**Выдал:** {getattr(added_by, 'display_name', added_by)} | {added_by.mention}\n"
        + f"**Срок:** {duration_display}\n"
        + f"**Причина:** {reason}"
    )
    channel = await _blacklist_channel(guild)
    if channel is None:
        errors.append("Канал ЧС не найден")
    else:
        try:
            await send_notice(
                channel,
                text,
                mentions=disnake.AllowedMentions(everyone=False, users=False, roles=True),
            )
        except Exception as exc:
            logger.error("Не удалось отправить уведомление в ЧС: %s", exc)
            errors.append(f"Канал ЧС: {exc}")
    _schedule_blacklist_roster(guild)
    await report_security(
        guild,
        f"Чёрный список: user={user_id} actor={added_by.id} срок={duration_display}",
    )
    return errors

async def take_blacklist(
    guild: disnake.Guild,
    user_id: int,
    *,
    reason: str,
    actor: disnake.abc.User | None,
) -> list[str]:

    errors: list[str] = []
    reason = sanitize_user_text(reason)
    member = guild.get_member(user_id)
    if member is None:
        try:
            member = await guild.fetch_member(user_id)
        except disnake.NotFound:
            member = None
        except disnake.HTTPException:
            return [ERROR]

    op = begin(guild, actor.id if actor else 0, user_id, member, "unlist")
    if not op:
        return [ERROR]
    if member is not None:
        bot_member = guild.me
        role = guild.get_role(settings.blacklist_role_id) if settings.blacklist_role_id else None
        if role and role in member.roles:
            if can_manage_role(bot_member, role):
                try:
                    await change_roles(member, role, remove=True,
                        reason=discord_reason("Снятие ЧС", actor.id if actor is not None else 0, user_id) + f" op:{op}",
                    )
                except Exception as exc:
                    errors.append(f"Снять роль ЧС: {exc}")
            else:
                errors.append("Роль ЧС выше роли бота")
        fired = guild.get_role(settings.fired_role_id) if settings.fired_role_id else None
        try:
            if fired and fired in member.roles:
                nick = status_nick("Уволен", member.display_name)
            else:
                nick = plain_name(member.display_name)[:32]
            await change_nick(member,
                nick=nick,
                reason=discord_reason("Снятие ЧС ник", actor.id if actor is not None else 0, user_id) + f" op:{op}",
            )
        except Exception as exc:
            errors.append(f"Ник: {exc}")

    if not finish(op, errors, unlist=True, audit=dict(
            action="Снятие ЧС",
            target_user_id=user_id,
            target_user_name=member.display_name if member is not None else str(user_id),
            reason=reason,
            performed_by_id=actor.id if actor is not None else 0,
            performed_by_name=str(actor) if actor is not None else "срок истёк",
    )):
        return [ERROR]
    mention = member.mention if member is not None else f"<@{user_id}>"
    actor_line = actor.mention if actor is not None else "срок истёк"
    text = (
        "**Снятие с чёрного списка**\n"
        f"**Сотрудник:** {mention}\n"
        f"**Причина:** {reason}\n"
        f"**Инициатор:** {actor_line}"
    )
    channel = await _blacklist_channel(guild)
    if channel is not None:
        try:
            await send_notice(
                channel,
                text,
                mentions=disnake.AllowedMentions(everyone=False, users=True, roles=False),
            )
        except Exception as exc:
            logger.error("Не удалось отправить снятие ЧС: %s", exc)
            errors.append(f"Канал ЧС: {exc}")
    elif settings.blacklist_channel_id:
        errors.append("Канал ЧС не найден")
    _schedule_blacklist_roster(guild)
    return errors

def _schedule_blacklist_roster(guild: disnake.Guild) -> None:
    import asyncio
    from utils.roster_generator import update_blacklist_roster

    async def _run() -> None:
        try:
            await update_blacklist_roster(guild)
        except Exception:
            logger.exception("Не удалось обновить состав ЧС")

    asyncio.create_task(_run())

def find_rank_role(guild: disnake.Guild, rank_name: str) -> disnake.Role | None:
    official = canonical_rank(rank_name)
    if not official:
        return None
    role_id = settings.ranks_map.get(official)
    if not role_id:
        return None
    return guild.get_role(role_id)

_PERMANENT_DURATIONS = frozenset({"", "навсегда", "перманентно", "вечно", "бессрочно", "-", "нет"})
_MAX_BLACKLIST_SPAN = datetime.timedelta(days=3650)

def blacklist_deadline(duration_str: str) -> tuple[datetime.datetime | None, str | None]:
    raw = (duration_str or "").strip().lower()
    if raw in _PERMANENT_DURATIONS:
        return None, None
    match = re.match(r"^(\d+)\s*([а-яёa-z]+)", raw)
    if not match:
        return None, "Срок ЧС не распознан. Пример: «15 дней» или «навсегда»."
    val = int(match.group(1))
    if val <= 0 or val > 10000:
        return None, "Срок ЧС вне допустимого диапазона."
    unit = match.group(2)
    now = datetime.datetime.now(datetime.timezone.utc)
    if unit.startswith("мин") or unit.startswith("min") or unit in {"м", "m"}:
        delta = datetime.timedelta(minutes=val)
    elif unit.startswith("час") or unit.startswith("hour") or unit in {"ч", "h"}:
        delta = datetime.timedelta(hours=val)
    elif unit.startswith(("дн", "день", "дня", "day")) or unit in {"д", "d"}:
        delta = datetime.timedelta(days=val)
    elif unit.startswith("нед") or unit.startswith("week") or unit in {"н", "w"}:
        delta = datetime.timedelta(weeks=val)
    elif unit.startswith("мес") or unit.startswith("month"):
        delta = datetime.timedelta(days=val * 30)
    elif unit.startswith(("год", "лет", "year")) or unit in {"г", "y"}:
        delta = datetime.timedelta(days=val * 365)
    else:
        return None, "Срок ЧС не распознан. Пример: «15 дней» или «навсегда»."
    if delta > _MAX_BLACKLIST_SPAN:
        return None, "Срок ЧС не может быть больше 10 лет."
    return now + delta, None

def parse_duration(duration_str: str) -> datetime.datetime | None:
    deadline, error = blacklist_deadline(duration_str)
    if error or deadline is None:
        return None
    return deadline

def v2_msg(text: str) -> disnake.ui.Container:
    text = text.replace("", "").replace("", "").replace("🔒", "").replace("⏳", "").replace("⚠", "").replace("", "").strip()
    return disnake.ui.Container(
        disnake.ui.TextDisplay(text),
        accent_colour=disnake.Colour(0x2C2F33)
    )

def get_cached_val(user_id: int, modal_name: str, field_name: str, default: str = "") -> str:
    entry = MODAL_CACHE.get(user_id)
    if not entry:
        return default
    if time.monotonic() - entry.get("_ts", 0) > _MODAL_CACHE_TTL:
        MODAL_CACHE.pop(user_id, None)
        return default
    return entry.get(modal_name, {}).get(field_name, default)

def set_cached_val(user_id: int, modal_name: str, field_name: str, value: str):
    _cleanup_modal_cache()
    if user_id not in MODAL_CACHE:
        MODAL_CACHE[user_id] = {"_ts": time.monotonic()}
    MODAL_CACHE[user_id]["_ts"] = time.monotonic()
    if modal_name not in MODAL_CACHE[user_id]:
        MODAL_CACHE[user_id][modal_name] = {}
    MODAL_CACHE[user_id][modal_name][field_name] = value

def clean_role_name(name: str) -> str:
    import re
    return re.sub(r'^\[.*?\]\s*', '', name)

def shorten_dept(dept: str) -> str:
    if not dept or dept == "Нет":
        return ""
    d = dept.lower()
    if "спец" in d: return "1СБ"
    if "2" in d and "батальон" in d: return "2 ОБ"
    if "батальон" in d: return "1 ОБ"
    # if "мто" in d: return "БМТО"  # БМТО больше нет
    if "осб" in d: return "ОСБ"
    if "академия" in d: return "Академия"
    if "цппс" in d: return "ЦППС"
    return dept

def get_nickname_and_roles_for_rank(base_name: str, rank: str, current_dept: str) -> tuple[str, str | None, str | None]:

    rank_lower = rank.lower().strip()
    
    if rank_lower == "рядовой":
        return (f"Курсант 1К | {base_name}", "1-й курс", "Академия ГИБДД")
    elif rank_lower in ("младший сержант", "мл.сержант", "мл. сержант", "мл.сержант полиции"):
        return (f"Курсант 2К | {base_name}", "2-й курс", "Академия ГИБДД")
    
    current_dept = canonical_dept(current_dept)
    if current_dept.lower() in _ACADEMY_DEPTS:
        current_dept = SEPARATE_BATTALION

    dept_short = shorten_dept(current_dept)
    pos_role = None
    nick = f"{base_name}"

    # БМТО больше нет
    # if current_dept in ("МТО", "БМТО"):
    #     nick = f"Инспектор БМТО | {base_name}"
    #     pos_role = "Инспектор группы обеспечения"
    if current_dept == "ОСБ":
        nick = f"Инсп.опер.реагирования | {base_name}"
        pos_role = "Инспектор оперативного реагирования"
    elif current_dept == "ЦППС":
        if rank_lower in ("сержант", "старший сержант", "ст.сержант", "ст. сержант"):
            nick = f"Стажёр ЦППС | {base_name}"
            pos_role = "Стажёр ЦППС"
        elif rank_lower in ("старшина", "прапорщик", "старший прапорщик", "ст. прапорщик"):
            nick = f"Преподаватель ЦППС | {base_name}"
            pos_role = "Преподаватель ЦППС"
        else:
            nick = f"Ст.Преподаватель ЦППС | {base_name}"
            pos_role = "Ст.Преподаватель ЦППС"
    elif current_dept in ("1-й спец бат", "1СБ"):
        if rank_lower in ("сержант", "старший сержант", "ст.сержант", "ст. сержант"):
            nick = f"Стажёр 1СБ | {base_name}"
            pos_role = "Стажёр 1СБ"
        elif rank_lower in ("старший лейтенант", "ст. лейтенант", "капитан"):
            nick = f"Старший Инспектор 1СБ | {base_name}"
            pos_role = "Инспектор 1СБ"
        else:
            nick = f"Инспектор 1СБ | {base_name}"
            pos_role = "Инспектор 1СБ"
    elif current_dept in (SEPARATE_BATTALION, SECOND_BATTALION):
        if rank_lower in ("сержант", "старший сержант", "ст.сержант", "ст. сержант"):
            nick = f"Стажёр {dept_short} | {base_name}"
            pos_role = "Стажёр БП"
        else:
            nick = f"Инспектор {dept_short} | {base_name}"
            pos_role = "Инспектор БП"
    else:
        if rank_lower in ("сержант", "старший сержант", "ст.сержант", "ст. сержант"):
            nick = f"Стажёр {dept_short} | {base_name}"
        else:
            nick = f"Инспектор {dept_short} | {base_name}"
            
    return (nick, pos_role, current_dept)
        
def fit_nickname(prefix: str, base_name: str, max_len: int = 32) -> str:
    full = f"{prefix} | {base_name}"
    if len(full) <= max_len:
        return full
    short_map = {
        "Инсп.опер.реагирования": "Инсп.ОР",
        "Инспектор БМТО": "Инсп.БМТО",
        "Ст.Преподаватель ЦППС": "Ст.Преп.ЦППС",
        "Преподаватель ЦППС": "Преп.ЦППС",
        "Стажёр ЦППС": "Стаж.ЦППС",
        "Старший Инспектор 1СБ": "Ст.Инсп.1СБ",
        "Инспектор 1СБ": "Инсп.1СБ",
        "Стажёр 1СБ": "Стаж.1СБ",
        "Инспектор 1 ОБ": "Инсп.1ОБ",
        "Стажёр 1 ОБ": "Стаж.1ОБ",
        "Инспектор 2 ОБ": "Инсп.2ОБ",
        "Стажёр 2 ОБ": "Стаж.2ОБ",
        "Инспектор 1БП": "Инсп.1БП",
        "Инспектор 2БП": "Инсп.2БП",
        "Инспектор 3БП": "Инсп.3БП",
        "Стажёр 1БП": "Стаж.1БП",
        "Стажёр 2БП": "Стаж.2БП",
        "Стажёр 3БП": "Стаж.3БП",
        "Курсант 1К": "К.1К",
        "Курсант 2К": "К.2К",
    }
    short_prefix = short_map.get(prefix, prefix)
    full = f"{short_prefix} | {base_name}"
    if len(full) <= max_len:
        return full
    available = max_len - len(short_prefix) - 3
    if available > 0:
        return f"{short_prefix} | {base_name[:available]}"
    return full[:max_len]

def service_role_ids() -> set[int]:
    role_ids = set(settings.roles_to_cleanup_ids)
    role_ids.update(settings.department_role_ids.values())
    role_ids.update(settings.obsolete_department_role_ids)
    role_ids.update(settings.ranks_map.values())
    role_ids.update(settings.position_role_ids.values())
    for role_id in (
        settings.divider_position_id,
        settings.divider_department_id,
        settings.divider_rank_id,
        settings.divider_access_id,
        settings.base_role_id,
        settings.cadet_role_id,
        settings.cadet_1_role_id,
        settings.recertification_role_id,
    ):
        if role_id:
            role_ids.add(role_id)
    role_ids.discard(0)
    role_ids.discard(settings.fired_role_id)
    role_ids.discard(settings.blacklist_role_id)
    return role_ids

async def strip_service_roles(
    target: disnake.Member,
    guild: disnake.Guild,
    bot_member: disnake.Member | None,
    *,
    remove_fired: bool = False,
    reason: str = "Снятие ролей фракции",
) -> tuple[list[str], list[str]]:
    removed: list[str] = []
    errors: list[str] = []
    role_ids = service_role_ids()
    if remove_fired and settings.fired_role_id:
        role_ids.add(settings.fired_role_id)
    names = set(settings.roles_to_cleanup_names)
    for role in list(target.roles):
        if role.is_default() or is_protected_role(role):
            continue
        if role.id not in role_ids and role.name not in names:
            continue
        if not can_manage_role(bot_member, role):
            errors.append(f"Роль '{role.name}' выше бота")
            continue
        try:
            await change_roles(target, role, remove=True, reason=reason[:512])
            removed.append(clean_role_name(role.name))
        except Exception as exc:
            errors.append(f"{role.name}: {exc}")
    return removed, errors

async def sync_user_roles_and_nickname(target: disnake.Member, guild: disnake.Guild, rank: str, bot_member: disnake.Member, override_dept: str = None, nickname_override: str = None, reason: str = "Кадровое действие") -> tuple[list[str], list[str], list[str]]:
    issued = []
    removed = []
    errors = []
    official_rank = canonical_rank(rank)
    if not official_rank:
        return [], [], ["Звание не из списка. Роли не изменены."]
    rank = official_rank

    def _add_safe(role):
        if role and role not in target.roles:
            if role_can_be_granted(bot_member, role):
                return True
            if is_protected_role(role):
                errors.append(f"Роль '{role.name}' защищена")
            else:
                errors.append(f"Роль '{role.name}' выше бота")
        return False
        
    def _rem_safe(role):
        if role and role in target.roles and not is_protected_role(role):
            if can_manage_role(bot_member, role):
                return True
            errors.append(f"Роль '{role.name}' выше бота")
        return False

    base = guild.get_role(settings.base_role_id)
    if _add_safe(base):
        try:
            await change_roles(target, base, reason=reason[:512])
            issued.append(clean_role_name(base.name))
        except Exception as e: errors.append(str(e))

    div_ids = []
    if settings.divider_position_id: div_ids.append(settings.divider_position_id)
    if settings.divider_department_id: div_ids.append(settings.divider_department_id)
    if settings.divider_rank_id: div_ids.append(settings.divider_rank_id)
    if settings.divider_access_id: div_ids.append(settings.divider_access_id)
    for d_id in div_ids:
        if d_id:
            d_role = guild.get_role(d_id)
            if _add_safe(d_role):
                try:
                    await change_roles(target, d_role, reason=reason[:512])
                    issued.append(clean_role_name(d_role.name))
                except Exception as e: errors.append(str(e))

    rank_lower = rank.lower().strip()
    rank_role = find_rank_role(guild, rank)
    
    for r_name, r_id in settings.ranks_map.items():
        if r_name.lower().strip() != rank_lower:
            old_r = guild.get_role(r_id)
            if _rem_safe(old_r):
                try:
                    await change_roles(target, old_r, remove=True, reason=reason[:512])
                    removed.append(clean_role_name(old_r.name))
                except Exception as exc:
                    errors.append(str(exc))

    if _add_safe(rank_role):
        try:
            await change_roles(target, rank_role, reason=reason[:512])
            issued.append(clean_role_name(rank_role.name))
        except Exception as e: errors.append(str(e))
        
    cadet = guild.get_role(settings.cadet_role_id)
    if rank_lower in ("рядовой", "мл. сержант", "младший сержант", "мл.сержант"):
        if _add_safe(cadet):
            try:
                await change_roles(target, cadet, reason=reason[:512])
                issued.append(clean_role_name(cadet.name))
            except Exception as e: errors.append(str(e))
    else:
        if _rem_safe(cadet):
            try:
                await change_roles(target, cadet, remove=True, reason=reason[:512])
                removed.append(clean_role_name(cadet.name))
            except Exception as exc:
                errors.append(str(exc))

    if override_dept:
        current_dept = canonical_dept(override_dept)
    else:
        current_dept = member_department(target, guild)
            
    if nickname_override:
        base_name = nickname_override
    else:
        from database import get_user as _get_user
        _udb = _get_user(target.id)
        if _udb and _udb["nickname"] and _udb["nickname"] not in ("Не указан", ""):
            base_name = _udb["nickname"]
        else:
            base_name = target.display_name
            
    if " | " in base_name:
        base_name = base_name.rsplit(" | ", 1)[-1].strip()
        
    new_nick, new_pos_role_name, new_dept = get_nickname_and_roles_for_rank(base_name, rank, current_dept)
    
    if new_dept and new_dept != "Нет":
        new_role_id = resolve_department_role_id(new_dept)
        role_ids_to_strip = set(settings.department_role_ids.values()) | set(settings.obsolete_department_role_ids)
        for old_role_id in role_ids_to_strip:
            if not old_role_id or old_role_id == new_role_id:
                continue
            old_d = guild.get_role(old_role_id)
            if _rem_safe(old_d):
                try:
                    await change_roles(target, old_d, remove=True, reason=reason[:512])
                    removed.append(clean_role_name(old_d.name))
                except Exception as exc:
                    errors.append(str(exc))
        new_d = guild.get_role(new_role_id) if new_role_id else None
        if _add_safe(new_d):
            try:
                await change_roles(target, new_d, reason=reason[:512])
                issued.append(clean_role_name(new_d.name))
            except Exception as exc:
                errors.append(str(exc))
            
    if new_pos_role_name and new_pos_role_name in settings.position_role_ids:
        new_pos_role_id = settings.position_role_ids[new_pos_role_name]
    else:
        new_pos_role_id = None
        
    for pos_name, pos_id in settings.position_role_ids.items():
        pos_r = guild.get_role(pos_id)
        if not pos_r: continue
        
        if pos_id == new_pos_role_id:
            if _add_safe(pos_r):
                try:
                    await change_roles(target, pos_r, reason=reason[:512])
                    issued.append(clean_role_name(pos_r.name))
                except Exception as exc:
                    errors.append(str(exc))
        else:
            if _rem_safe(pos_r):
                try:
                    await change_roles(target, pos_r, remove=True, reason=reason[:512])
                    removed.append(clean_role_name(pos_r.name))
                except Exception as exc:
                    errors.append(str(exc))

    fired = guild.get_role(settings.fired_role_id)
    if _rem_safe(fired):
        try:
            await change_roles(target, fired, remove=True, reason=reason[:512])
            removed.append(clean_role_name(fired.name))
        except Exception as exc:
            errors.append(str(exc))
        
    prefix = new_nick.split(" | ", 1)[0] if " | " in new_nick else new_nick
    final_nick = fit_nickname(prefix, base_name) if " | " in new_nick else new_nick[:32]
    try:
        await change_nick(target, nick=final_nick, reason=reason[:512])
    except Exception as e:
        errors.append(f"Ник: {e}")

    return issued, removed, errors
