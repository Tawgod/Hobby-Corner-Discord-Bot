from pathlib import Path
from playwright.sync_api import sync_playwright
base=Path(__file__).parent
source=(base/'member-review-shell.mjs').read_text()
css=(base/'member-review-shell.css').read_text()
with sync_playwright() as p:
    browser=p.chromium.launch(executable_path='/usr/bin/chromium',headless=True,args=['--no-sandbox'])
    for width in (1280,390):
        page=browser.new_page(viewport={'width':width,'height':900})
        requests=[]; errors=[]
        page.on('request',lambda r: requests.append(r.url));page.on('pageerror',lambda e: errors.append(str(e)))
        page.set_content('<main id="host"></main>');page.add_style_tag(content=css)
        page.evaluate('''async source=>{const url=URL.createObjectURL(new Blob([source],{type:'text/javascript'})); const m=await import(url);URL.revokeObjectURL(url);window.mount=()=>m.mountDiscordMemberReview({root:document.querySelector('#host')});window.review=mount();}''',source)
        assert page.get_by_role('heading',name='Discord customer account review').is_visible()
        assert page.locator('tbody tr').count()==1 and page.get_by_text('No records loaded.').is_visible()
        assert page.locator('button:disabled').count()==5
        page.get_by_label('Search reviewed members').fill('local-only')
        page.get_by_label('Review state').select_option('name-review')
        page.get_by_label('Sort by').select_option('member-desc')
        assert page.get_by_text('Filters ready. No member scan has been retrieved.').is_visible()
        page.get_by_role('button',name='Clear filters').click()
        assert page.get_by_label('Search reviewed members').input_value()==''
        assert page.get_by_label('Review state').input_value()=='all'
        assert page.get_by_label('Sort by').input_value()=='member-asc'
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        assert page.evaluate('()=>{try{mount();return false}catch{return true}}')
        page.evaluate('review.dispose(); review.dispose();')
        assert page.locator('.hc-discord-review').count()==0
        page.evaluate('window.review=mount()')
        assert page.locator('.hc-discord-review').count()==1
        assert not [r for r in requests if r.startswith(('http:','https:'))] and not errors
        print(f'{width}px: PASS — empty, 5 disabled actions, local controls/reset, responsive, duplicate mount, disposal/remount, zero HTTP requests/errors')
        page.close()
    browser.close()
