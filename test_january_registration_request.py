import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
from january_registration_request import private_registration_request


class RegistrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.identity = dict(guildId='123456789012345678', discordUserId='123456789012345679', interactionRef='123456789012345680')
        self.endpoint = 'https://example.invalid/registration'
        self.url = self.endpoint + '?continuation=opaque-fixture'
        self.interaction = NS(guild_id=int(self.identity['guildId']), id=int(self.identity['interactionRef']), user=NS(id=int(self.identity['discordUserId']),bot=False), response=NS(defer=AsyncMock()),followup=NS(send=AsyncMock()))
        self.port = AsyncMock(return_value=dict(identity=self.identity.copy(), admitted=True, state='form-ready', registrationRef='pending-fixture', respondentUrl=self.url))

    async def invoke(self):
        await private_registration_request(self.interaction, guild_id=self.identity['guildId'], respondent_endpoint=self.endpoint, request_registration=self.port)
        self.interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
        self.interaction.followup.send.assert_awaited_once()
        call = self.interaction.followup.send.call_args
        self.assertEqual(call.kwargs, dict(ephemeral=True))
        self.assertNotIn('pending-fixture',call.args[0])
        return call.args[0]

    async def test_private_form(self):
        self.assertIn('<'+self.url+'>',await self.invoke())
        self.port.assert_awaited_once_with(self.interaction,self.identity)

    async def test_submitted(self):
        self.port.return_value['state']='submitted'
        self.assertIn('already been submitted',await self.invoke())

    async def test_linked(self):
        self.port.return_value['state']='linked'
        self.assertIn('already linked',await self.invoke())

    async def test_existing_verification(self):
        self.port.return_value['state']='verification-required'
        self.assertIn('account-linking option',await self.invoke())

    async def test_wrong_guild(self):
        self.interaction.guild_id=123456789012345999
        self.assertIn('unavailable',await self.invoke())
        self.port.assert_not_awaited()

    async def test_bot_denied(self):
        self.interaction.user.bot=True
        self.assertIn('unavailable',await self.invoke())
        self.port.assert_not_awaited()

    async def test_wrong_binding(self):
        self.port.return_value['identity']['discordUserId']='123456789012345999'
        self.assertIn('unavailable',await self.invoke())

    async def test_unadmitted(self):
        self.port.return_value['admitted']=False
        self.assertIn('unavailable',await self.invoke())

    async def test_editor_endpoint_denied(self):
        self.endpoint='https://example.invalid/forms/edit'
        self.port.return_value['respondentUrl']=self.endpoint+'?continuation=opaque'
        self.assertIn('unavailable',await self.invoke())

    async def test_wrong_destination(self):
        self.port.return_value['respondentUrl']='https://other.invalid/registration?continuation=opaque'
        self.assertIn('unavailable',await self.invoke())

    async def test_raw_discord_id_denied(self):
        self.port.return_value['respondentUrl']=self.endpoint+'?user='+self.identity['discordUserId']
        self.assertIn('unavailable',await self.invoke())

    async def test_missing_continuation_denied(self):
        self.port.return_value['respondentUrl']=self.endpoint
        self.assertIn('unavailable',await self.invoke())

    async def test_uncertain_error_no_retry(self):
        self.port.side_effect=RuntimeError('private detail')
        message=await self.invoke()
        self.assertIn('unavailable',message)
        self.assertNotIn('private detail',message)
        self.port.assert_awaited_once()
