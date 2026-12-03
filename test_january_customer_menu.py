import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from january_customer_menu import private_customer_menu, private_status, UNAVAILABLE

G, U, I = (10000000000000000+i for i in range(3))

def interaction(guild=G, user=U, bot=False, iid=I):
    return SimpleNamespace(guild_id=guild, user=SimpleNamespace(id=user, bot=bot), id=iid,
        response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()))

class MenuTests(unittest.IsolatedAsyncioTestCase):
    async def menu(self, origin):
        self.ports = dict(guild_id=str(G), respondent_endpoint='https://example.invalid/form',
            admit_self=AsyncMock(), link_proposal=AsyncMock(), request_registration=AsyncMock(),
            read_status=AsyncMock(), view_factory=lambda dispatch: dispatch)
        await private_customer_menu(origin, **self.ports)
        return origin.response.send_message.call_args.kwargs.get('view')
    async def test_private_menu(self):
        i=interaction(); self.assertTrue(callable(await self.menu(i)))
        self.assertTrue(i.response.send_message.call_args.kwargs['ephemeral'])
    async def test_invalid_origin(self):
        for i in (interaction(guild=G+5),interaction(bot=True),interaction(guild=None)):
            self.assertIsNone(await self.menu(i)); i.response.send_message.assert_awaited_once_with(UNAVAILABLE,ephemeral=True)
    async def test_wrong_actor_or_action(self):
        d=await self.menu(interaction())
        for i,a in ((interaction(user=U+5),'status'),(interaction(guild=G+5),'status'),(interaction(bot=True),'register'),(interaction(),'bad')):
            await d(i,a); i.response.send_message.assert_awaited_once_with(UNAVAILABLE,ephemeral=True)
        self.ports['read_status'].assert_not_awaited(); self.ports['request_registration'].assert_not_awaited()
    async def test_link_delegates(self):
        d=await self.menu(interaction()); i=interaction(iid=I+1)
        with patch('january_customer_menu.private_link_command',new_callable=AsyncMock) as handler:
            await d(i,'link'); handler.assert_awaited_once_with(i,guild_id=str(G),admit_self=self.ports['admit_self'],link_proposal=self.ports['link_proposal'])
    async def test_registration_delegates(self):
        d=await self.menu(interaction()); i=interaction(iid=I+1)
        with patch('january_customer_menu.private_registration_request',new_callable=AsyncMock) as handler:
            await d(i,'register'); handler.assert_awaited_once_with(i,guild_id=str(G),respondent_endpoint=self.ports['respondent_endpoint'],request_registration=self.ports['request_registration'])
    async def test_assistance_private_no_ports(self):
        d=await self.menu(interaction()); i=interaction(iid=I+1); await d(i,'assistance')
        self.assertTrue(i.response.send_message.call_args.kwargs['ephemeral']); self.ports['read_status'].assert_not_awaited()
    async def test_status_exact_new_interaction(self):
        d=await self.menu(interaction()); i=interaction(iid=I+1)
        identity={'guildId':str(G),'discordUserId':str(U),'interactionRef':str(I+1)}
        self.ports['read_status'].return_value={'admitted':True,'identity':identity,'state':'pending-registration','customerId':'DO NOT DISCLOSE'}
        await d(i,'status'); self.ports['read_status'].assert_awaited_once_with(i,identity)
        i.response.defer.assert_awaited_once_with(ephemeral=True,thinking=True)
        self.assertIn('pending',i.followup.send.call_args.args[0]); self.assertNotIn('DO NOT DISCLOSE',i.followup.send.call_args.args[0]); self.assertTrue(i.followup.send.call_args.kwargs['ephemeral'])
    async def test_status_mismatch_denied(self):
        i=interaction(); p=AsyncMock(return_value={'admitted':True,'identity':{},'state':'linked'})
        await private_status(i,guild_id=str(G),read_status=p); i.followup.send.assert_awaited_once_with(UNAVAILABLE,ephemeral=True)
    async def test_status_uncertain_no_retry(self):
        i=interaction(); p=AsyncMock(side_effect=TimeoutError())
        await private_status(i,guild_id=str(G),read_status=p); p.assert_awaited_once(); i.followup.send.assert_awaited_once_with(UNAVAILABLE,ephemeral=True)
