"""Explicit offline test: python january_settings_reciprocal_test.py ADMIN_MJS_PATH."""
import asyncio
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from january_customer_workflow import test_notification_preview


async def main(path):
    source = path.read_bytes()
    blob = hashlib.sha1(f'blob {len(source)}\0'.encode() + source).hexdigest()
    assert blob == '0b5b80a1fe13ce0c66838d271bab61601cd946bc', 'Unexpected Admin resolver revision'
    async def resolve(request):
        output = subprocess.run(['node', '--input-type=module', '-e',
            'import {resolveNotificationPreview} from ' + json.dumps(path.resolve().as_uri()) + ';' +
            'let s=""; for await (const c of process.stdin) s+=c; console.log(JSON.stringify(resolveNotificationPreview(JSON.parse(s))))'],
            input=json.dumps(request), text=True, capture_output=True, check=True, timeout=5)
        return json.loads(output.stdout)

    def dest(channel, user=None, role=None):
        return dict(guildId='123456789012345678', channelId=channel, userId=user, roleId=role)
    global_dest = dest('123456789012345679')
    tool_dest = dest('123456789012345680', '123456789012345681')
    event_dest = dest('123456789012345682', '123456789012345683', '123456789012345684')
    async def exercise(snapshot, expected, *, event='special-order.ready', current=True, verified=True):
        async def read_settings(*args): return snapshot
        async def verify_destination(*args): return verified
        async def confirm_current(*args): return current
        actual = await test_notification_preview(context='fictional', tool='unified-orders', event=event,
            read_settings=read_settings, resolve_preview=resolve,
            verify_destination=verify_destination, confirm_current=confirm_current)
        assert actual['sendAllowed'] is False
        if expected is None:
            assert actual == {'status': 'UNAVAILABLE', 'sendAllowed': False}, actual
        else:
            assert actual['status'] == 'PREVIEW_ONLY' and actual['destination'] == expected, actual
            mentions = actual['payload']['allowed_mentions']
            assert mentions == dict(parse=[], users=[expected['userId']] if expected['userId'] else [],
                roles=[expected['roleId']] if expected['roleId'] else [], replied_user=False)
            assert '[TEST]' in actual['payload']['content']
        print('PASS', event, 'preview' if expected else 'denied')

    base = dict(revision='r1', mode='test', testDefaults=global_dest, toolOverrides={}, eventOverrides={})
    tool = dict(base, toolOverrides={'unified-orders': tool_dest})
    event = dict(tool, eventOverrides={'special-order.ready': event_dest})
    await exercise(base, global_dest)
    await exercise(tool, tool_dest)
    await exercise(event, event_dest)
    await exercise(dict(event, eventOverrides={'special-order.ready': None}), None)
    await exercise(dict(base, testDefaults=dest('18446744073709551616')), None)
    await exercise(dict(base, testDefaults=dest('123456789012345679', role=global_dest['guildId'])), None)
    await exercise(dict(base, mode='normal'), None)
    await exercise(base, None, current=False)
    await exercise(base, None, verified=False)
    await exercise(base, None, event='gw-preorder.update')  # Known unregistered event at this pin.


if __name__ == '__main__':
    asyncio.run(main(Path(sys.argv[1])))
