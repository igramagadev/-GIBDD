from datetime import datetime

_LEADERSHIP_RANKS = frozenset({"майор", "подполковник"})
_POSITION_PRIORITY = (
    "начальник цппс",
    "заместитель начальника цппс",
    "помощник начальника цппс",
    "начальник курс",
    "старший преподаватель",
    "преподаватель",
    "инструктор",
    "секретарь",
    "стажёр",
)


def is_course_chief(role_names: list[str]) -> bool:
    for name in role_names:
        folded = name.casefold()
        if "начальник" in folded and "курс" in folded:
            return True
    return False


def cpps_bucket(rank: str, role_names: list[str]) -> str:
    if (rank or "").casefold().strip() in _LEADERSHIP_RANKS:
        return "leadership"
    if is_course_chief(role_names):
        return "senior"
    return "teachers"


def cpps_position_label(role_names: list[str]) -> str:
    matches = []
    for name in role_names:
        folded = name.casefold()
        if "цппс" in folded or ("начальник" in folded and "курс" in folded):
            matches.append(name)
    if not matches:
        return ""

    def score(label: str) -> int:
        folded = label.casefold()
        if "начальник" in folded and "курс" in folded:
            return 3
        for index, token in enumerate(_POSITION_PRIORITY):
            if token in folded:
                return index
        return len(_POSITION_PRIORITY)

    matches.sort(key=score)
    return matches[0]


def _roster_line(mention: str, name: str, rank: str, position: str, static_id: str) -> str:
    shown_name = (name or "").strip() or "Без имени"
    shown_rank = (rank or "").strip() or "—"
    shown_position = (position or "").strip() or "—"
    static = (static_id or "").strip()
    if not static or static in {"Не указан", "—", "-"}:
        static = "—"
    return f"- {mention} · **{shown_name}** — {shown_rank} · {shown_position} · `{static}`"


def _section_text(title: str, lines: list[str]) -> str:
    body = "\n".join(lines) if lines else "- никого"
    return f"### {title}\n{body}"


def _split_text(text: str, limit: int = 3900) -> list[str]:
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    current: list[str] = []
    size = 0
    for line in text.split("\n"):
        piece = line + "\n"
        if current and size + len(piece) > limit:
            chunks.append("".join(current).rstrip())
            current = [piece]
            size = len(piece)
        else:
            current.append(piece)
            size += len(piece)
    if current:
        chunks.append("".join(current).rstrip())
    return chunks


def build_cpps_roster_components(total: int, sections: list[tuple[str, list[str]]]):
    import disnake
    blocks = [
        disnake.ui.TextDisplay(
            f"# Состав ЦППС\nСотрудников в отделе: **{total}**"
        ),
        disnake.ui.Separator(divider=True, spacing=disnake.SeparatorSpacing.small),
    ]
    for index, (title, lines) in enumerate(sections):
        if index:
            blocks.append(disnake.ui.Separator(divider=True, spacing=disnake.SeparatorSpacing.large))
        for chunk in _split_text(_section_text(title, lines)):
            blocks.append(disnake.ui.TextDisplay(chunk))
    return [
        disnake.ui.Container(
            *blocks,
            accent_colour=disnake.Colour(0x2C2F33),
        )
    ]


def _is_roster_message(message) -> bool:
    if getattr(message.flags, "is_components_v2", False):
        return True
    if (message.content or "").strip() == "Состав ЦППС":
        return True
    return any(getattr(attachment, "filename", "") == "roster.png" for attachment in message.attachments)


async def update_cpps_roster(guild):
    import logging
    import disnake
    from config.constants import settings
    from database import get_user
    from utils.helpers import get_member_rank_index

    logger = logging.getLogger(__name__)
    channel = guild.get_channel(settings.roster_channel_id)
    if channel is None and settings.roster_channel_id:
        try:
            channel = await guild.fetch_channel(settings.roster_channel_id)
        except Exception:
            channel = None
    if not channel:
        return
    cpps_role_id = settings.department_role_ids.get("ЦППС", 0)
    if not cpps_role_id:
        return
    cpps_role = guild.get_role(cpps_role_id)
    if not cpps_role:
        return

    grouped = {"leadership": [], "senior": [], "teachers": []}
    for member in cpps_role.members:
        if getattr(member, "bot", False):
            continue
        db_user = get_user(member.id) or {}
        rank_index = get_member_rank_index(member, guild)
        if rank_index >= 0:
            rank = settings.ranks[rank_index]
        else:
            rank = (db_user.get("rank") or "").strip()
        role_names = [role.name for role in member.roles]
        bucket = cpps_bucket(rank, role_names)
        position = cpps_position_label(role_names)
        if not position and bucket == "senior":
            position = "Начальник курса"
        elif not position and bucket == "teachers":
            position = "Преподаватель"
        personal = (db_user.get("nickname") or "").strip()
        if not personal or personal == "Не указан":
            personal = member.display_name
        static_id = (db_user.get("static_id") or "").strip()
        grouped[bucket].append({
            "rank_index": rank_index,
            "name": personal,
            "line": _roster_line(member.mention, personal, rank, position, static_id),
        })

    for people in grouped.values():
        people.sort(key=lambda item: (-item["rank_index"], item["name"].casefold()))

    leadership = grouped["leadership"]
    senior = grouped["senior"]
    teachers = grouped["teachers"]
    total = len(leadership) + len(senior) + len(teachers)
    components = build_cpps_roster_components(total, [
        (f"Руководство · {len(leadership)}", [item["line"] for item in leadership]),
        (f"Старший состав · {len(senior)}", [item["line"] for item in senior]),
        (f"Преподаватели · {len(teachers)}", [item["line"] for item in teachers]),
    ])
    mentions = disnake.AllowedMentions.none()
    try:
        latest = None
        stale = []
        async for message in channel.history(limit=30):
            if message.author.id != guild.me.id or not _is_roster_message(message):
                continue
            if latest is None and getattr(message.flags, "is_components_v2", False):
                latest = message
            else:
                stale.append(message)
        if latest is not None:
            try:
                await latest.edit(components=components, allowed_mentions=mentions)
            except Exception:
                logger.exception("Не удалось обновить состав ЦППС, отправляю заново")
                await channel.send(components=components, allowed_mentions=mentions)
                stale.append(latest)
        else:
            await channel.send(components=components, allowed_mentions=mentions)
        for message in stale:
            try:
                await message.delete()
            except Exception:
                pass
    except Exception:
        logger.exception("Не удалось отправить состав ЦППС")


