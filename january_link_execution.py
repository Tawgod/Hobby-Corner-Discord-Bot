"""Alpha 2 candidate: compose canonical link proposal and shared durable writer.

No network, database, proof issuance or production command registration.
The host-owned apply port MUST atomically consume proof, check current scope,
source revision and bidirectional uniqueness, audit and return a durable receipt.
The independent inspect port reads that receipt; neither is commissioned here.
"""
from copy import deepcopy
from datetime import datetime, timezone
import re


def _ref(v):
    return type(v) is str and 0 < len(v) <= 256 and not any(ord(c) < 32 or ord(c) == 127 for c in v)


def _discord(v):
    return type(v) is str and re.fullmatch(r'[1-9][0-9]{16,19}', v) is not None and int(v) <= 18446744073709551615


def _fresh(p):
    try:
        t = datetime.fromisoformat(p['expiresAt'].replace('Z', '+00:00'))
        return t.tzinfo is not None and t > datetime.now(timezone.utc)
    except (KeyError, ValueError, TypeError, AttributeError):
        return False


async def execute_verified_link(*, enabled=False, context, proof_ref, discord_user_id,
                                method, order_id, propose, apply, inspect):
    """Trusted host only: no typed member/customer ID from a browser.

    `propose` is the existing Customer/Sales link proposal. `apply` and `inspect`
    are proposed local composition ports, not new HTTP/shared API contracts.
    No apply for preserved links; never retry an uncertain effect.
    """
    denied = {'state': 'review', 'retryAllowed': False}
    unknown = {'state': 'inspection-required', 'retryAllowed': False}
    started = False
    if (enabled is not True or not _ref(proof_ref) or not _discord(discord_user_id)
            or method not in ('self', 'staff-order')
            or (order_id is not None if method == 'self' else not _ref(order_id))):
        return denied
    try:
        p = deepcopy(await propose({'context': context, 'request': {'proofRef': proof_ref}}))
        if (type(p) is not dict or p.get('applyAllowed') is not False
                or p.get('state') not in ('preserve', 'proposed') or p.get('proofRef') != proof_ref
                or p.get('discordUserId') != discord_user_id or p.get('method') != method
                or p.get('orderId') != order_id or not _fresh(p)
                or not all(_ref(p.get(k)) for k in ('customerId', 'evidenceId', 'sourceRevision', 'observedAt'))
                or type(p.get('cohort')) is not dict or p['cohort'].get('kind') != 'store'
                or p['cohort'].get('migrationState') != 'complete' or not _ref(p['cohort'].get('evidenceId'))):
            return denied
        if p['state'] == 'preserve':
            return {'state': 'preserved', 'retryAllowed': False}
        # The preview is not authority. The durable writer must re-admit this
        # exact proof and proposal at dispatch; no client-issued approval.
        started = True
        receipt = await apply(context, deepcopy(p))
        if (type(receipt) is not dict or set(receipt) != {'state', 'receiptRef', 'proofRef', 'customerId', 'discordUserId', 'revision'}
                or receipt['state'] != 'verified' or not _ref(receipt['receiptRef'])
                or not _ref(receipt['revision']) or receipt['revision'] == p['sourceRevision']
                or any(receipt[k] != p[k] for k in ('proofRef', 'customerId', 'discordUserId'))):
            return unknown
        if await inspect(context, deepcopy(receipt)) != receipt:
            return unknown
        return {'state': 'linked', 'retryAllowed': False}
    except Exception:
        return unknown if started else denied
