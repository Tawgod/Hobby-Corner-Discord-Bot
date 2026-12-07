"""Fictional-data-only migration preflight prototype; no IO or vendor calls.
Not a released migration contract or a writer. All amounts are decimal strings.
"""
from decimal import Decimal, InvalidOperation
from datetime import datetime, timedelta, timezone
import re


def amount(value):
    if not isinstance(value, str) or not re.fullmatch(r'-?\d+(\.\d{1,2})?', value):
        raise ValueError('invalid money')
    return Decimal(value).quantize(Decimal('0.01'))


def candidate_credit(balance):
    # Historical RMS policy; requires independent liability reconciliation.
    return max(-amount(balance), Decimal('0.00'))


def identity_preview(rms_id, mappings, candidates, complete):
    """Candidates are pre-observed possibilities, not verified identities."""
    if not isinstance(rms_id, str) or not rms_id or not complete:
        return 'BLOCK_INCOMPLETE'
    if rms_id in mappings:
        target = mappings[rms_id]
        if not target or list(mappings.values()).count(target) != 1:
            return 'BLOCK_MAPPING_CONFLICT'
        return 'MAPPED_READBACK_REQUIRED'
    if candidates:
        return 'REVIEW_EXISTING_CANDIDATES'
    return 'REVIEW_NEW_CUSTOMER'


def credit_preview(balance, evidence, reconciled=False):
    target = candidate_credit(balance)
    if not reconciled or evidence is None:
        return 'BLOCK_UNVERIFIED', target
    if evidence == 'UNKNOWN_EFFECT':
        return 'BLOCK_UNKNOWN_EFFECT', target
    if evidence == 'NO_PRIOR_TRANSFER':
        return ('REVIEW_TRANSFER' if target else 'NO_TRANSFER'), target
    prior = amount(evidence)
    if prior < 0:
        raise ValueError('negative prior transfer')
    if prior == target:
        return 'ALREADY_TRANSFERRED', Decimal('0.00')
    return 'REVIEW_CHANGED_LIABILITY', target - prior


def history_preview(rows, cutoff, as_of):
    """Proposed exact 90*24h UTC window, half-open RMS cutover.
    Source store/batch/transaction tuple is provisional pending RMS uniqueness proof.
    Identical duplicate rows collapse; conflicting rows block all totals.
    """
    for dt in (cutoff, as_of):
        if dt.tzinfo is None or dt.utcoffset() is None:
            raise ValueError('timezone required')
    cutoff, as_of = cutoff.astimezone(timezone.utc), as_of.astimezone(timezone.utc)
    if cutoff > as_of:
        raise ValueError('cutoff after as-of')
    lower = as_of - timedelta(days=90)
    seen = {}
    for r in rows:
        key = tuple(r.get(x) for x in ('store','batch','transaction'))
        if any(not isinstance(x,str) or not x for x in key):
            raise ValueError('incomplete transaction key')
        cid, date, employee = r['customer'], r['date'], r['employee']
        if not isinstance(cid,str) or not cid or type(employee) is not bool or date.tzinfo is None or date.utcoffset() is None:
            raise ValueError('invalid transaction observation')
        date = date.astimezone(timezone.utc)
        payload = (cid,date,employee,amount(r['gross'])-amount(r['tax']))
        if key in seen and seen[key] != payload:
            raise ValueError('conflicting transaction observation')
        seen[key] = payload
    totals = {}
    for cid,date,employee,pretax in seen.values():
        if not employee and lower <= date < cutoff:
            totals[cid] = totals.get(cid, Decimal('0.00')) + pretax
    return totals