def _format_blacklist_until(value: str | None) -> str:
    raw = (value or "").strip()
    if not raw:
        return "бессрочно"
    try:
        moment = datetime.fromisoformat(raw)
    except ValueError:
        return raw
    return f"<t:{int(moment.timestamp())}:D>"


def _blacklist_line(user_id: int, nickname: str, static_id: str, reason: str, expires_at: str | None) -> str:
    name = (nickname or "").strip() or "Без имени"
    static = (static_id or "").strip()
    if not static or static in {"Не указан", "—", "-"}:
        static = "—"
    why = " ".join((reason or "—").split())
    if len(why) > 80:
        why = why[:77] + "..."
    return f"- <@{user_id}> · **{name}** — `{static}` · {_format_blacklist_until(expires_at)} · {why}"


_BLACKLIST_PAGE_LIMIT = 3700


def _blacklist_pages(lines: list[str]) -> list[list[str]]:
    if not lines:
        return [[]]
    pages: list[list[str]] = []
    current: list[str] = []
    size = 0
    for line in lines:
        piece = len(line) + 1
        if current and size + piece > _BLACKLIST_PAGE_LIMIT:
            pages.append(current)
            current = [line]
            size = piece
        else:
            current.append(line)
            size += piece
    if current:
        pages.append(current)
    return pages


def build_blacklist_roster_components(lines: list[str]):
    import disnake
    pages = _blacklist_pages(lines)
    page_count = len(pages)
    messages = []
    for index, page_lines in enumerate(pages, start=1):
        if page_count == 1:
            header = f"# Чёрный список\nЧеловек в списке: **{len(lines)}**"
        else:
            header = f"# Чёрный список\nЧеловек в списке: **{len(lines)}** · {index}/{page_count}"
        body = "\n".join(page_lines) if page_lines else "- никого"
        messages.append([
            disnake.ui.Container(
                disnake.ui.TextDisplay(header),
                disnake.ui.Separator(divider=True, spacing=disnake.SeparatorSpacing.small),
                disnake.ui.TextDisplay(body),
                accent_colour=disnake.Colour(0x2C2F33),
            )
        ])
    return messages


async def update_blacklist_roster(guild):
    import logging
    import disnake
    from config.constants import settings
    from database import get_blacklist

    logger = logging.getLogger(__name__)
    channel_id = settings.blacklist_roster_channel_id
    channel = guild.get_channel(channel_id) if channel_id else None
    if channel is None and channel_id:
        try:
            channel = await guild.fetch_channel(channel_id)
        except Exception:
            channel = None
    if not channel:
        return

    rows = get_blacklist()
    dated = []
    permanent = []
    for user_id, nickname, static_id, reason, _added_by, _created_at, expires_at in rows:
        line = _blacklist_line(user_id, nickname, static_id, reason, expires_at)
        if (expires_at or "").strip():
            dated.append(((expires_at or ""), line))
        else:
            permanent.append(((nickname or "").casefold(), line))
    dated.sort(key=lambda item: item[0])
    permanent.sort(key=lambda item: item[0])
    lines = [line for _, line in dated] + [line for _, line in permanent]
    pages = build_blacklist_roster_components(lines)
    mentions = disnake.AllowedMentions.none()
    try:
        existing = []
        async for message in channel.history(limit=50):
            if message.author.id != guild.me.id:
                continue
            if getattr(message.flags, "is_components_v2", False):
                existing.append(message)
        existing.reverse()
        for index, components in enumerate(pages):
            if index < len(existing):
                await existing[index].edit(components=components, allowed_mentions=mentions)
            else:
                await channel.send(components=components, allowed_mentions=mentions)
        for message in existing[len(pages):]:
            try:
                await message.delete()
            except Exception:
                pass
    except Exception:
        logger.exception("Не удалось отправить чёрный список")