"""Restricted-workstation, aggregate-only bundle review. Never writes a record."""
import argparse
from collections import Counter
from decimal import Decimal
import json
from pathlib import Path
from reconciliation import (verify_csv, identifier, instant, identity_reviews,
                            liability_review, voucher_reviews, history_reconciliation,
                            history_preview, amount, candidate_credit)

SCHEMAS = {
    'customers': ['RMSCustomerID','AccountBalance','Employee','LegacyDiscount'],
    'history': ['RMSCustomerID','StoreID','BatchNumber','TransactionNumber','SaleDate','GrossTotal','SalesTax'],
    'vouchers': ['VoucherID','VoucherNumber','Balance','ExpirationDate'],
}


def boolean(value):
    if value not in ('0','1'):
        raise ValueError('explicit RMS employee flag required')
    return value == '1'


def load_bundle(folder, *, source, cutoff, now):
    """Input contract is proposed until RMS owner verifies actual export schema."""
    folder = Path(folder)
    sets = {}
    for dataset, headers in SCHEMAS.items():
        manifest = json.loads((folder / (dataset + '.manifest.json')).read_text(encoding='utf-8'))
        sets[dataset] = verify_csv(folder / (dataset + '.csv'), manifest, dataset=dataset,
                                   source=source, cutoff=cutoff, now=now, required_headers=headers)
    return sets


