"""Unmounted C12 test delivery consumer; host ports are not commissioned.

No normal recipient, message text, business queue or storage implementation.
Ports below are proposed Bot integration seams, not shared service contracts.
"""
import hashlib
import json
import re
from copy import deepcopy


def _id(value):
    return (type(value) is str and re.fullmatch(r'[1-9][0-9]{16,19}', value)
            and int(value) <= 18446744073709551615)


def _ref(value):
    return type(value) is str and re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', value)


def _safe_preview(result, revision):
    if (result.get('status') != 'PREVIEW_ONLY' or result.get('sendAllowed') is not False
            or result.get('settingsRevision') != revision):
        return False
    d, p = result['destination'], result['payload']
    if set(d) != {'guildId', 'channelId', 'userId', 'roleId'} or not all(
            _id(d[k]) for k in ('guildId', 'channelId')):
        return False
    if any(d[k] is not None and not _id(d[k]) for k in ('userId', 'roleId')) or d['roleId'] == d['guildId']:
        return False
    users = [] if d['userId'] is None else [d['userId']]
    roles = [] if d['roleId'] is None else [d['roleId']]
    mentions = ' '.join(['<@'+v+'>' for v in users] + ['<@&'+v+'>' for v in roles])
    prefix = (mentions+' ' if mentions else '') + '[TEST] '
    return (set(p) == {'content', 'allowed_mentions'}
            and p['allowed_mentions'] == {'parse': [], 'users': users, 'roles': roles, 'replied_user': False}
            and type(p['content']) is str and p['content'].startswith(prefix)
            and re.fullmatch(r'(?=[A-Za-z -]{1,80} - fictional notification preview\.$)[A-Za-z]+(?:[ -][A-Za-z]+)* - fictional notification preview\.', p['content'][len(prefix):]) is not None)


async def deliver_test(*, enabled=False, context, tool, event, request_key, ports):
    """One attempt, exact test claim, independent receipt; never resend unknown.

    The trusted host must bind request_key to an authorized test request and
    supply an atomic durable TEST-only claim, current authority/destination,
    existing transport and independently observed receipt/completion ports.
    No claim or delivery occurs until explicitly enabled by a commissioned host.
    """
    denied = {'status': 'UNAVAILABLE'}
    inspect = {'status': 'INSPECTION_REQUIRED'}
    if enabled is not True or not all(_ref(v) for v in (tool, event, request_key)):
        return denied
    claim_attempted = False
    try:
        snapshot = await ports.read_settings(context, tool, event)
        revision = snapshot.get('revision')
        if not _ref(revision) or snapshot.get('mode') not in ('test', 'normal'):
            return denied
        result = await ports.resolve_preview({'snapshot': snapshot, 'tool': tool,
                                             'event': event, 'expectedRevision': revision})
        if snapshot['mode'] == 'normal':
            if (result.get('status') == 'NORMAL_OWNER_PATH_REQUIRED'
                    and result.get('sendAllowed') is False and result.get('settingsRevision') == revision):
                return {'status': 'NORMAL_OWNER_PATH_REQUIRED'}
            return denied
        if not _safe_preview(result, revision):
            return denied
        intent = {'kind': 'test-only', 'requestKey': request_key, 'tool': tool, 'event': event,
                  'revision': revision, 'destination': deepcopy(result['destination']),
                  'payload': deepcopy(result['payload'])}
        digest = hashlib.sha256(json.dumps(intent, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        intent['digest'] = digest
        if await ports.confirm_current(context, deepcopy(intent)) is not True:
            return denied
        if await ports.verify_destination(context, deepcopy(intent)) is not True:
            return denied
        claim_attempted = True
        claim = await ports.claim_test(context, deepcopy(intent))
        if claim.get('state') != 'claimed':
            return inspect  # includes already claimed, completed, unknown; no retry
        if claim.get('digest') != digest or not _ref(claim.get('claimRef')):
            return inspect
        intent['claimRef'] = claim['claimRef']
        if await ports.verify_destination(context, deepcopy(intent)) is not True:
            return inspect
        if await ports.confirm_current(context, deepcopy(intent)) is not True:
            return inspect
        receipt = await ports.send_test(context, deepcopy(intent))
        message_id = receipt.get('messageId')
        expected = {'claimRef': intent['claimRef'], 'digest': digest, 'messageId': message_id,
                    'guildId': intent['destination']['guildId'], 'channelId': intent['destination']['channelId']}
        if not _id(message_id) or receipt != expected:
            return inspect
        observed = await ports.read_receipt(context, deepcopy(expected))
        if observed != expected:
            return inspect
        if await ports.complete_test(context, deepcopy(expected)) is not True:
            return inspect
        return {'status': 'TEST_DELIVERED', 'messageId': message_id}
    except Exception:
        return inspect if claim_attempted else denied
