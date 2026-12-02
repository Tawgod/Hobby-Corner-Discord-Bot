"""Focused native reciprocal test of the corrected Customer/Sales uint64 pin."""
import argparse
import hashlib
import json
import subprocess
import unittest
from pathlib import Path
from january_customer_workflow import snowflake

class Boundary(unittest.TestCase):
    def invoke(self, value):
        return subprocess.run(['node',str(Path(__file__).with_name('january_fixture_bridge.mjs')),str(self.customer),str(self.settings)],input=json.dumps({'action':'members','rows':[{'discordUserId':value,'bot':False,'displayName':'Fictional'}]}),text=True,capture_output=True,timeout=5)
    def test_exact_max(self):
        value='18446744073709551615'
        self.assertEqual(snowflake(value),value)
        r=self.invoke(value);self.assertEqual(r.returncode,0,r.stderr)
        result=json.loads(r.stdout);self.assertEqual(result['rows'][0]['discordUserId'],value);self.assertFalse(result['applyAllowed'])
    def check_denied(self,value):
        with self.assertRaises(ValueError): snowflake(value)
        r=self.invoke(value);self.assertNotEqual(r.returncode,0);self.assertEqual(r.stdout,'')
    def test_overflow(self): self.check_denied('18446744073709551616')
    def test_leading_zero(self): self.check_denied('000000000000000001')
    def test_oversized(self): self.check_denied('99999999999999999999')
    def test_numeric_float(self): self.check_denied(1.8446744073709552e19)

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('customer',type=Path);p.add_argument('settings',type=Path);a=p.parse_args()
    Boundary.customer=a.customer.resolve();Boundary.settings=a.settings.resolve();s=Boundary.customer.read_bytes()
    assert hashlib.sha256(s).hexdigest()=='f8e78935b69efbb468adc29e2e5808e0ce812ba3e53ffae2b4b1010945f4f31f' or hashlib.sha1(f'blob {len(s)}\0'.encode()+s).hexdigest()=='d175b58c7584c66c8b1629e2ba0da68b9d2b4902', 'Corrected shared source required'
    unittest.main(argv=[__file__],verbosity=2)
