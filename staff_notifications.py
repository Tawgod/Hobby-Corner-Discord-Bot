"""Staff notifications: post what the timeclock has waiting for Discord.

The timeclock decides what is sent, where and to whom (Administration >
Notifications). This module only collects finished messages, sends them and
reports the result, and tells the timeclock which servers, channels and roles
the bot can use so the Owner picks them by name. Until notifications are turned
on there, nothing is handed out and nothing is sent.

A message is sent once. When Discord's answer is lost it is reported as
UNCONFIRMED and is not sent again. Uses the bot's existing TIMECLOCK_API_URL and
TIMECLOCK_ADMIN_SECRET; set HC_STAFF_NOTIFICATIONS=off to stop it.
"""
import asyncio
import os
import time

import discord
import httpx

EVERY = 10
DIRECTORY_EVERY = 300


def directory(bot):
    """Servers with the channels the bot may post in and the roles it can mention."""
    servers = []
    for guild in list(bot.guilds)[:5]:
        me = guild.me
        if me is None:
            continue
        channels = [
            [str(c.id), c.name[:100]]
            for c in guild.text_channels
            if c.permissions_for(me).view_channel and c.permissions_for(me).send_messages
        ][:250]
        everyone = me.guild_permissions.mention_everyone
        roles = [
            [str(r.id), r.name[:100]]
            for r in reversed(guild.roles)
            if not r.is_default() and not r.managed and (r.mentionable or everyone)
        ][:250]
        servers.append({"id": str(guild.id), "name": guild.name[:100], "channels": channels, "roles": roles})
    return servers


def _result(message, state, message_id=None, reason=None):
    return {"id": message["id"], "state": state, "messageId": message_id, "reason": reason}


async def deliver(bot, message):
    """Send one message and say what happened. Never raises, never retries."""
    try:
        if message["kind"] == "direct":
            target = bot.get_user(int(message["userId"])) or await bot.fetch_user(int(message["userId"]))
        else:
            target = bot.get_channel(int(message["channelId"]))
            if target is None or str(target.guild.id) != message["guildId"]:
                return _result(message, "FAILED", reason="NOT_FOUND")
    except Exception:  # nothing was sent yet
        return _result(message, "FAILED", reason="NOT_FOUND")
    mentions = discord.AllowedMentions(
        everyone=False,
        users=[discord.Object(int(x)) for x in message["userIds"]],
        roles=[discord.Object(int(x)) for x in message["roleIds"]],
    )
    try:
        sent = await target.send(message["content"], allowed_mentions=mentions)
        return _result(message, "SENT", message_id=str(sent.id))
    except discord.Forbidden:
        return _result(message, "FAILED", reason="DM_CLOSED" if message["kind"] == "direct" else "NO_ACCESS")
    except discord.NotFound:
        return _result(message, "FAILED", reason="NOT_FOUND")
    except discord.HTTPException as e:
        if 400 <= e.status < 500:
            return _result(message, "FAILED", reason="REJECTED")
        return _result(message, "UNCONFIRMED")
    except Exception:
        return _result(message, "UNCONFIRMED")


class StaffNotifications:
    def __init__(self, bot, url, secret):
        self.bot = bot
        self.url = url.rstrip("/") + "/api/timeclock/integrations/discord/"
        self.headers = {"x-timeclock-admin-secret": secret}
        self.task = None
        self.listed_at = None

    async def _post(self, http, path, body):
        r = await http.post(self.url + path, headers=self.headers, json=body)
        if r.status_code != 200:
            raise RuntimeError(f"status {r.status_code}")
        return r.json()

    async def _report(self, http, results):
        for wait in (1, 3, 10, None):
            try:
                await self._post(http, "report", {"results": results})
                return
            except Exception as e:
                if wait is None:
                    print(f"[staff-notifications] result not reported: {type(e).__name__}")
                    return
                await asyncio.sleep(wait)

    async def once(self, http):
        due = self.listed_at is None or time.monotonic() - self.listed_at >= DIRECTORY_EVERY
        answer = await self._post(http, "poll", {"servers": directory(self.bot) if due else None})
        if due:
            self.listed_at = time.monotonic()
        # One report per message, so a stop halfway loses at most one result.
        for message in answer["messages"]:
            await self._report(http, [await deliver(self.bot, message)])

    async def run(self):
        failing = False
        async with httpx.AsyncClient(timeout=10) as http:
            while True:
                try:
                    # While Discord is disconnected the messages wait in the timeclock.
                    if self.bot.is_ready():
                        await self.once(http)
                    if failing:
                        print("[staff-notifications] working again")
                    failing = False
                except Exception as e:
                    if not failing:
                        print(f"[staff-notifications] timeclock not reached: {type(e).__name__}")
                    failing = True
                await asyncio.sleep(60 if failing else EVERY)

    async def on_ready(self):
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self.run())
            print("[staff-notifications] ON")


def setup(bot):
    url = os.environ.get("TIMECLOCK_API_URL", "").strip()
    secret = os.environ.get("TIMECLOCK_ADMIN_SECRET", "")
    if os.environ.get("HC_STAFF_NOTIFICATIONS", "on").strip().lower() == "off" or not url or not secret:
        print("[staff-notifications] off")
        return None
    service = StaffNotifications(bot, url, secret)
    bot.add_listener(service.on_ready, "on_ready")
    return service
