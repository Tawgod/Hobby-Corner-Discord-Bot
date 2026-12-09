import unittest
from unittest.mock import AsyncMock
from january_link_execution import execute_verified_link


class LinkTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.p = dict(state='proposed', applyAllowed=False, proofRef='p1', customerId='0002',
                      discordUserId='123456789012345679', method='self', orderId=None,
                      expiresAt='2099-01-01T00:00:00Z', evidenceId='e1', sourceRevision='r1',
                      observedAt='2026-12-09T00:00:00Z', cohort=dict(kind='store', migrationState='complete', evidenceId='cohort'))
        self.receipt = dict(state='verified', receiptRef='receipt1', proofRef='p1', customerId='0002',
                            discordUserId=self.p['discordUserId'], revision='r2')
        self.propose = AsyncMock(return_value=self.p)
        self.apply = AsyncMock(return_value=self.receipt)
        self.inspect = AsyncMock(return_value=dict(self.receipt))

    async def run_link(self, **overrides):
        args = dict(enabled=True, context='trusted', proof_ref='p1', discord_user_id=self.p['discordUserId'],
                    method='self', order_id=None, propose=self.propose, apply=self.apply, inspect=self.inspect)
        return await execute_verified_link(**(args | overrides))

    async def test_success(self):
        self.assertEqual(await self.run_link(), {'state':'linked','retryAllowed':False})
        self.apply.assert_awaited_once_with('trusted', self.p)
        self.inspect.assert_awaited_once_with('trusted', self.receipt)

    async def test_disabled(self):
        self.assertEqual((await self.run_link(enabled=False))['state'], 'review')
        self.propose.assert_not_awaited()

    async def test_preserve(self):
        self.p['state']='preserve'
        self.assertEqual((await self.run_link())['state'], 'preserved')
        self.apply.assert_not_awaited()

    async def test_wrong_proof_or_expired_or_fixture(self):
        for field, value in [('proofRef','other'),('expiresAt','2000-01-01T00:00:00Z'),('cohort',{'kind':'fixture'}),('applyAllowed',True),('orderId','0007')]:
            with self.subTest(field=field):
                original=self.p[field]; self.p[field]=value
                self.assertEqual((await self.run_link())['state'], 'review')
                self.p[field]=original
        self.apply.assert_not_awaited()

    async def test_staff_exact_order(self):
        self.p.update(method='staff-order', orderId='0007')
        self.assertEqual((await self.run_link(method='staff-order', order_id='7'))['state'], 'review')
        self.assertEqual((await self.run_link(method='staff-order', order_id='0007'))['state'], 'linked')
        self.apply.assert_awaited_once()

    async def test_unknown_no_retry(self):
        self.apply.side_effect=TimeoutError('private')
        self.assertEqual(await self.run_link(), {'state':'inspection-required','retryAllowed':False})
        self.apply.assert_awaited_once(); self.inspect.assert_not_awaited()

    async def test_wrong_receipt(self):
        self.receipt['customerId']='2'
        self.assertEqual((await self.run_link())['state'], 'inspection-required')
        self.inspect.assert_not_awaited()

    async def test_readback_mismatch(self):
        self.inspect.return_value=dict(self.receipt, revision='r3')
        self.assertEqual((await self.run_link())['state'], 'inspection-required')
        self.apply.assert_awaited_once(); self.inspect.assert_awaited_once()

    async def test_proposal_failure(self):
        self.propose.side_effect=RuntimeError('private')
        self.assertEqual((await self.run_link())['state'], 'review')
        self.apply.assert_not_awaited()
