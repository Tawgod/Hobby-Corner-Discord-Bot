"""Loopback-only, fictional UI exercising actual Bot adapters and pinned shared JS.
No Discord connection, account write, external notification, database or credentials.
Run: python january_customer_fixture.py CUSTOMER_MJS ADMIN_MJS [--port 8765]
"""
import argparse
import asyncio
import html
import json
import subprocess
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace as NS
from urllib.parse import parse_qs, urlsplit
from january_customer_workflow import private_link_command, staff_link_preview, order_intake_preview, test_notification_preview
from january_member_review import preview_member_review, ReviewUnavailable

GUILD = '123456789012345678'
COHORT = dict(kind='fixture', migrationState='complete', evidenceId='fixture-cohort')
MEMBERS = [('Linked Member', 1, False), ('Same Name', 2, False), ('Other Member', 3, False), ('Unmatched', 4, False), ('Fixture Bot', 5, True)]
OPTIONS = {
    'private': [('linked','Existing verified link'), ('new','Verified new proposal'), ('pending-registration','New registration pending'), ('pending-verification','Awaiting verification'), ('conflict','Conflicting link'), ('expired','Expired proof'), ('withdrawn','Withdrawn proof')],
    'members': [('review','Review fictional guild'), ('denied','Unauthorized review')],
    'staff': [('staff','Order-bound proof'), ('staff-wrong','Wrong order')],
    'intake': [('linked','Verified link'), ('review','Pending registration'), ('unlinked','No link'), ('unavailable','Shared service unavailable')],
    'notification': [('default','Global test destination'), ('tool','Tool override'), ('event','Event override'), ('invalid','Invalid override'), ('stale','Settings withdrawn'), ('gw-update','GW update registration gap')],
}
TITLES = {'private':'Private /link-account', 'members':'Staff guild-member review', 'staff':'Staff-assisted verification', 'intake':'Order customer lookup', 'notification':'Test notification preview'}

def snow(n): return str(int(GUILD) + n)

def bridge(customer, settings, action, **kwargs):
    result = subprocess.run(['node', str(Path(__file__).with_name('january_fixture_bridge.mjs')), str(customer), str(settings)], input=json.dumps(dict(action=action, **kwargs)), text=True, capture_output=True, check=True, timeout=5)
    return json.loads(result.stdout)

async def run_scenario(customer, settings, mode, scenario):
    if mode not in OPTIONS or scenario not in dict(OPTIONS[mode]):
        raise ValueError('Unknown fixture scenario')
    async def shared(action, **kwargs):
        return await asyncio.to_thread(bridge, customer, settings, action, **kwargs)
    async def proposal(request): return await shared('link', scenario=scenario, request=request)
    if mode == 'private':
        replies = []
        async def defer(**kwargs):
            if kwargs != dict(ephemeral=True, thinking=True): raise ValueError('Not private')
        async def send(message, *, ephemeral):
            if ephemeral is not True: raise ValueError('Not private')
            replies.append(message)
        user = snow(1 if scenario == 'linked' else 2)
        interaction = NS(guild_id=int(GUILD), id=int(snow(10)), user=NS(id=int(user),bot=False), response=NS(defer=defer),followup=NS(send=send))
        async def admit(actual, identity):
            if actual is not interaction or identity != dict(guildId=GUILD,discordUserId=user,interactionRef=snow(10)): return {}
            if scenario.startswith('pending-'): return {'state':scenario}
            return {'state':'proof-ready','context':'fixture','proofRef':'fixture-proof'}
        await private_link_command(interaction,guild_id=GUILD,admit_self=admit,link_proposal=proposal)
        return {'private_reply':replies[0], 'applied':False}
    if mode == 'members':
        guild = NS(id=int(GUILD))
        async def authorize(*args): return scenario != 'denied'
        async def enumerate_complete(g):
            for name,n,bot in MEMBERS: yield NS(id=int(snow(n)),guild=g,name=name,display_name=name,global_name=None,bot=bot)
        async def preview(context,guild_id,rows): return await shared('members',rows=rows)
        try:
            result = await preview_member_review(context='fixture',guild=guild,configured_guild_id=GUILD,authorize=authorize,enumerate_complete=enumerate_complete,shared_preview=preview,expected_cohort=COHORT)
        except ReviewUnavailable: return {'state':'unavailable','applied':False}
        names = {snow(n):name for name,n,bot in MEMBERS if not bot}
        return {'rows':[dict(member=names[r['discordUserId']],state=r['state'],customerIds=r['customerIds']) for r in result['rows']],'applied':False}
    if mode == 'staff':
        return await staff_link_preview(context='fixture',proof_ref='fixture-proof',order_id='0008' if scenario=='staff-wrong' else '0007',link_proposal=proposal)
    if mode == 'intake':
        async def lookup(request): return await shared('intake',scenario=scenario,request=request)
        return await order_intake_preview(context='fixture',interaction_ref='fixture-interaction',order_ref='0007',lookup=lookup)
    recipient = await shared('recipient')
    if recipient.get('state')!='verified-preview' or recipient.get('sendAllowed') is not False: return {'status':'UNAVAILABLE','sendAllowed':False}
    dest = dict(guildId=GUILD,channelId=snow(20),userId=None,roleId=None)
    tool_dest = dict(dest,channelId=snow(21),userId=snow(22))
    event_dest = dict(dest,channelId=snow(23),roleId=snow(24))
    settings_fixture = dict(revision='fixture-r1',mode='test',testDefaults=dest,toolOverrides={},eventOverrides={})
    if scenario == 'tool': settings_fixture['toolOverrides']['unified-orders']=tool_dest
    if scenario in ('event','invalid'): settings_fixture['eventOverrides']['special-order.ready']=event_dest if scenario=='event' else None
    async def read_settings(*args): return settings_fixture
    async def resolve(request): return await shared('settings',request=request)
    async def verify(context,tool,event,result): return result.get('destination') in (dest,tool_dest,event_dest)
    async def confirm(*args): return scenario != 'stale'
    result = await test_notification_preview(context='fixture',tool='unified-orders',event='gw-preorder.update' if scenario=='gw-update' else 'special-order.ready',read_settings=read_settings,resolve_preview=resolve,verify_destination=verify,confirm_current=confirm)
    # Never pass the normal recipient to the Settings adapter or return it to UI.
    if result.get('status')=='PREVIEW_ONLY':
        if recipient['recipient'] in json.dumps(result): raise ValueError('Normal recipient leaked')
        result['delivery']='PREVIEW ONLY — no message sent'
    return result

