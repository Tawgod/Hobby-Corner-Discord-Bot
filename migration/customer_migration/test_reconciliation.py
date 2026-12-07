import hashlib
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from reconciliation import *


class ReconciliationTests(unittest.TestCase):
    def test_manifest(self):
        raw = b'RMSCustomerID,AccountBalance\n0001,-2.00\n'
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / 'customers.csv'; p.write_bytes(raw)
            m = dict(dataset='customers', source='fictional-rms', cutoff='2027-01-06T02:00:00Z', exported_at='2027-01-06T02:01:00Z', sha256=hashlib.sha256(raw).hexdigest(), row_count=1, source_count=1)
            args = dict(dataset='customers', source='fictional-rms', cutoff=m['cutoff'], now='2027-01-06T03:00:00Z', required_headers=['RMSCustomerID','AccountBalance'])
            self.assertEqual(verify_csv(p,m,**args)[0]['RMSCustomerID'],'0001')
            for key,value in [('sha256','bad'),('row_count',2),('source_count',True),('source','other'),('exported_at','2027-01-05T00:00:00Z'),('cutoff','2027-01-06T03:00:00Z')]:
                with self.subTest(key=key), self.assertRaises(ValueError): verify_csv(p,{**m,key:value},**args)
            with self.assertRaises(ValueError): verify_csv(p,m,**{**args,'now':'2027-01-06T10:00:00Z'})
    def test_mapping_verified(self):
        self.assertEqual(identity_reviews([{'rms_id':'01'}],{'01':'A'},[{'uuid':'A','rms_id':'01'}],complete=True)[0]['status'],'VERIFIED_MAPPING')
    def test_mapping_incomplete(self):
        self.assertEqual(identity_reviews([{'rms_id':'01'}],{'01':'A'},[{'uuid':'A','rms_id':'01'}],complete=False)[0]['status'],'BLOCK_INCOMPLETE')
    def test_truthy_mapping_not_complete(self):
        self.assertEqual(identity_reviews([{'rms_id':'01'}],{},[],complete='true')[0]['status'],'BLOCK_INCOMPLETE')
    def test_mapping_conflict(self):
        self.assertEqual(identity_reviews([{'rms_id':'01'}],{'01':'A','02':'A'},[{'uuid':'A','rms_id':'01'}],complete=True)[0]['status'],'REVIEW_CONFLICT')
    def test_missing_readback(self):
        self.assertEqual(identity_reviews([{'rms_id':'01'}],{'01':'A'},[{'uuid':'A','rms_id':'02'}],complete=True)[0]['status'],'REVIEW_MAPPING_READBACK')
    def test_unmapped_existing(self):
        self.assertEqual(identity_reviews([{'rms_id':'01'}],{},[{'uuid':'A','rms_id':'01'}],complete=True)[0]['status'],'REVIEW_EXISTING_RMS_ID')
    def test_duplicate_source_id(self):
        self.assertTrue(all(r['status']=='REVIEW_CONFLICT' for r in identity_reviews([{'rms_id':'01'}]*2,{},[],complete=True)))
    def evidence(self, receipts):
        return dict(source_key='R1',target_id='L1',unknown_effect=False,complete=True,receipts=receipts)
    def receipt(self, value='5.00'):
        return dict(receipt_id='receipt-1',source_key='R1',target_id='L1',verified=True,signed_migration_amount=value)
    def review(self, evidence, expected='5.00'):
        return liability_review(expected,evidence,source_key='R1',target_id='L1')
    def test_exact_receipt(self): self.assertEqual(self.review(self.evidence([self.receipt()]))[0],'RECONCILED')
    def test_changed_liability(self): self.assertEqual(self.review(self.evidence([self.receipt()]),'3.00'),('REVIEW_CHANGED_LIABILITY',amount('-2.00')))
    def test_new_liability(self): self.assertEqual(self.review(self.evidence([]))[0],'REVIEW_NEW_LIABILITY')
    def test_unknown_effect(self): self.assertEqual(self.review({**self.evidence([]),'unknown_effect':True})[0],'BLOCK_UNKNOWN_OR_INCOMPLETE')
    def test_wrong_target(self): self.assertEqual(self.review({**self.evidence([]),'target_id':'L2'})[0],'BLOCK_UNVERIFIED')
    def test_duplicate_receipt(self): self.assertEqual(self.review(self.evidence([self.receipt()]*2))[0],'BLOCK_RECEIPT_CONFLICT')
    def test_unverified_receipt(self): self.assertEqual(self.review(self.evidence([{**self.receipt(),'verified':False}]))[0],'BLOCK_RECEIPT_CONFLICT')
    def test_voucher_number(self):
        self.assertEqual(voucher_number('001-2'),'00120000'); self.assertEqual(voucher_number('KCII-123'),'KCII-123')
        with self.assertRaises(ValueError): voucher_number(123)
    def test_voucher_collision(self):
        rows=[dict(voucher_id='A',number='123',balance='5.00'),dict(voucher_id='B',number='1230',balance='0')]
        self.assertTrue(all(r['status']=='REVIEW_COLLISION' for r in voucher_reviews(rows)))
    def test_voucher_expiry(self):
        r=voucher_reviews([dict(voucher_id='A',number='001',balance='1',expiration='2027-01-06')])[0]
        self.assertEqual((r['status'],r['expiration']),('REVIEW_EXPIRY_AND_PRIOR_EFFECT','2027-01-06'))
    def test_rewards_boundaries(self):
        tiers=[('0',0),('125',5),('250',7),('500',9),('800',12)]
        for v,p in [('124.99',0),('125',5),('250',7),('500',9),('800',12),('-1',0)]:
            self.assertEqual(rewards_preview(v,tiers,history_complete=True),('AUTOMATIC_PREVIEW',p))
    def test_special_precedence(self): self.assertEqual(rewards_preview('800',[('0',0)],special=20,excluded=True,override=7),('SPECIAL',20))
    def test_exclusion_precedence(self): self.assertEqual(rewards_preview('800',[('0',0)],excluded=True,override=7),('EXCLUDED',0))
    def test_override(self): self.assertEqual(rewards_preview('0',[('0',0)],override=5),('OVERRIDE',5))
    def test_incomplete_history(self): self.assertEqual(rewards_preview('0',[('0',0)],legacy=5),('BLOCK_INCOMPLETE_HISTORY',None))
    def test_fallback_explicit(self): self.assertEqual(rewards_preview('0',[('0',0)],legacy=5,history_complete=True,fallback_approved=True,legacy_spend='0'),('LEGACY_FALLBACK_REVIEW',5))
    def test_fallback_not_offset_sales(self):
        self.assertEqual(rewards_preview('0',[('0',0)],legacy=5,history_complete=True,fallback_approved=True,legacy_spend='5'),('AUTOMATIC_PREVIEW',0))
    def test_fallback_needs_evidence(self):
        self.assertEqual(rewards_preview('0',[('0',0)],legacy=5,history_complete=True,fallback_approved=True),('BLOCK_FALLBACK_EVIDENCE',None))
    def test_invalid_policy(self):
        with self.assertRaises(ValueError): rewards_preview('0',[('0',0),('0',5)],history_complete=True)
    def sale(self): return dict(store='1',batch='2',transaction='3',customer='0001',date=datetime(2027,1,5,tzinfo=timezone.utc),employee=False,gross='6',tax='1')
    def hist(self, rows, existing, **kwargs):
        now=datetime(2027,1,6,tzinfo=timezone.utc)
        return history_reconciliation(rows,existing,now,now,complete=True,overlap_verified=kwargs.get('overlap',True))
    def test_history_overlap(self): self.assertEqual(self.hist([self.sale()],{},overlap=False)[0],'BLOCK_INCOMPLETE_OR_OVERLAP')
    def test_legacy_key(self): self.assertEqual(self.hist([self.sale()],{'RMS:0001:3':None})[0],'BLOCK_LEGACY_KEY_CROSSWALK')
    def test_history_correction(self): self.assertEqual(self.hist([self.sale()],{('1','2','3'):('0001',self.sale()['date'],False,amount('4'))})[0],'BLOCK_EXISTING_HISTORY_CONFLICT')
    def test_history_replay(self): self.assertEqual(self.hist([self.sale()]*2,{('1','2','3'):('0001',self.sale()['date'],False,amount('5'))}),('REVIEW_TOTALS',{'0001':amount('5')}))
    def test_history_unmatched_existing(self):
        self.assertEqual(self.hist([self.sale()],{('1','2','4'):None})[0],'REVIEW_EXISTING_OUTSIDE_SOURCE')
    def test_history_conflict(self): self.assertEqual(self.hist([self.sale(),{**self.sale(),'gross':'7'}],{})[0],'BLOCK_CONFLICTING_SOURCE')

if __name__ == '__main__': unittest.main()
