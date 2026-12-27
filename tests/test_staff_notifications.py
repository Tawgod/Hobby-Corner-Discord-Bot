import asyncio
import os
import sys
import unittest
from types import SimpleNamespace as NS

import discord

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import staff_notifications as sn


def http_error(kind, status):
    return kind(NS(status=status, reason="x"), "x")


class Target:
    def __init__(self, error=None, guild=10):
        self.error, self.guild, self.calls = error, NS(id=guild), []

    async def send(self, content, allowed_mentions):
        self.calls.append((content, allowed_mentions.to_dict()))
        if self.error:
            raise self.error
        return NS(id=555)


class Bot:
    def __init__(self, channel=None, user=None, guilds=()):
        self.channel, self.user, self.guilds = channel, user, guilds

    def get_channel(self, _):
        return self.channel

    def get_user(self, _):
        return self.user

    async def fetch_user(self, _):
        raise http_error(discord.NotFound, 404)


CHANNEL = {"id": "1", "kind": "channel", "guildId": "10", "channelId": "20", "userIds": ["30"], "roleIds": ["40"], "content": "hi @everyone"}
DIRECT = {"id": "2", "kind": "direct", "userId": "30", "userIds": [], "roleIds": [], "content": "hi"}


class DeliverTest(unittest.TestCase):
    def go(self, bot, message):
        return asyncio.run(sn.deliver(bot, message))

    def test_only_named_people_and_roles_are_mentioned(self):
        target = Target()
        self.assertEqual(self.go(Bot(target), CHANNEL), {"id": "1", "state": "SENT", "messageId": "555", "reason": None})
        self.assertEqual(target.calls, [("hi @everyone", {"parse": [], "users": [30], "roles": [40], "replied_user": True})])

    def test_channel_of_another_server_is_refused(self):
        target = Target(guild=11)
        self.assertEqual(self.go(Bot(target), CHANNEL)["reason"], "NOT_FOUND")
        self.assertEqual(target.calls, [])
        self.assertEqual(self.go(Bot(None), CHANNEL)["reason"], "NOT_FOUND")

    def test_failures_are_told_apart_and_sent_once(self):
        for error, message, state, reason in [
            (http_error(discord.Forbidden, 403), CHANNEL, "FAILED", "NO_ACCESS"),
            (http_error(discord.Forbidden, 403), DIRECT, "FAILED", "DM_CLOSED"),
            (http_error(discord.HTTPException, 400), CHANNEL, "FAILED", "REJECTED"),
            (http_error(discord.DiscordServerError, 503), CHANNEL, "UNCONFIRMED", None),
            (asyncio.TimeoutError(), CHANNEL, "UNCONFIRMED", None),
        ]:
            target = Target(error)
            result = self.go(Bot(target, target), message)
            self.assertEqual((result["state"], result["reason"], len(target.calls)), (state, reason, 1))
        self.assertEqual(self.go(Bot(), DIRECT)["reason"], "NOT_FOUND")

    def test_directory_lists_only_usable_channels_and_roles(self):
        def channel(i, view, send):
            return NS(id=i, name=f"c{i}", permissions_for=lambda me: NS(view_channel=view, send_messages=send))

        def role(i, default=False, managed=False, mentionable=True):
            return NS(id=i, name=f"r{i}", is_default=lambda: default, managed=managed, mentionable=mentionable)

        guild = NS(id=10, name="Shop", me=NS(guild_permissions=NS(mention_everyone=False)),
                   text_channels=[channel(1, True, True), channel(2, True, False), channel(3, False, True)],
                   roles=[role(10, default=True), role(4), role(5, managed=True), role(6, mentionable=False)])
        self.assertEqual(sn.directory(Bot(guilds=[guild])), [{"id": "10", "name": "Shop", "channels": [["1", "c1"]], "roles": [["4", "r4"]]}])


if __name__ == "__main__":
    unittest.main()
