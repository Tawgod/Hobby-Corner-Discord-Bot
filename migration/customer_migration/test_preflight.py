import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from preflight import *

class TestPreflight(unittest.TestCase):
    def test_negative_balance(self): self.assertEqual(candidate_credit('-15.30'), Decimal('15.30'))
    def test_positive_not_credit(self): self.assertEqual(candidate_credit('15.30'), 0)
    def test_bad_amount(self):
        for x in ['NaN','1.001','', '1,000', 2.2]:
            with self.assertRaises(ValueError): candidate_credit(x)
    def test_incomplete_identity(self): self.assertEqual(identity_preview('01',{},[],False),'BLOCK_INCOMPLETE')
    def test_mapping_conflict(self): self.assertEqual(identity_preview('01',{'01':'x','02':'x'},[],True),'BLOCK_MAPPING_CONFLICT')
    def test_existing_candidate_never_auto_link(self): self.assertEqual(identity_preview('01',{},['x'],True),'REVIEW_EXISTING_CANDIDATES')
    def test_existing_mapping(self): self.assertEqual(identity_preview('01',{'01':'x'},[],True),'MAPPED_READBACK_REQUIRED')
    def test_unknown_credit(self): self.assertEqual(credit_preview('-10','UNKNOWN_EFFECT',True)[0],'BLOCK_UNKNOWN_EFFECT')
    def test_duplicate_credit(self): self.assertEqual(credit_preview('-10','10.00',True),('ALREADY_TRANSFERRED',Decimal('0.00')))
    def test_changed_credit(self): self.assertEqual(credit_preview('-12','10',True),('REVIEW_CHANGED_LIABILITY',Decimal('2.00')))
    def test_unverified_credit(self): self.assertEqual(credit_preview('-12','NO_PRIOR_TRANSFER')[0],'BLOCK_UNVERIFIED')
    def test_history(self):
        end=datetime(2027,1,6,3,tzinfo=timezone.utc)
        base=dict(store='1',batch='1',transaction='001',customer='01',date=end-timedelta(days=90),employee=False,gross='107',tax='7')
        rows=[base,dict(base),dict(base,transaction='002',date=end),dict(base,transaction='003',date=base['date']-timedelta(seconds=1)),dict(base,transaction='004',employee=True),dict(base,transaction='005',gross='-10.70',tax='-0.70')]
        self.assertEqual(history_preview(rows,end,end),{'01':Decimal('90.00')})
    def test_conflicting_history(self):
        end=datetime(2027,1,6,3,tzinfo=timezone.utc)
        row=dict(store='1',batch='1',transaction='001',customer='01',date=end-timedelta(days=1),employee=False,gross='107',tax='7')
        with self.assertRaises(ValueError): history_preview([row,dict(row,customer='02')],end,end)
    def test_incomplete_transaction(self):
        end=datetime(2027,1,6,3,tzinfo=timezone.utc)
        with self.assertRaises(ValueError): history_preview([{'store':'1','transaction':'001'}],end,end)

if __name__=='__main__': unittest.main(verbosity=2)
