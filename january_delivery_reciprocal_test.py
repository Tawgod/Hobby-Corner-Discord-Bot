"""Offline Python/Node reciprocal test using the exact reviewed Admin resolver.

Run: python january_delivery_reciprocal_test.py /path/to/notification-preview.mjs [orders-notification-test-mode.mjs]
No Discord SDK, credentials, network, or production data required.
"""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import unittest
from copy import deepcopy
from january_test_delivery import deliver_test

ADMIN_BLOB = '9a5e5c54f7604fb048efaf9c2da6285d2c8f5639'
EVENTS = ('special-order.pickup-reminder', 'special-order.ready', 'special-order.ready-review', 'preorder.announcement',
          'preorder.ready', 'gw-preorder.announcement', 'gw-preorder.confirmation',
          'gw-preorder.auto-submit-failure', 'gw-preorder.update', 'gw-preorder.staff-submitted',
          'gw-preorder.submission-summary', 'receiving.ready', 'timeclock.open-shift')
G, C, U, R, M = (str(10000000000000000 + i) for i in range(5))
BASE = dict(guildId=G, channelId=C, userId=U, roleId=R)
MODULE = None
ORDERS_MODULE = None


def verify_source(path):
    data = path.read_bytes()
    blob = hashlib.sha1(f'blob {len(data)}\0'.encode() + data).hexdigest()
    if blob != ADMIN_BLOB:
        raise ValueError('Unreviewed Admin resolver revision')


class Ports:
    def __init__(self):
        self.snapshot = dict(revision='r1', mode='test', testDefaults=deepcopy(BASE),
                             toolOverrides={}, eventOverrides={})
        self.claimed = []
        self.sent = []
        self.completed = []
        self.observed = None

    async def read_settings(self, *args):
        return deepcopy(self.snapshot)

    async def resolve_preview(self, arg):
        script = ('import {resolveNotificationPreview as resolve} from '
                  + json.dumps(MODULE.as_uri())
                  + '; import fs from "node:fs"; console.log(JSON.stringify(resolve(JSON.parse(fs.readFileSync(0,"utf8")))));')
        result = subprocess.run(['node', '--input-type=module', '-e', script],
                                input=json.dumps(arg), capture_output=True, text=True, timeout=10, check=True)
        return json.loads(result.stdout)

    async def confirm_current(self, context, intent):
        return intent['revision'] == self.snapshot['revision']

    async def verify_destination(self, context, intent):
        return True

    async def claim_test(self, context, intent):
        self.claimed.append(intent)
        return dict(state='claimed', claimRef='claim1', digest=intent['digest'])

    async def send_test(self, context, intent):
        self.sent.append(intent)
        self.observed = dict(claimRef=intent['claimRef'], digest=intent['digest'], messageId=M,
                             guildId=intent['destination']['guildId'], channelId=intent['destination']['channelId'])
        return deepcopy(self.observed)

    async def read_receipt(self, context, receipt):
        return deepcopy(self.observed)

    async def complete_test(self, context, receipt):
        self.completed.append(receipt)
        return True


