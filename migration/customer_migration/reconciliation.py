"""Offline migration review only; no database, network, or transaction execution."""
import csv
import hashlib
import io
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from preflight import amount, candidate_credit, history_preview


def identifier(value):
    if not isinstance(value, str) or not value or value != value.strip() or any(ord(c) < 32 for c in value):
        raise ValueError('invalid identifier')
    return value


def instant(value):
    if not isinstance(value, str):
        raise ValueError('timestamp required')
    dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if dt.utcoffset() is None:
        raise ValueError('timezone required')
    return dt.astimezone(timezone.utc)


def verify_csv(path, manifest, *, dataset, source, cutoff, now, required_headers, max_age_hours=6):
    """Verify exact bytes, provenance and declared independent source count. No claim of SQL snapshot isolation."""
    if type(max_age_hours) is not int or max_age_hours <= 0:
        raise ValueError('invalid freshness policy')
    if manifest.get('dataset') != dataset or manifest.get('source') != source:
        raise ValueError('source mismatch')
    if instant(manifest['cutoff']) != instant(cutoff):
        raise ValueError('cutoff mismatch')
    exported = instant(manifest['exported_at'])
    observed = instant(now)
    if not instant(cutoff) <= exported <= observed or observed - exported > timedelta(hours=max_age_hours):
        raise ValueError('stale or future export')
    raw = Path(path).read_bytes()
    if hashlib.sha256(raw).hexdigest() != manifest.get('sha256'):
        raise ValueError('hash mismatch')
    reader = csv.DictReader(io.StringIO(raw.decode('utf-8-sig'), newline=''), strict=True)
    headers = reader.fieldnames or []
    if len(headers) != len(set(headers)) or not set(required_headers) <= set(headers):
        raise ValueError('missing or duplicate headers')
    rows = list(reader)
    if any(None in row or None in row.values() for row in rows):
        raise ValueError('malformed row')
    for field in ('row_count', 'source_count'):
        if type(manifest.get(field)) is not int or manifest[field] != len(rows):
            raise ValueError('count mismatch')
    return rows


def identity_reviews(rows, mappings, destination, *, complete):
    """Destination rows contain verified UUID and optional observed RMS ID; never auto-link contact matches."""
    ids = [identifier(r['rms_id']) for r in rows]
    counts = Counter(ids)
    by_uuid = {}
    by_rms = {}
    for d in destination:
        uid = identifier(d['uuid'])
        if uid in by_uuid:
            raise ValueError('duplicate destination UUID')
        by_uuid[uid] = d
        if d.get('rms_id') is not None:
            by_rms.setdefault(identifier(d['rms_id']), []).append(uid)
    for key in mappings:
        identifier(key)
    targets = Counter(identifier(v) for v in mappings.values())
    result = []
    for r, rid in zip(rows, ids):
        uid = mappings.get(rid)
        observed = by_rms.get(rid, [])
        if counts[rid] != 1 or len(observed) > 1 or (uid and targets[uid] != 1):
            state = 'REVIEW_CONFLICT'
        elif complete is not True:
            state = 'BLOCK_INCOMPLETE'
        elif uid:
            state = 'VERIFIED_MAPPING' if uid in by_uuid and observed == [uid] else 'REVIEW_MAPPING_READBACK'
        elif observed:
            state = 'REVIEW_EXISTING_RMS_ID'
        else:
            # Contact matching belongs to complete authorized provider observations.
            state = 'REVIEW_UNMAPPED'
        result.append({'rms_id': rid, 'status': state})
    return result


def liability_review(expected, evidence, *, source_key, target_id):
    """Read-only receipt reconciliation; absence of receipt is not proof of absence of effect."""
    expected = amount(expected)
    identifier(source_key)
    identifier(target_id)
    if expected < 0:
        raise ValueError('negative liability')
    if not evidence or evidence.get('source_key') != source_key or evidence.get('target_id') != target_id:
        return 'BLOCK_UNVERIFIED', None
    if evidence.get('unknown_effect') is not False or evidence.get('complete') is not True:
        return 'BLOCK_UNKNOWN_OR_INCOMPLETE', None
    receipts = evidence.get('receipts')
    if not isinstance(receipts, list):
        return 'BLOCK_UNVERIFIED', None
    seen = set()
    prior = amount('0')
    for receipt in receipts:
        key = identifier(receipt['receipt_id'])
        if key in seen or receipt.get('source_key') != source_key or receipt.get('target_id') != target_id or receipt.get('verified') is not True:
            return 'BLOCK_RECEIPT_CONFLICT', None
        seen.add(key)
        prior += amount(receipt['signed_migration_amount'])
    if prior < 0:
        return 'BLOCK_RECEIPT_CONFLICT', None
    difference = expected - prior
    if difference == 0:
        return 'RECONCILED', difference
    return ('REVIEW_NEW_LIABILITY' if not receipts else 'REVIEW_CHANGED_LIABILITY'), difference


