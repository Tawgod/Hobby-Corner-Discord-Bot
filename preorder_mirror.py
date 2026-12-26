"""Preorder mirror: send Discord preorder sign-ups to Hobby Corner Tools.

Runs BESIDE the legacy reaction -> Google Sheets handlers in main.py, which are
not changed. Nothing here runs unless HC_PREORDER_MIRROR is "on", so the bot
behaves exactly as before until the owner turns it on. While it is on, every
reaction on a post in the CHANNEL_SHEET_MAP channels is sent to the preorder
tool as well as to the Sheet, so the two can be compared before the legacy
path is retired. Messages in those channels that look like a preorder request
("can you hold 2", "put me down for one") are sent for staff review; they are
never turned into orders automatically.

Settings (bot service variables):
  HC_PREORDER_MIRROR          "on" to run; anything else = off (default)
  HC_PREORDER_API_URL         optional; defaults to the bot's SPECIAL_ORDERS_API_URL (its host is used)
  HC_PREORDER_API_KEY         optional; defaults to the bot's SPECIAL_ORDERS_ADMIN_KEY
  HC_PREORDER_WATCH_CHANNELS  optional extra channel IDs for the message watch, comma separated
  HC_PREORDER_WATCH           "off" to stop the message watch only (default on)
  HC_PREORDER_READ_POSTS      "off" to stop reading posts (default on): every 5 minutes the
                              preorder posts of the last 14 days (title, SKU, price, who reacted)
                              are sent so the GW page can build a campaign from them and pick
                              up anyone who reacted before the mirror was running
"""
import asyncio
import os
import re
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import httpx

SKU_RE = re.compile(r"SKU:\s*([A-Za-z0-9_-]+)", re.IGNORECASE)
PRICE_RE = re.compile(r"\$\s?(\d{1,6}(?:\.\d{2})?)\b")
URL_RE = re.compile(r"^https://(ptb\.|canary\.)?discord(app)?\.com/channels/\d+/\d+/\d+$")
READ_EVERY = 300
READ_DAYS = 14
# Plain-language preorder asks. Deliberately narrow: staff confirm every one.
INTENT_RE = re.compile(
    r"\b(pre-?order|reserve|hold (?:one|two|\d+|a|me|it|them|for me)|"
    r"i(?:'|’)?ll take|i want (?:one|two|\d+|a|it|this|that)|put me down|count me in|sign me up|"
    r"save (?:me|one|two|\d+)|can i get (?:one|two|\d+|a))\b",
    re.IGNORECASE,
)
MAX_QUEUE = 2000


def _now_iso():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _post_text(message):
    if message.embeds:
        parts = []
        for embed in message.embeds:
            parts.append(str(embed.title or ""))
            parts.append(str(embed.description or ""))
            if embed.footer:
                parts.append(str(embed.footer.text or ""))
            for field in embed.fields:
                parts.append(str(field.name) + " " + str(field.value))
        return " ".join(parts)
    return message.content or ""


