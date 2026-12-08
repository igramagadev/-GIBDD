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


# Discord rejects the whole message when component text sums past 4000.
_CPPS_PAGE_LIMIT = 3900
_CPPS_PAGE_MARKER_RESERVE = 16


def _cpps_header(total: int, index: int | None = None, page_count: int = 1) -> str:
    header = f"# Состав ЦППС\nСотрудников в отделе: **{total}**"
    if index is not None and page_count > 1:
        header += f" · {index}/{page_count}"
    return header


def _cpps_heading(title: str, continued: bool) -> str:
    if continued:
        return f"### {title} · продолжение"
    return f"### {title}"


def _paginate_cpps(total: int, sections: list[tuple[str, list[str]]]) -> list[list[str]]:
    budget = _CPPS_PAGE_LIMIT - len(_cpps_header(total)) - _CPPS_PAGE_MARKER_RESERVE
    pages: list[list[str]] = [[]]
    used = 0

    def new_page() -> None:
        nonlocal used
        if not pages[-1]:
            return
        pages.append([])
        used = 0

    for title, lines in sections:
        body = list(lines) if lines else ["- никого"]
        continued = False
        offset = 0
        guard = 0
        guard_limit = (sum(len(line) for line in body) + len(body) + 5) * 3
        while offset < len(body):
            guard += 1
            if guard > guard_limit:
                break
            prefix = _cpps_heading(title, continued) + "\n"
            if len(prefix) >= budget:
                prefix = prefix[: budget - 1]
                if not prefix.endswith("\n"):
                    prefix = prefix[:-1] + "\n"
            if pages[-1] and used + len(prefix) + 1 > budget:
                new_page()
                continue
            room = budget - used - len(prefix)
            chunk: list[str] = []
            while offset < len(body) and room > 0:
                line = body[offset]
                gap = 0 if not chunk else 1
                if gap + len(line) <= room:
                    chunk.append(line)
                    room -= gap + len(line)
                    offset += 1
                    continue
                if chunk or used:
                    break
                cut = min(len(line), room - gap)
                if cut < 1:
                    break
                chunk.append(line[:cut])
                body[offset] = line[cut:]
                if not body[offset]:
                    offset += 1
                break
            if not chunk:
                if used:
                    new_page()
                    continue
                offset += 1
                continue
            pages[-1].append(prefix + "\n".join(chunk))
            used += len(pages[-1][-1])
            continued = True
            if offset < len(body):
                new_page()
    if not pages[-1] and len(pages) > 1:
        pages.pop()
    return pages or [[]]


def _cpps_pages(total: int, sections: list[tuple[str, list[str]]]) -> list[tuple[str, list[str]]]:
    blocks_per_page = _paginate_cpps(total, sections)
    page_count = len(blocks_per_page)
    pages = []
    for index, blocks in enumerate(blocks_per_page, start=1):
        pages.append((_cpps_header(total, index, page_count), blocks))
    return pages


def _cpps_page_text_length(header: str, blocks: list[str]) -> int:
    return len(header) + sum(len(block) for block in blocks)


def build_cpps_roster_components(total: int, sections: list[tuple[str, list[str]]]):
    import disnake
    messages = []
    for header, blocks in _cpps_pages(total, sections):
        children = [
            disnake.ui.TextDisplay(header),
            disnake.ui.Separator(divider=True, spacing=disnake.SeparatorSpacing.small),
        ]
        for index, block in enumerate(blocks):
            if index:
                children.append(
                    disnake.ui.Separator(divider=True, spacing=disnake.SeparatorSpacing.large)
                )
            children.append(disnake.ui.TextDisplay(block))
        messages.append([
            disnake.ui.Container(
                *children,
                accent_colour=disnake.Colour(0x2C2F33),
            )
        ])
    return messages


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
    pages = build_cpps_roster_components(total, [
        (f"Руководство · {len(leadership)}", [item["line"] for item in leadership]),
        (f"Старший состав · {len(senior)}", [item["line"] for item in senior]),
        (f"Преподаватели · {len(teachers)}", [item["line"] for item in teachers]),
    ])
    mentions = disnake.AllowedMentions.none()
    try:
        existing = []
        legacy = []
        async for message in channel.history(limit=50):
            if message.author.id != guild.me.id or not _is_roster_message(message):
                continue
            if getattr(message.flags, "is_components_v2", False):
                existing.append(message)
            else:
                legacy.append(message)
        existing.reverse()
        for index, components in enumerate(pages):
            if index < len(existing):
                try:
                    await existing[index].edit(components=components, allowed_mentions=mentions)
                except disnake.NotFound:
                    await channel.send(components=components, allowed_mentions=mentions)
            else:
                await channel.send(components=components, allowed_mentions=mentions)
        for message in existing[len(pages):]:
            legacy.append(message)
        for message in legacy:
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