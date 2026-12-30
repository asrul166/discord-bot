import io
import os
import tempfile
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, MagicMock, patch

import bot
import captions
from PIL import Image


class CaptionTests(unittest.TestCase):
    def test_rotation(self):
        groups = [options for _, options in captions.SHIP_CAPTIONS + captions.VS_CAPTIONS]
        groups.append(captions.JODOH_COMMENTS)
        groups.extend(captions.PROFILE_COMMENTS.values())
        groups.extend(captions.WANTED_COMMENTS.values())
        groups.append(captions.LEAGUE_COMMENTS)
        self.assertEqual(len(set().union(*groups)), 176)
        with patch.object(captions, "_remaining", {}):
            for group in groups:
                cycle = [captions.next_comment(group) for _ in group]
                self.assertCountEqual(cycle, group)
                self.assertNotEqual(cycle[-1], captions.next_comment(group))

    def test_score_ranges(self):
        for low, table, pick in [(0, captions.SHIP_CAPTIONS, bot.get_ship_caption),
                                 (50, captions.VS_CAPTIONS, bot.get_vs_caption)]:
            for high, options in table:
                for score in range(low, high + 1):
                    self.assertIn(pick(score), options)
                low = high + 1


class CardTests(unittest.TestCase):
    def test_long_and_emoji_names(self):
        avatar = io.BytesIO()
        Image.new("RGB", (64, 80), "purple").save(avatar, "PNG")
        data = avatar.getvalue()
        names = ("W" * 32, "😸")
        for pct in (0, 86, 100):
            with self.subTest(ship=pct):
                with Image.open(bot.build_ship_image(data, data, pct, *names)) as image:
                    self.assertEqual(image.size, (1200, 620))
                    image.verify()
        for side in ("left", "right"):
            result = bot.build_vs_image(data, data, side, 100, bot.get_vs_caption(100), *names)
            with Image.open(result) as image:
                self.assertEqual(image.size, (1200, 600))
                image.verify()
        result = bot.build_jodoh_image(data, data, *names, "2026-12-30")
        with Image.open(result) as image:
            self.assertEqual(image.size, (1200, 680))
            image.verify()


class BotTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        storage = patch.multiple(bot, state={}, STATE_FILE=os.path.join(folder.name, "state.json"))
        storage.start()
        self.addCleanup(storage.stop)
        self.ctx = Obj(author=Obj(id=1), channel=Obj(id=2), guild=Obj(id=3), send=AsyncMock())

    async def test_reminder_commands(self):
        self.assertEqual(bot.parse_duration("1H30m"), 5400)
        self.assertIsNone(bot.parse_duration("10mabc"))
        run = bot.remindme.callback
        await run(self.ctx, "10m", pesan="makan")
        key = bot.get_reminders()[0]["id"][:8]
        for author, channel in [(9, 2), (1, 9), (1, 2)]:
            self.ctx.author.id, self.ctx.channel.id = author, channel
            await run(self.ctx, "list")
            self.assertEqual(key in self.ctx.send.call_args.args[0], (author, channel) == (1, 2))
            await run(self.ctx, "cancel", pesan=key)
        self.assertEqual(bot.load_state()["__reminders__"], [])

    async def test_retry_and_concurrent_creation(self):
        key = bot.add_reminder(1, 2, 0, "first")
        channel = Obj(send=AsyncMock(side_effect=RuntimeError("simulated failure")))
        with patch.object(bot.bot, "get_channel", return_value=channel):
            await bot.reminder_task()
            saved = bot.load_state()["__reminders__"][0]
            self.assertEqual(saved["id"], key)
            self.assertGreater(saved["retry_at"], 0)
            await bot.reminder_task()
            channel.send.assert_awaited_once()
            bot.get_reminders()[0]["retry_at"] = 0
            channel.send.side_effect = lambda *a, **kw: bot.add_reminder(1, 2, 0, "second")
            await bot.reminder_task()
            self.assertEqual([r["message"] for r in bot.get_reminders()], ["second"])

    async def test_help_categories(self):
        await bot.help_command.callback(self.ctx)
        view = self.ctx.send.call_args.kwargs["view"]
        interaction = Obj(response=Obj(edit_message=AsyncMock()))
        for choice in ("1", "0", "2", "all"):
            view.category._values = [choice]
            await view.category.callback(interaction)
            embed = interaction.response.edit_message.call_args.kwargs["embed"]
            self.assertEqual(len(embed.fields), 3 if choice == "all" else 1)
            self.assertTrue(all(len(f.value) <= 1024 for f in embed.fields))

    async def test_vs(self):
        bot.state["3"] = {"vs_stats": {"1": 3}}
        with patch.object(bot, "get_vs_period", return_value=100):
            self.assertTrue(bot.record_vs_win(3, 1, 2, 2))
            self.assertFalse(bot.record_vs_win(3, 2, 1, 2))
        member = Obj(id=1, display_name="Alex", display_avatar=Obj(url="https://example.org/avatar"))
        self.ctx.typing = MagicMock()
        avatar = io.BytesIO()
        Image.new("RGB", (64, 64), "orange").save(avatar, "PNG")
        with patch.object(bot, "fetch_avatar_bytes", AsyncMock(return_value=avatar.getvalue())):
            await bot.vsstats_command.callback(self.ctx, member)
            self.check_card("vsstats.png", "75.0%")
            await bot.wanted.callback(self.ctx, member)
            self.check_card("wanted.png", "Buronan utama • Alex • Rp 2.500.000")
            await bot.wanted.callback(self.ctx, Obj(id=9, display_name="W"*32))
            self.check_card("wanted.png", "Rp 500 • Belum pernah duel")
        self.ctx.guild.get_member = lambda uid: member if uid == 1 else None
        await bot.vsstats_command.callback(self.ctx)
        self.check_card("klasemen.png", "#1 Alex • 3 menang, 1 kalah • +2")
        self.assertEqual(bot.get_vs_record(3, 1), (3, 1))

    def check_card(self, filename, text):
        file = self.ctx.send.call_args.kwargs["file"]
        self.assertEqual(file.filename, filename)
        self.assertIn(text, file.description)
        with Image.open(file.fp) as image:
            image.verify()
        file.close()

    async def test_stats_text_fallback(self):
        self.ctx.typing = MagicMock()
        with patch.object(bot, "fetch_avatar_bytes", AsyncMock(side_effect=OSError("offline"))):
            await bot.wanted.callback(self.ctx, Obj(id=9, display_name="Alex"))
        self.ctx.send.assert_awaited_once()
        self.assertIn("Alex • Rp 500", self.ctx.send.call_args.args[0])