def voucher_number(value):
    """Historical numbering convention; candidate only, no provider eligibility implied."""
    value = identifier(value)
    candidate = value if 'KCII' in value.upper() else re.sub(r'[^0-9]', '', value)
    if not candidate:
        raise ValueError('empty normalized voucher')
    return candidate.ljust(8, '0')


def voucher_reviews(rows):
    ids = [identifier(r['voucher_id']) for r in rows]
    numbers = [voucher_number(r['number']) for r in rows]
    id_count = Counter(ids)
    number_count = Counter(n.casefold() for n in numbers)
    result = []
    for r, vid, number in zip(rows, ids, numbers):
        balance = amount(r['balance'])
        if id_count[vid] > 1 or number_count[number.casefold()] > 1:
            status = 'REVIEW_COLLISION'
        elif balance < 0:
            status = 'REVIEW_NEGATIVE_BALANCE'
        elif balance == 0:
            status = 'NO_POSITIVE_LIABILITY'
        else:
            status = 'REVIEW_EXPIRY_AND_PRIOR_EFFECT'
        result.append({'voucher_id': vid, 'candidate_number': number, 'expiration': r.get('expiration'), 'status': status})
    return result


def rewards_preview(rolling, tiers, *, special=None, excluded=False, override=None, legacy=None, history_complete=False, fallback_approved=False, legacy_spend=None):
    """Explicit observed configuration only; preserves source precedence, flags unknown history."""
    total = amount(rolling)
    def percent(v):
        if type(v) is not int or not 0 <= v <= 100:
            raise ValueError('invalid percentage')
        return v
    if type(excluded) is not bool or type(history_complete) is not bool or type(fallback_approved) is not bool:
        raise ValueError('invalid policy flags')
    table = [(amount(t), percent(p)) for t, p in tiers]
    if not table or sorted(table)[0] != (amount('0'), 0) or any(t < 0 for t, _ in table) or len({t for t, _ in table}) != len(table):
        raise ValueError('invalid tier configuration')
    for v in (special, override, legacy):
        if v is not None:
            percent(v)
    calculated = max(((t, p) for t, p in table if t <= total), default=(amount('0'), 0))[1]
    if special is not None:
        return 'SPECIAL', special
    if excluded:
        return 'EXCLUDED', 0
    if override is not None:
        return 'OVERRIDE', override
    if not history_complete:
        return 'BLOCK_INCOMPLETE_HISTORY', None
    if total == 0 and legacy is not None and fallback_approved:
        if legacy_spend is None:
            return 'BLOCK_FALLBACK_EVIDENCE', None
        if amount(legacy_spend) == 0:
            return 'LEGACY_FALLBACK_REVIEW', legacy
    return 'AUTOMATIC_PREVIEW', calculated


def history_reconciliation(rows, existing, cutoff, as_of, *, complete, overlap_verified):
    """Compare exact composite source references before totals; old short references need crosswalk."""
    if complete is not True or overlap_verified is not True:
        return 'BLOCK_INCOMPLETE_OR_OVERLAP', None
    for ref in existing:
        if not isinstance(ref, tuple) or len(ref) != 3:
            return 'BLOCK_LEGACY_KEY_CROSSWALK', None
        for part in ref:
            identifier(part)
    seen = {}
    for r in rows:
        ref = tuple(identifier(r[k]) for k in ('store', 'batch', 'transaction'))
        value = (identifier(r['customer']), r['date'], r['employee'], amount(r['gross']) - amount(r['tax']))
        if ref in seen and seen[ref] != value:
            return 'BLOCK_CONFLICTING_SOURCE', None
        seen[ref] = value
        if ref in existing and existing[ref] != value:
            return 'BLOCK_EXISTING_HISTORY_CONFLICT', None
    if set(existing) - set(seen):
        return 'REVIEW_EXISTING_OUTSIDE_SOURCE', None
    return 'REVIEW_TOTALS', history_preview(rows, cutoff, as_of)