class Reciprocal(unittest.IsolatedAsyncioTestCase):
    async def invoke(self, p, event='gw-preorder.update', tool='unified-orders'):
        return await deliver_test(enabled=True, context=object(), tool=tool, event=event,
                                  request_key='fixture1', ports=p)

    async def test_all_events(self):
        for event in EVENTS:
            with self.subTest(event=event):
                p = Ports()
                result = await self.invoke(p, event, 'timeclock' if event.startswith('timeclock.') else 'unified-orders')
                self.assertEqual(result['status'], 'TEST_DELIVERED')
                self.assertEqual(len(p.sent), 1)
                self.assertEqual(p.sent[0]['payload']['allowed_mentions'],
                                 dict(parse=[], users=[U], roles=[R], replied_user=False))
                self.assertEqual(len(p.completed), 1)

    async def test_orders_effective_mode_and_reminder_override(self):
        if ORDERS_MODULE is None:
            self.skipTest('Pass the Orders mode module for cross-tool coverage')
        p = Ports()
        p.snapshot['mode'] = 'normal'
        p.snapshot['eventOverrides']['special-order.pickup-reminder'] = dict(BASE, channelId=M)
        script = ('import {projectOrdersDiscordSettings as project} from '
                  + json.dumps(ORDERS_MODULE.as_uri())
                  + '; import fs from "node:fs"; console.log(JSON.stringify(project(JSON.parse(fs.readFileSync(0,"utf8")))));')
        args = dict(settings=p.snapshot, toolMode=dict(tool='unified-orders', mode='test', revision='m1'),
                    expectedSettingsRevision='r1', expectedModeRevision='m1')
        projected = json.loads(subprocess.run(
            ['node', '--input-type=module', '-e', script], input=json.dumps(args),
            capture_output=True, text=True, timeout=10, check=True).stdout)
        self.assertEqual(projected['modeRevision'], 'm1')
        p.snapshot = projected['snapshot']
        result = await self.invoke(p, 'special-order.pickup-reminder')
        self.assertEqual(result['status'], 'TEST_DELIVERED')
        self.assertEqual(p.sent[0]['destination']['channelId'], M)
        self.assertIn('pickup reminder', p.sent[0]['payload']['content'])

    async def test_event_override_wins_whole_destination(self):
        p = Ports()
        p.snapshot['toolOverrides']['unified-orders'] = dict(BASE, userId=None)
        chosen = dict(BASE, channelId=M, userId=None, roleId=None)
        p.snapshot['eventOverrides']['gw-preorder.update'] = chosen
        self.assertEqual((await self.invoke(p))['status'], 'TEST_DELIVERED')
        self.assertEqual(p.sent[0]['destination'], chosen)
        self.assertEqual(p.sent[0]['payload']['allowed_mentions'], dict(parse=[], users=[], roles=[], replied_user=False))

    async def test_invalid_override_no_fallback(self):
        p = Ports(); p.snapshot['eventOverrides']['gw-preorder.update'] = None
        self.assertEqual((await self.invoke(p))['status'], 'UNAVAILABLE')
        self.assertEqual(p.claimed, [])

    async def test_unknown_and_wrong_tool(self):
        for event, tool in [('gw-preorder.fake', 'unified-orders'), ('gw-preorder.update', 'timeclock')]:
            p = Ports(); self.assertEqual((await self.invoke(p, event, tool))['status'], 'UNAVAILABLE')
            self.assertEqual(p.claimed, [])

    async def test_invalid_destination(self):
        for dest in [dict(BASE, roleId=G), dict(BASE, channelId='18446744073709551616'), dict(BASE, userId='0'+U)]:
            p = Ports(); p.snapshot['testDefaults'] = dest
            self.assertEqual((await self.invoke(p))['status'], 'UNAVAILABLE')
            self.assertEqual(p.sent, [])

    async def test_normal_explicit_no_send(self):
        p = Ports(); p.snapshot['mode'] = 'normal'
        self.assertEqual((await self.invoke(p))['status'], 'NORMAL_OWNER_PATH_REQUIRED')
        self.assertEqual(p.claimed, [])

    async def test_revision_withdrawn_after_claim(self):
        p = Ports(); original_claim = p.claim_test
        async def claim(*args):
            result = await original_claim(*args)
            p.snapshot['revision'] = 'r2'
            return result
        p.claim_test = claim
        self.assertEqual((await self.invoke(p))['status'], 'INSPECTION_REQUIRED')
        self.assertEqual(p.sent, [])

    async def test_wrong_receipt_no_completion(self):
        p = Ports()
        async def wrong(*args):
            return dict(p.observed, channelId=M)
        p.read_receipt = wrong
        self.assertEqual((await self.invoke(p))['status'], 'INSPECTION_REQUIRED')
        self.assertEqual(len(p.sent), 1)
        self.assertEqual(p.completed, [])


if __name__ == '__main__':
    if len(sys.argv) not in (2, 3):
        raise SystemExit(__doc__)
    if len(sys.argv) == 3:
        ORDERS_MODULE = Path(sys.argv.pop()).resolve(strict=True)
    MODULE = Path(sys.argv.pop()).resolve(strict=True)
    verify_source(MODULE)
    unittest.main(verbosity=2)
