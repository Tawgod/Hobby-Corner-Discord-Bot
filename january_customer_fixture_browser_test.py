"""Opt-in Chromium rehearsal; uses only loopback and pinned source files."""
import argparse
import threading
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from playwright.sync_api import sync_playwright
from january_customer_fixture import make_server, OPTIONS

EXPECT = {
    'private': {'linked':'review completed','new':'review completed','pending-registration':'registration requires','pending-verification':'verification is pending','conflict':'unavailable','expired':'unavailable','withdrawn':'unavailable'},
    'members': {'review':'name-review','denied':'unavailable'},
    'staff': {'staff':'proposed','staff-wrong':'review'},
    'intake': {'linked':'"customerId": "0001"','review':'"state": "review"','unlinked':'"state": "unlinked"','unavailable':'"state": "unavailable"'},
    'notification': {'default':'123456789012345698','tool':'123456789012345699','event':'123456789012345701','invalid':'UNAVAILABLE','stale':'UNAVAILABLE','gw-update':'UNAVAILABLE'},
}

def run(customer,settings,chromium):
    with make_server(customer,settings) as server:
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        url=f'http://127.0.0.1:{server.server_port}/'
        try:
            with sync_playwright() as p:
                browser=p.chromium.launch(executable_path=chromium,headless=True)
                count=0
                for width,height in [(1280,900),(390,844)]:
                    context=browser.new_context(viewport={'width':width,'height':height})
                    requests=[];context.on('request',lambda req: requests.append(req.url))
                    page=context.new_page();page.goto(url)
                    assert 'FICTIONAL' in page.locator('main').inner_text()
                    for mode,opts in OPTIONS.items():
                        for scenario,_ in opts:
                            control=page.locator('form').filter(has=page.locator(f'#{mode}'))
                            control.locator('select').select_option(scenario)
                            control.get_by_role('button',name='Run preview').click()
                            result=page.locator('#result').inner_text()
                            assert EXPECT[mode][scenario] in result,(mode,scenario,result)
                            assert 'fixture-proof' not in result and 'fixture-binding' not in result
                            if mode=='members' and scenario=='review':
                                assert page.locator('#result tbody tr').count()==4
                                assert '0002, 0003' in result and 'preserve' in result and 'unmatched' in result
                                assert 'Fixture Bot' not in result and 'Apply disabled' in result
                            if mode=='notification':
                                assert '123456789012345679' not in result  # normal recipient
                                assert '"sendAllowed": false' in result
                            if mode=='intake': assert '"manualOrderPathAvailable": true' in result
                            if mode=='private': assert 'Private response simulation only' in result
                            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                            count+=1
                    assert all(r.startswith(url) for r in requests),requests
                    context.close();print(f'PASS {width}px: {sum(map(len,OPTIONS.values()))} scenarios; loopback only')
                browser.close()
            for req,status in [(Request(url,headers={'Host':'example.invalid'}),403),(Request(url+'?mode=private&scenario=invalid'),400),(Request(url+'?mode=private&scenario=linked&proofRef=typed'),400),(Request(url,data=b'{}',method='POST'),501)]:
                try: urlopen(req,timeout=3)
                except HTTPError as exc: assert exc.code==status,(exc.code,status)
                else: raise AssertionError('Unexpected acceptance')
                count+=1
            print(f'{count}/{count} browser/HTTP scenarios passed')
        finally:
            server.shutdown();thread.join(timeout=3)

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('customer',type=Path);p.add_argument('settings',type=Path);p.add_argument('--chromium',default='/usr/bin/chromium');a=p.parse_args()
    run(a.customer.resolve(),a.settings.resolve(),a.chromium)