def review(sets, evidence, *, source, cutoff, as_of):
    """Local aggregate only. Evidence must be independently admitted and current; booleans are not authentication."""
    customers = sets['customers']
    customer_rows = [{'rms_id': identifier(r['RMSCustomerID'])} for r in customers]
    if len({r['rms_id'] for r in customer_rows}) != len(customer_rows):
        raise ValueError('duplicate RMS customer ID')
    flags = {r['RMSCustomerID']: boolean(r['Employee']) for r in customers}
    # Do not accept a stale or different source/target receipt bundle as evidence.
    if (evidence.get('source') != source or instant(evidence['cutoff']) != instant(cutoff)
            or instant(evidence['observed_at']) != instant(as_of)):
        raise ValueError('evidence scope/time mismatch')
    # A complete evidence flag is a restricted operator assertion, not authority.
    if instant(cutoff) > instant(as_of):
        raise ValueError('as-of before cutoff')
    discounts = Counter()
    for r in customers:
        d = amount(r['LegacyDiscount'])
        if d < 0 or d > 100:
            raise ValueError('invalid legacy discount')
        discounts[str(d)] += 1
    mappings = evidence.get('mappings', {})
    destination = evidence.get('destination', [])
    mapped = identity_reviews(customer_rows, mappings, destination, complete=evidence.get('customers_complete'))
    verified = {r['rms_id'] for r in mapped if r['status'] == 'VERIFIED_MAPPING'}
    credit_states = Counter()
    known_credit_difference = Decimal('0.00')
    positive_difference = Decimal('0.00')
    negative_difference = Decimal('0.00')
    global_receipts = Counter()
    for entry in evidence.get('credit', {}).values():
        for receipt in entry.get('receipts', []):
            global_receipts[identifier(receipt['receipt_id'])] += 1
    for r in customers:
        rid = r['RMSCustomerID']
        expected = candidate_credit(r['AccountBalance'])
        if rid not in verified:
            credit_states['BLOCK_IDENTITY'] += 1
            continue
        observation = evidence.get('credit', {}).get(rid)
        if observation and any(global_receipts[receipt['receipt_id']] > 1 for receipt in observation.get('receipts', [])):
            credit_states['BLOCK_DUPLICATE_RECEIPT_ACROSS_BUNDLE'] += 1
            continue
        state, diff = liability_review(str(expected), observation,
                                       source_key=rid, target_id=mappings[rid])
        credit_states[state] += 1
        if diff is not None:
            known_credit_difference += diff
            positive_difference += max(diff, Decimal('0.00'))
            negative_difference += max(-diff, Decimal('0.00'))
    voucher_rows = [{'voucher_id': r['VoucherID'], 'number': r['VoucherNumber'],
                     'balance': r['Balance'], 'expiration': r['ExpirationDate']} for r in sets['vouchers']]
    voucher_states = Counter(r['status'] for r in voucher_reviews(voucher_rows))
    history = []
    for r in sets['history']:
        cid = identifier(r['RMSCustomerID'])
        if cid not in flags:
            raise ValueError('history customer absent from source')
        history.append(dict(store=r['StoreID'], batch=r['BatchNumber'], transaction=r['TransactionNumber'],
                            customer=cid, date=instant(r['SaleDate']), employee=flags[cid],
                            gross=r['GrossTotal'], tax=r['SalesTax']))
    # Separate source-only totals from cross-provider reconciled evidence.
    try:
        source_totals = history_preview(history, instant(cutoff), instant(as_of))
    except ValueError:
        source_totals = None
    existing = {}
    for r in evidence.get('history', []):
        ref = tuple(r['ref']) if isinstance(r['ref'], list) else r['ref']
        if ref in existing:
            raise ValueError('duplicate existing history reference')
        if type(r['employee']) is not bool:
            raise ValueError('invalid employee evidence')
        existing[ref] = (r['customer'], instant(r['date']), r['employee'], amount(r['pretax']))
    history_state, totals = history_reconciliation(history, existing, instant(cutoff), instant(as_of),
                                                   complete=evidence.get('history_complete'),
                                                   overlap_verified=evidence.get('overlap_verified'))
    # Even valid source totals cannot be used as destination tier parity without
    # admitted Lightspeed history and observed current settings.
    report = {
        'mode': 'REVIEW_ONLY', 'source': source, 'cutoff': cutoff,
        'customer_rows': len(customers), 'mapping_status': dict(Counter(r['status'] for r in mapped)),
        'candidate_store_credit': str(sum((candidate_credit(r['AccountBalance']) for r in customers), Decimal('0.00'))),
        'candidate_positive_account_balance': str(sum((max(amount(r['AccountBalance']), Decimal('0.00')) for r in customers), Decimal('0.00'))),
        'legacy_discount_counts': dict(discounts), 'employee_flagged_rows': sum(flags.values()),
        'credit_status': dict(credit_states), 'partial_known_credit_difference': str(known_credit_difference),
        'partial_positive_credit_difference': str(positive_difference),
        'partial_negative_credit_difference_abs': str(negative_difference),
        'voucher_rows': len(voucher_rows), 'voucher_status': dict(voucher_states),
        'candidate_voucher_liability': str(sum((max(amount(r['balance']),Decimal('0.00')) for r in voucher_rows), Decimal('0.00'))),
        'history_rows': len(history), 'history_status': history_state,
        'source_only_pretax_under_proposed_rules': None if source_totals is None else str(sum(source_totals.values(), Decimal('0.00'))),
        'source_eligible_pretax': None if totals is None else str(sum(totals.values(), Decimal('0.00'))),
        'rewards_status': 'BLOCK_ACTUAL_PROVIDER_AND_POLICY_PARITY',
        'apply_allowed': False,
    }
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('folder', help='Restricted local bundle directory')
    p.add_argument('--source', required=True)
    p.add_argument('--cutoff', required=True)
    p.add_argument('--as-of', required=True)
    p.add_argument('--source-only', action='store_true', help='Review verified RMS files without destination evidence')
    a = p.parse_args()
    try:
        # Use actual local UTC time for freshness; an as-of is not a freshness override.
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc)
        if not instant(a.cutoff) <= instant(a.as_of) <= now:
            raise ValueError('invalid as-of')
        sets = load_bundle(a.folder, source=a.source, cutoff=a.cutoff, now=now.isoformat())
        if a.source_only:
            e = dict(source=a.source, cutoff=a.cutoff, observed_at=a.as_of)
        else:
            if now - instant(a.as_of) > timedelta(hours=6):
                raise ValueError('stale evidence')
            e = json.loads((Path(a.folder) / 'evidence.json').read_text(encoding='utf-8'))
        print(json.dumps(review(sets,e,source=a.source,cutoff=a.cutoff,as_of=a.as_of), indent=2))
    except (ValueError, KeyError, TypeError, OSError, ArithmeticError, UnicodeError) as exc:
        # Never echo source cells, file paths or customer records on errors.
        p.exit(2, 'STOP: invalid, incomplete or inconsistent local review input. No effects performed.\n')

if __name__ == '__main__': main()
