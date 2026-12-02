import unittest
from types import SimpleNamespace as NS
from january_member_review import preview_member_review, ReviewUnavailable


class ReviewTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.guild = NS(id=123456789012345678)
        self.members = [self.member(123456789012345679), self.member(123456789012345680, True)]
        self.decisions = [True, True]
        self.calls = []
        self.cohort = {"kind": "fixture", "migrationState": "complete", "evidenceId": "fixture"}
        self.result = {"applyAllowed": False, "rows": [], "guildId": str(self.guild.id), "cohort": dict(self.cohort)}
        self.incomplete = False

    def member(self, uid, bot=False, guild=None):
        return NS(id=uid, bot=bot, guild=guild or self.guild,
                  name="Fixture", display_name="Fixture", global_name=None)

    async def authorize(self, context, guild_id):
        self.calls.append("auth")
        return self.decisions.pop(0)

    async def enumerate(self, guild):
        self.calls.append("enumerate")
        for member in self.members:
            yield member
        if self.incomplete:
            raise RuntimeError("private provider error")

    async def preview(self, context, guild_id, rows):
        self.calls.append("preview")
        self.rows = rows
        return self.result

    async def run_review(self, guild_id="123456789012345678"):
        return await preview_member_review(context=object(), guild=self.guild,
            configured_guild_id=guild_id, authorize=self.authorize,
            enumerate_complete=self.enumerate, shared_preview=self.preview, expected_cohort=self.cohort)

    async def test_exact_ids_and_bot_exclusion(self):
        self.assertEqual(await self.run_review(), self.result)
        self.assertEqual(self.calls, ["auth", "enumerate", "preview", "auth"])
        self.assertEqual(self.rows, [{"discordUserId": "123456789012345679", "bot": False,
            "username": "Fixture", "displayName": "Fixture", "globalName": None}])

    async def test_wrong_guild(self):
        with self.assertRaises(ReviewUnavailable):
            await self.run_review("123456789012345999")
        self.assertEqual(self.calls, [])

    async def test_initial_denial(self):
        self.decisions = [False]
        with self.assertRaises(ReviewUnavailable):
            await self.run_review()
        self.assertEqual(self.calls, ["auth"])

    async def test_final_denial(self):
        self.decisions = [True, False]
        with self.assertRaises(ReviewUnavailable):
            await self.run_review()
        self.assertEqual(self.calls[-1], "auth")

    async def test_duplicate_id(self):
        self.members.append(self.members[0])
        with self.assertRaises(ReviewUnavailable):
            await self.run_review()
        self.assertNotIn("preview", self.calls)

    async def test_cross_guild_member(self):
        self.members.append(self.member(123456789012345681, guild=NS(id=123456789012345999)))
        with self.assertRaises(ReviewUnavailable):
            await self.run_review()
        self.assertNotIn("preview", self.calls)

    async def test_incomplete_enumeration(self):
        self.incomplete = True
        with self.assertRaisesRegex(ReviewUnavailable, "^Member review unavailable$"):
            await self.run_review()
        self.assertNotIn("preview", self.calls)

    async def test_mutation_response_denied(self):
        self.result = {"applyAllowed": True}
        with self.assertRaises(ReviewUnavailable):
            await self.run_review()

    async def test_invalid_id(self):
        self.members[0].id = 1.2345678901234568e17
        with self.assertRaises(ReviewUnavailable):
            await self.run_review()
        self.assertNotIn("preview", self.calls)

    async def test_missing_decision_denied(self):
        self.decisions = [1]
        with self.assertRaises(ReviewUnavailable):
            await self.run_review()
        self.assertEqual(self.calls, ["auth"])

    async def test_pending_cohort_no_read(self):
        self.cohort['migrationState'] = 'pending'
        with self.assertRaises(ReviewUnavailable):
            await self.run_review()
        self.assertEqual(self.calls, [])

    async def test_result_cohort_mismatch(self):
        self.result['cohort']['kind'] = 'store'
        with self.assertRaises(ReviewUnavailable):
            await self.run_review()

    async def test_result_guild_mismatch(self):
        self.result['guildId'] = '123456789012345999'
        with self.assertRaises(ReviewUnavailable):
            await self.run_review()

    async def test_out_of_range_id(self):
        self.members[0].id = '18446744073709551616'
        with self.assertRaises(ReviewUnavailable):
            await self.run_review()
        self.assertNotIn('preview', self.calls)