def page(mode=None, scenario=None, result=None):
    e=html.escape
    sections=[]
    for name,options in OPTIONS.items():
        controls=''.join(f'<option value="{e(value)}"'+(' selected' if name==mode and value==scenario else '')+f'>{e(label)}</option>' for value,label in options)
        sections.append(f'<section><h2>{e(TITLES[name])}</h2><form method="get" action="/"><input type="hidden" name="mode" value="{name}"><label for="{name}">Scenario</label><select id="{name}" name="scenario">{controls}</select><button>Run preview</button></form></section>')
    body=''.join(sections)
    if result is not None:
        if 'rows' in result:
            rows=''.join('<tr>'+''.join(f'<td>{e(str(v))}</td>' for v in (r['member'],r['state'],', '.join(r['customerIds']) or '—'))+'</tr>' for r in result['rows'])
            detail=f'<table><thead><tr><th>Fictional member</th><th>Review state</th><th>Candidate customer IDs</th></tr></thead><tbody>{rows}</tbody></table><p>Apply disabled.</p>'
        elif 'private_reply' in result: detail=f'<p>{e(result["private_reply"])}</p><p>Private response simulation only.</p>'
        else: detail=f'<pre>{e(json.dumps(result,indent=2))}</pre>'
        body=f'<section id="result" role="status"><h2>{e(TITLES[mode])} — {e(dict(OPTIONS[mode])[scenario])}</h2>{detail}</section>'+body
    return ('<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Hobby Corner Discord development fixture</title><style>body{font:16px system-ui;margin:0;background:#f2f4f5;color:#20313c}main{max-width:960px;margin:auto;padding:20px}h1{font-size:26px}section{background:white;border:1px solid #ccd4da;border-radius:10px;padding:16px;margin:12px 0}h2{font-size:18px;margin:0 0 12px}form{display:flex;gap:10px;align-items:center;flex-wrap:wrap}select,button{font:inherit;padding:9px;border:1px solid #a6b5bf;border-radius:6px}button{background:#285b66;color:white}table{border-collapse:collapse;width:100%;font-size:14px}td,th{text-align:left;padding:8px;border-bottom:1px solid #ddd;overflow-wrap:anywhere}pre{white-space:pre-wrap;overflow-wrap:anywhere}#result{border:2px solid #285b66}</style><main><h1>Hobby Corner — Discord integration rehearsal</h1><p><strong>FICTIONAL · Loopback only · No account writes or messages</strong></p><p>Shared customer matching and Settings preview. Private and staff responses are simulated; authorization and persistence are not commissioned.</p>'+body+'</main></html>').encode()

def make_server(customer, settings, port=0):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.headers.get('Host') != f'127.0.0.1:{self.server.server_port}':
                self.send_error(403); return
            p=urlsplit(self.path)
            if p.path != '/' or len(self.path)>512: self.send_error(404); return
            q=parse_qs(p.query,keep_blank_values=True)
            try:
                if not q: content=page()
                elif set(q)=={'mode','scenario'} and all(len(v)==1 for v in q.values()):
                    mode,scenario=q['mode'][0],q['scenario'][0]
                    result=asyncio.run(run_scenario(customer,settings,mode,scenario))
                    content=page(mode,scenario,result)
                else: raise ValueError('Invalid fixture request')
            except Exception: self.send_error(400,'Fixture unavailable'); return
            self.send_response(200)
            self.send_header('Content-Type','text/html; charset=utf-8')
            self.send_header('Cache-Control','no-store')
            self.send_header('Content-Security-Policy',"default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.send_header('X-Content-Type-Options','nosniff')
            self.end_headers();self.wfile.write(content)
        def log_message(self,*args): pass
    return HTTPServer(('127.0.0.1',port),Handler)

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('customer',type=Path);parser.add_argument('settings',type=Path);parser.add_argument('--port',type=int,default=8765)
    args=parser.parse_args()
    with make_server(args.customer.resolve(),args.settings.resolve(),args.port) as server:
        print(f'Fictional fixture only: http://127.0.0.1:{server.server_port}/',flush=True)
        server.serve_forever()