class PreorderMirror:
    def __init__(self, bot, channel_map):
        self.bot = bot
        # Falls back to the bot's existing Special Orders connection variables.
        raw = os.environ.get("HC_PREORDER_API_URL") or os.environ.get("SPECIAL_ORDERS_API_URL", "")
        parts = urlsplit(raw.strip())
        self.url = f"{parts.scheme}://{parts.netloc}" if parts.scheme in ("http", "https") and parts.netloc else ""
        self.key = os.environ.get("HC_PREORDER_API_KEY") or os.environ.get("SPECIAL_ORDERS_ADMIN_KEY", "")
        self.reaction_channels = set(str(c) for c in channel_map.keys())
        extra = os.environ.get("HC_PREORDER_WATCH_CHANNELS", "")
        self.watch_channels = self.reaction_channels | {c.strip() for c in extra.split(",") if c.strip().isdigit()}
        self.watch_on = os.environ.get("HC_PREORDER_WATCH", "on").strip().lower() != "off"
        self.queue = deque(maxlen=MAX_QUEUE)
        self.posts = {}  # message id -> (title, sku), kept small
        self.sent = 0
        self.failed = 0
        self.task = None
        self.read_on = os.environ.get("HC_PREORDER_READ_POSTS", "on").strip().lower() != "off"
        self.read_task = None
        self.post_queue = deque(maxlen=500)
        self.post_marks = {}  # message id -> signature last sent

    # ---- events -------------------------------------------------------
    async def _post_info(self, payload):
        key = str(payload.message_id)
        if key in self.posts:
            return self.posts[key]
        channel = self.bot.get_channel(payload.channel_id) or await self.bot.fetch_channel(payload.channel_id)
        message = await channel.fetch_message(payload.message_id)
        title = message.embeds[0].title if message.embeds and message.embeds[0].title else None
        text = _post_text(message).replace("*", "").replace("_", "")
        match = SKU_RE.search(text)
        info = (str(title)[:200] if title else None, match.group(1)[:64] if match else None)
        if len(self.posts) > 500:
            self.posts.pop(next(iter(self.posts)))
        self.posts[key] = info
        return info

    async def _reaction(self, payload, action):
        try:
            if str(payload.channel_id) not in self.reaction_channels:
                return
            user = payload.member or self.bot.get_user(payload.user_id) or await self.bot.fetch_user(payload.user_id)
            if user is None or user.bot:
                return
            title, sku = await self._post_info(payload)
            self.queue.append({
                "kind": "reaction",
                "eventId": f"r:{payload.message_id}:{payload.user_id}:{action}:{int(time.time() * 1000)}",
                "action": action,
                "messageId": str(payload.message_id),
                "channelId": str(payload.channel_id),
                "discordUserId": str(payload.user_id),
                "discordName": getattr(user, "name", None),
                "displayName": getattr(user, "display_name", None),
                "sku": sku,
                "productName": title,
                "at": _now_iso(),
            })
        except Exception as e:  # never disturb the legacy handlers
            print(f"[preorder-mirror] reaction not queued: {type(e).__name__}")

    async def on_raw_reaction_add(self, payload):
        await self._reaction(payload, "ADD")

    async def on_raw_reaction_remove(self, payload):
        await self._reaction(payload, "REMOVE")

    async def on_message(self, message):
        try:
            if not self.watch_on or message.author.bot or message.guild is None:
                return
            if str(message.channel.id) not in self.watch_channels:
                return
            text = (message.content or "").strip()
            if not text or text.startswith("!") or not INTENT_RE.search(text):
                return
            self.queue.append({
                "kind": "message",
                "eventId": f"m:{message.id}",
                "messageId": str(message.id),
                "channelId": str(message.channel.id),
                "discordUserId": str(message.author.id),
                "discordName": message.author.name,
                "displayName": getattr(message.author, "display_name", None),
                "text": text[:2000],
                "messageUrl": message.jump_url if re.match(r"^https://(ptb\.|canary\.)?discord(app)?\.com/channels/\d+/\d+/\d+$", message.jump_url or "") else None,
                "at": message.created_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            })
        except Exception as e:
            print(f"[preorder-mirror] message not queued: {type(e).__name__}")

    # ---- delivery -----------------------------------------------------
    async def _deliver(self):
        async with httpx.AsyncClient(timeout=8) as http:
            while True:
                await asyncio.sleep(3)
                if not self.queue:
                    continue
                batch = [self.queue.popleft() for _ in range(min(50, len(self.queue)))]
                try:
                    r = await http.post(f"{self.url}/internal/hc/preorders/discord-events",
                                        headers={"x-hc-preorder-key": self.key}, json={"events": batch})
                    if r.status_code != 200:
                        raise RuntimeError(f"status {r.status_code}")
                    results = {x.get("eventId"): x.get("state") for x in r.json().get("results", [])}
                    retry = [e for e in batch if results.get(e["eventId"]) == "RETRY"]
                    self.sent += len(batch) - len(retry)
                    for e in reversed(retry):
                        self.queue.appendleft(e)
                    if retry:
                        await asyncio.sleep(20)
                except Exception as e:
                    self.failed += 1
                    for item in reversed(batch):
                        self.queue.appendleft(item)
                    print(f"[preorder-mirror] delivery failed ({type(e).__name__}); {len(self.queue)} waiting")
                    await asyncio.sleep(30)

    # ---- reading posts ------------------------------------------------
    async def _read_posts(self):
        await asyncio.sleep(20)
        while True:
            try:
                since = datetime.now(timezone.utc) - timedelta(days=READ_DAYS)
                for cid in self.reaction_channels:
                    channel = self.bot.get_channel(int(cid))
                    if channel is None:
                        try:
                            channel = await self.bot.fetch_channel(int(cid))
                        except Exception:
                            continue
                    async for message in channel.history(limit=200, after=since, oldest_first=False):
                        text = _post_text(message).replace("*", "").replace("_", "")
                        sku = SKU_RE.search(text)
                        if not sku:
                            continue
                        counts = tuple(sorted((str(r.emoji), r.count) for r in message.reactions))
                        title = message.embeds[0].title if message.embeds and message.embeds[0].title else None
                        signature = (counts, title, sku.group(1))
                        if self.post_marks.get(message.id) == signature:
                            continue
                        reactors = {}
                        for reaction in message.reactions:
                            async for u in reaction.users(limit=500):
                                if not u.bot and str(u.id) not in reactors:
                                    reactors[str(u.id)] = {"id": str(u.id), "name": u.name}
                        price = PRICE_RE.search(text)
                        self.post_queue.append((message.id, signature, {
                            "messageId": str(message.id),
                            "channelId": str(message.channel.id),
                            "title": str(title)[:200] if title else None,
                            "sku": sku.group(1)[:64],
                            "price": price.group(1) if price else None,
                            "messageUrl": message.jump_url if URL_RE.match(message.jump_url or "") else None,
                            "postedAt": message.created_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
                            "reactors": list(reactors.values())[:500],
                        }))
                await self._send_posts()
            except Exception as e:
                print(f"[preorder-mirror] post read failed: {type(e).__name__}")
            await asyncio.sleep(READ_EVERY)

    async def _send_posts(self):
        async with httpx.AsyncClient(timeout=15) as http:
            while self.post_queue:
                batch = [self.post_queue.popleft() for _ in range(min(3, len(self.post_queue)))]
                try:
                    r = await http.post(f"{self.url}/internal/hc/preorders/discord-posts",
                                        headers={"x-hc-preorder-key": self.key}, json={"posts": [b[2] for b in batch]})
                    if r.status_code != 200:
                        raise RuntimeError(f"status {r.status_code}")
                    states = {x.get("messageId"): x.get("state") for x in r.json().get("results", [])}
                    for mid, signature, post in batch:
                        if states.get(post["messageId"]) == "READ":
                            self.post_marks[mid] = signature
                    if len(self.post_marks) > 2000:
                        self.post_marks.pop(next(iter(self.post_marks)))
                except Exception as e:
                    print(f"[preorder-mirror] posts not sent ({type(e).__name__}); will read again")
                    self.post_queue.clear()
                    return

    async def on_ready(self):
        if self.read_on and (self.read_task is None or self.read_task.done()):
            self.read_task = asyncio.create_task(self._read_posts())
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self._deliver())
            print(f"[preorder-mirror] ON: reactions in {len(self.reaction_channels)} channel(s), "
                  f"message watch {'on' if self.watch_on else 'off'}, post reading {'on' if self.read_on else 'off'}")


def setup(bot, channel_map):
    """Register the mirror's listeners beside the legacy handlers, if turned on."""
    if os.environ.get("HC_PREORDER_MIRROR", "").strip().lower() != "on":
        print("[preorder-mirror] off (set HC_PREORDER_MIRROR=on to run beside the Sheets path)")
        return None
    mirror = PreorderMirror(bot, channel_map)
    if not mirror.url or len(mirror.key) < 16:
        print("[preorder-mirror] off: HC_PREORDER_API_URL or HC_PREORDER_API_KEY missing")
        return None
    # add_listener adds to, never replaces, the @bot.event handlers in main.py.
    bot.add_listener(mirror.on_raw_reaction_add, "on_raw_reaction_add")
    bot.add_listener(mirror.on_raw_reaction_remove, "on_raw_reaction_remove")
    bot.add_listener(mirror.on_message, "on_message")
    bot.add_listener(mirror.on_ready, "on_ready")
    return mirror
