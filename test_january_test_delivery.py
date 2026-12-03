import unittest
from copy import deepcopy
from january_test_delivery import deliver_test

G, C, U, M = (str(10000000000000000+i) for i in range(4))

class Ports:
    def __init__(self):
        self.calls = []
        self.mode = 'test'
        self.claim_state = 'claimed'
        self.current = [True, True]
        self.destination = [True, True]
        self.preview = {'status':'PREVIEW_ONLY','sendAllowed':False,'settingsRevision':'r1',
            'destination':{'guildId':G,'channelId':C,'userId':U,'roleId':None},
            'payload':{'content':f'<@{U}> [TEST] Open shift available - fictional notification preview.',
                'allowed_mentions':{'parse':[],'users':[U],'roles':[],'replied_user':False}}}
        self.fail = None
    async def read_settings(self,*a):
        self.calls.append('read'); return {'mode':self.mode,'revision':'r1'}
    async def resolve_preview(self,*a):
        self.calls.append('resolve'); return deepcopy(self.preview)
    async def confirm_current(self,*a):
        self.calls.append('current'); return self.current.pop(0)
    async def verify_destination(self,*a):
        self.calls.append('verify'); return self.destination.pop(0)
    async def claim_test(self,ctx,intent):
        self.calls.append('claim')
        if self.fail == 'claim': raise TimeoutError()
        return {'state':self.claim_state,'digest':intent['digest'],'claimRef':'claim1'}
    async def send_test(self,ctx,intent):
        self.calls.append('send')
        if self.fail == 'send': raise TimeoutError()
        return {'claimRef':intent['claimRef'],'digest':intent['digest'],'messageId':M,'guildId':G,'channelId':C}
    async def read_receipt(self,ctx,receipt):
        self.calls.append('receipt')
        return None if self.fail == 'receipt' else receipt
    async def complete_test(self,ctx,receipt):
        self.calls.append('complete'); return self.fail != 'complete'

class GateTests(unittest.IsolatedAsyncioTestCase):
    async def run_gate(self,p,enabled=True):
        return (await deliver_test(enabled=enabled,context=object(),tool='timeclock',event='timeclock.open-shift',request_key='test1',ports=p))['status']
    async def test_disabled(self):
        p=Ports(); self.assertEqual(await self.run_gate(p,False),'UNAVAILABLE'); self.assertEqual(p.calls,[])
    async def test_success(self):
        p=Ports(); self.assertEqual(await self.run_gate(p),'TEST_DELIVERED'); self.assertEqual(p.calls,['read','resolve','current','verify','claim','verify','current','send','receipt','complete'])
    async def test_normal(self):
        p=Ports(); p.mode='normal'; p.preview={'status':'NORMAL_OWNER_PATH_REQUIRED','sendAllowed':False,'settingsRevision':'r1'}
        self.assertEqual(await self.run_gate(p),'NORMAL_OWNER_PATH_REQUIRED'); self.assertEqual(p.calls,['read','resolve'])
    async def test_invalid_mode(self):
        p=Ports(); p.mode=None; self.assertEqual(await self.run_gate(p),'UNAVAILABLE'); self.assertEqual(p.calls,['read'])
    async def test_unsafe_preview(self):
        for field,value in [('content','customer phone 123'),('allowed_mentions',{'parse':['everyone']})]:
            p=Ports(); p.preview['payload'][field]=value
            self.assertEqual(await self.run_gate(p),'UNAVAILABLE'); self.assertNotIn('claim',p.calls)
    async def test_stale_revision(self):
        p=Ports(); p.preview['settingsRevision']='old'; self.assertEqual(await self.run_gate(p),'UNAVAILABLE'); self.assertNotIn('claim',p.calls)
    async def test_unknown_event(self):
        p=Ports(); p.preview={'status':'UNAVAILABLE','sendAllowed':False}; self.assertEqual(await self.run_gate(p),'UNAVAILABLE'); self.assertNotIn('claim',p.calls)
    async def test_initial_denial(self):
        for attr in ('current','destination'):
            p=Ports(); setattr(p,attr,[False]); self.assertEqual(await self.run_gate(p),'UNAVAILABLE'); self.assertNotIn('claim',p.calls)
    async def test_final_denial(self):
        for attr in ('current','destination'):
            p=Ports(); setattr(p,attr,[True,False]); self.assertEqual(await self.run_gate(p),'INSPECTION_REQUIRED'); self.assertNotIn('send',p.calls)
    async def test_duplicate_claim(self):
        p=Ports(); p.claim_state='already-claimed'; self.assertEqual(await self.run_gate(p),'INSPECTION_REQUIRED'); self.assertNotIn('send',p.calls)
    async def test_uncertain_claim(self):
        p=Ports(); p.fail='claim'; self.assertEqual(await self.run_gate(p),'INSPECTION_REQUIRED'); self.assertEqual(p.calls.count('claim'),1); self.assertNotIn('send',p.calls)
    async def test_uncertain_send(self):
        p=Ports(); p.fail='send'; self.assertEqual(await self.run_gate(p),'INSPECTION_REQUIRED'); self.assertEqual(p.calls.count('send'),1); self.assertNotIn('complete',p.calls)
    async def test_receipt_missing(self):
        p=Ports(); p.fail='receipt'; self.assertEqual(await self.run_gate(p),'INSPECTION_REQUIRED'); self.assertNotIn('complete',p.calls)
    async def test_completion_unknown(self):
        p=Ports(); p.fail='complete'; self.assertEqual(await self.run_gate(p),'INSPECTION_REQUIRED'); self.assertEqual(p.calls.count('send'),1)
