import unittest
from review_bundle import review

class BundleTests(unittest.TestCase):
    def setUp(self):
        self.cutoff='2027-01-06T02:00:00Z'
        self.as_of='2027-01-06T03:00:00Z'
        self.sets={'customers':[dict(RMSCustomerID='0001',AccountBalance='-5',Employee='0',LegacyDiscount='5')],
                   'history':[dict(RMSCustomerID='0001',StoreID='1',BatchNumber='2',TransactionNumber='3',SaleDate='2027-01-05T00:00:00Z',GrossTotal='107',SalesTax='7')],
                   'vouchers':[dict(VoucherID='v1',VoucherNumber='001',Balance='3',ExpirationDate='')]}
        self.evidence=dict(source='fictional',cutoff=self.cutoff,observed_at=self.as_of,mappings={'0001':'LS1'},destination=[dict(uuid='LS1',rms_id='0001')],customers_complete=True,history_complete=True,overlap_verified=True,credit={'0001':dict(source_key='0001',target_id='LS1',complete=True,unknown_effect=False,receipts=[])})
    def run_review(self): return review(self.sets,self.evidence,source='fictional',cutoff=self.cutoff,as_of=self.as_of)
    def test_valid_preview(self):
        r=self.run_review(); self.assertFalse(r['apply_allowed']); self.assertEqual(r['mapping_status'],{'VERIFIED_MAPPING':1}); self.assertEqual(r['candidate_store_credit'],'5.00'); self.assertEqual(r['candidate_voucher_liability'],'3.00'); self.assertEqual(r['source_eligible_pretax'],'100.00'); self.assertNotIn('0001',str(r)); self.assertNotIn('LS1',str(r))
    def test_unverified_credit(self):
        self.evidence['credit']={}; self.assertEqual(self.run_review()['credit_status'],{'BLOCK_UNVERIFIED':1})
    def test_identity_gate(self):
        self.evidence['customers_complete']=False; self.assertEqual(self.run_review()['credit_status'],{'BLOCK_IDENTITY':1})
    def test_bad_time(self):
        self.evidence['observed_at']=self.cutoff
        with self.assertRaises(ValueError): self.run_review()
    def test_orphan_history(self):
        self.sets['history'][0]['RMSCustomerID']='missing'
        with self.assertRaises(ValueError): self.run_review()
    def test_no_overlap_proof(self):
        self.evidence['overlap_verified']=False; self.assertIsNone(self.run_review()['source_eligible_pretax'])
    def test_duplicate_customer(self):
        self.sets['customers']*=2
        with self.assertRaises(ValueError): self.run_review()
    def test_no_employee_inference(self):
        self.sets['customers'][0]['Employee']=''
        with self.assertRaises(ValueError): self.run_review()

if __name__=='__main__': unittest.main()
