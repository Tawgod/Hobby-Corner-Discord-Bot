import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
from january_customer_workflow import (private_link_command, order_intake_preview,
    staff_link_preview, test_notification_preview as notification_preview, snowflake)


class WorkflowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.guild = '123456789012345678'
        self.uid = '123456789012345679'
        self.interaction = NS(guild_id=int(self.guild), id=123456789012345680,
            user=NS(id=int(self.uid), bot=False), response=NS(defer=AsyncMock()), followup=NS(send=AsyncMock()))
        self.admit = AsyncMock(return_value={'state': 'proof-ready', 'proofRef': 'proof', 'context': 'fixture'})
        self.proposal = AsyncMock(return_value={'state': 'proposed', 'applyAllowed': False,
            'proofRef': 'proof', 'method': 'self', 'orderId': None, 'discordUserId': self.uid})

    async def invoke(self):
        await private_link_command(self.interaction, guild_id=self.guild, admit_self=self.admit, link_proposal=self.proposal)
        self.interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
        self.interaction.followup.send.assert_awaited_once()
        call = self.interaction.followup.send.call_args
        self.assertEqual(call.kwargs, {'ephemeral': True})
        self.assertNotIn(self.uid, call.args[0])
        self.assertNotIn('proof', call.args[0])
        return call.args[0]

    async def test_private_key_only_proposal(self):
        self.assertIn('review completed', await self.invoke())
        self.admit.assert_awaited_once_with(self.interaction, {'guildId': self.guild,
            'discordUserId': self.uid, 'interactionRef': '123456789012345680'})
        self.proposal.assert_awaited_once_with({'context': 'fixture', 'request': {'proofRef': 'proof'}})

    async def test_pending_registration(self):
        self.admit.return_value = {'state': 'pending-registration'}
        self.assertIn('registration requires', await self.invoke())
        self.proposal.assert_not_awaited()

    async def test_pending_verification(self):
        self.admit.return_value = {'state': 'pending-verification'}
        self.assertIn('verification is pending', await self.invoke())
        self.proposal.assert_not_awaited()

    async def test_other_guild(self):
        self.interaction.guild_id = 123456789012345999
        self.assertIn('unavailable', await self.invoke())
        self.admit.assert_not_awaited()

    async def test_wrong_customer_proof(self):
        self.proposal.return_value['discordUserId'] = '123456789012345999'
        self.assertIn('unavailable', await self.invoke())

    async def test_error_not_disclosed(self):
        self.admit.side_effect = RuntimeError('secret fixture details')
        self.assertNotIn('secret', await self.invoke())

    async def test_staff_order_binding(self):
        self.proposal.return_value.update(method='staff-order', orderId='0007')
        for order, expected in [('0007', 'proposed'), ('7', 'review')]:
            result = await staff_link_preview(context='fixture', proof_ref='proof', order_id=order, link_proposal=self.proposal)
            self.assertEqual(result, {'state': expected, 'applyAllowed': False})

    async def test_intake_routes_without_create_or_send(self):
        for state, cid in [('linked', '0002'), ('review', None), ('unlinked', None), ('unavailable', None)]:
            lookup = AsyncMock(return_value={'state': state, 'customerId': cid, 'createAllowed': False, 'sendAllowed': False})
            result = await order_intake_preview(context='fixture', interaction_ref='interaction', order_ref='order', lookup=lookup)
            self.assertEqual(result, {'state': state, 'customerId': cid, 'manualOrderPathAvailable': True})
            lookup.assert_awaited_once_with({'context': 'fixture', 'request': {'interactionRef': 'interaction', 'orderRef': 'order'}})

    async def test_unsafe_intake_response(self):
        lookup = AsyncMock(return_value={'state': 'linked', 'customerId': '0002', 'createAllowed': True, 'sendAllowed': False})
        self.assertEqual((await order_intake_preview(context='fixture', interaction_ref='i', order_ref='o', lookup=lookup))['state'], 'unavailable')

    def test_snowflake_bounds(self):
        self.assertEqual(snowflake(18446744073709551615), '18446744073709551615')
        for bad in ['18446744073709551616', '012345678901234567', 1.2345678901234568e17, True]:
            with self.assertRaises(ValueError):
                snowflake(bad)


class NotificationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.read = AsyncMock(return_value={'mode': 'test', 'revision': 'r1'})
        self.resolve = AsyncMock(return_value={'status': 'PREVIEW_ONLY', 'sendAllowed': False,
            'settingsRevision': 'r1', 'destination': {'channelId': '123456789012345678'},
            'payload': {'content': '[TEST] Fictional', 'allowed_mentions': {'parse': []}}})
        self.verify = AsyncMock(return_value=True)
        self.confirm = AsyncMock(return_value=True)

    async def invoke(self):
        return await notification_preview(context='fixture', tool='unified-orders', event='special-order.ready',
            read_settings=self.read, resolve_preview=self.resolve, verify_destination=self.verify, confirm_current=self.confirm)

    async def test_shared_preview_only(self):
        result = await self.invoke()
        self.assertEqual(result['status'], 'PREVIEW_ONLY')
        self.assertIs(result['sendAllowed'], False)
        self.resolve.assert_awaited_once_with({'snapshot': {'mode': 'test', 'revision': 'r1'},
            'tool': 'unified-orders', 'event': 'special-order.ready', 'expectedRevision': 'r1'})
        self.confirm.assert_awaited_once_with('fixture', 'unified-orders', 'special-order.ready', 'r1')

    async def test_normal_missing_and_invalid_modes(self):
        for snapshot in [{'mode': 'normal', 'revision': 'r1'}, {}, {'mode': 'unknown'}]:
            self.read.return_value = snapshot
            self.assertEqual((await self.invoke())['status'], 'UNAVAILABLE')
        self.resolve.assert_not_awaited()

    async def test_invalid_override_no_fallback(self):
        self.resolve.return_value = {'status': 'UNAVAILABLE', 'sendAllowed': False}
        self.assertEqual((await self.invoke())['status'], 'UNAVAILABLE')
        self.verify.assert_not_awaited()

    async def test_stale_revision(self):
        self.resolve.return_value['settingsRevision'] = 'r2'
        self.assertEqual((await self.invoke())['status'], 'UNAVAILABLE')
        self.verify.assert_not_awaited()

    async def test_unverified_destination(self):
        self.verify.return_value = False
        self.assertEqual((await self.invoke())['status'], 'UNAVAILABLE')
        self.confirm.assert_not_awaited()

    async def test_settings_withdrawn(self):
        self.confirm.return_value = False
        self.assertEqual((await self.invoke())['status'], 'UNAVAILABLE')
