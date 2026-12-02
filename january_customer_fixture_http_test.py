"""Opt-in native loopback HTTP fixture tests, no browser or production I/O."""
import argparse
import threading
import unittest
from html import unescape
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from january_customer_fixture import make_server, OPTIONS

EXPECT = {
    'private': {'linked':'review completed','new':'review completed','pending-registration':'registration requires','pending-verification':'verification is pending','conflict':'unavailable','expired':'unavailable','withdrawn':'unavailable'},
    'members': {'review':'name-review','denied':'unavailable'},
    'staff': {'staff':'proposed','staff-wrong':'review'},
    'intake': {'linked':'"customerId": "0001"','review':'"state": "review"','unlinked':'"state": "unlinked"','unavailable':'"state": "unavailable"'},
    'notification': {'default':'123456789012345698','tool':'123456789012345699','event':'123456789012345701','invalid':'UNAVAILABLE','stale':'UNAVAILABLE','gw-update':'UNAVAILABLE'},
}

class FixtureHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server=make_server(cls.customer,cls.settings)
        cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True);cls.thread.start()
        cls.url=f'http://127.0.0.1:{cls.server.server_port}/'

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown();cls.server.server_close();cls.thread.join(timeout=3)

    def get(self,path=''):
        with urlopen(self.url+path,timeout=5) as response:
            self.assertEqual(response.status,200)
            self.assertEqual(response.headers['Cache-Control'],'no-store')
            self.assertIn("default-src 'none'",response.headers['Content-Security-Policy'])
            return unescape(response.read().decode())

    def test_home(self):
        page=self.get();self.assertIn('FICTIONAL',page);self.assertEqual(page.count('<form method="get"'),5)

    def test_wrong_host(self):
        with self.assertRaises(HTTPError) as exc: urlopen(Request(self.url,headers={'Host':'example.invalid'}),timeout=5)
        self.assertEqual(exc.exception.code,403)

    def test_unknown_scenario(self):
        with self.assertRaises(HTTPError) as exc: self.get('?mode=private&scenario=invalid')
        self.assertEqual(exc.exception.code,400)

    def test_typed_proof_refused(self):
        with self.assertRaises(HTTPError) as exc: self.get('?mode=private&scenario=linked&proofRef=typed')
        self.assertEqual(exc.exception.code,400)

    def test_no_post(self):
        with self.assertRaises(HTTPError) as exc: urlopen(Request(self.url,data=b'{}',method='POST'),timeout=5)
        self.assertEqual(exc.exception.code,501)


def scenario_test(mode,scenario):
    def test(self):
        page=self.get(f'?mode={mode}&scenario={scenario}')
        result=page.split('id="result"',1)[1].split('</section>',1)[0]
        self.assertIn(EXPECT[mode][scenario],result)
        self.assertNotIn('fixture-proof',result);self.assertNotIn('fixture-binding',result)
        if mode=='members' and scenario=='review':
            self.assertEqual(result.count('<tr>'),5);self.assertIn('0002, 0003',result)
            self.assertIn('preserve',result);self.assertIn('unmatched',result);self.assertNotIn('Fixture Bot',result)
        if mode=='notification':
            self.assertNotIn('123456789012345679',result);self.assertIn('"sendAllowed": false',result)
        if mode=='intake': self.assertIn('"manualOrderPathAvailable": true',result)
        if mode=='private': self.assertIn('Private response simulation only',result)
    return test

for mode,opts in OPTIONS.items():
    for scenario,_ in opts: setattr(FixtureHTTP,'test_'+mode+'_'+scenario.replace('-','_'),scenario_test(mode,scenario))

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('customer',type=Path);p.add_argument('settings',type=Path);a=p.parse_args()
    FixtureHTTP.customer=a.customer.resolve();FixtureHTTP.settings=a.settings.resolve()
    unittest.main(argv=[__file__],verbosity=2)
