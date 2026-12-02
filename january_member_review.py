"""Unmounted Discord member review adapter; no transport, persistence or matching."""
import re


class ReviewUnavailable(Exception):
    """Safe error that does not disclose member or customer data."""


def _snowflake(value):
    # discord.py exposes trusted SDK identifiers as ints; never parse strings.
    if type(value) is int:
        value = str(value)
    if type(value) is not str or not re.fullmatch(r"[0-9]{17,20}", value):
        raise ReviewUnavailable("Member review unavailable")
    return value


async def preview_member_review(*, context, guild, configured_guild_id,
                                authorize, enumerate_complete, shared_preview):
    """Internal only. Host must supply actual Discord guild and approved ports.

    enumerate_complete must reject incomplete/paginated/stale reads. shared_preview
    must independently admit current membership and customer source, then invoke
    the shared planJanuaryDiscordMemberScan. This adapter never attests evidence.
    authorize is the existing Security service decision, not a local role check.
    No callbacks are commissioned or mounted by this module.
    """
    try:
        guild_id = _snowflake(guild.id)
        if type(configured_guild_id) is not str or guild_id != configured_guild_id:
            raise ReviewUnavailable("Member review unavailable")
        if await authorize(context, guild_id) is not True:
            raise ReviewUnavailable("Member review unavailable")
        rows, seen = [], set()
        async for member in enumerate_complete(guild):
            if type(member.bot) is not bool:
                raise ReviewUnavailable("Member review unavailable")
            if member.bot:
                continue
            if _snowflake(member.guild.id) != guild_id:
                raise ReviewUnavailable("Member review unavailable")
            member_id = _snowflake(member.id)
            if member_id in seen:
                raise ReviewUnavailable("Member review unavailable")
            seen.add(member_id)
            names = (member.name, member.display_name, member.global_name)
            if any(v is not None and type(v) is not str for v in names):
                raise ReviewUnavailable("Member review unavailable")
            rows.append(dict(discordUserId=member_id, bot=False, username=names[0],
                             displayName=names[1], globalName=names[2]))
        # No verified/complete flag is manufactured here. Only the shared
        # service can admit the source and return its internal review result.
        result = await shared_preview(context, guild_id, rows)
        if type(result) is not dict or result.get("applyAllowed") is not False:
            raise ReviewUnavailable("Member review unavailable")
        if await authorize(context, guild_id) is not True:
            raise ReviewUnavailable("Member review unavailable")
        return result
    except Exception:
        raise ReviewUnavailable("Member review unavailable") from None
