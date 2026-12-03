// Staff-only page body for the existing Admin/Customer mount. Not an auth gate.
// Disconnected release: no data port, requests, records, write or delivery.
const STATES = Object.freeze([
  ['all','All states'],['preserve','Verified link — preserve'],
  ['name-review','Name match — review'],['link-conflict','Link conflict'],['unmatched','Unmatched']
]);
const mounted = new WeakSet();
export function mountDiscordMemberReview({root}) {
  if (!root?.ownerDocument || mounted.has(root)) throw new TypeError('Unique review root required');
  mounted.add(root);
  const doc = root.ownerDocument;
  const add = (parent, tag, text, cls) => {
    const el = doc.createElement(tag);
    if (text !== undefined) el.textContent = text;
    if (cls) el.className = cls;
    parent.append(el); return el;
  };
  const button = (parent,label,disabled=false) => {
    const el = add(parent,'button',label); el.type='button'; el.disabled=disabled; return el;
  };
  const panel = add(root,'section',undefined,'hc-discord-review');
  add(panel,'h2','Discord customer account review');
  const status=add(panel,'p','Customer and Discord member connections unavailable. No member scan has been retrieved.','hc-discord-status');
  status.setAttribute('role','status');
  add(panel,'p','Preserve verified links. Name matches require review; never link accounts solely by name. Customers initiate linking or registration privately in Discord.');
  const controls=add(panel,'div',undefined,'hc-discord-controls');
  const searchLabel=add(controls,'label','Search reviewed members');
  const search=add(searchLabel,'input');search.type='search';search.autocomplete='off';search.placeholder='Member or customer';
  const filterLabel=add(controls,'label','Review state');const filter=add(filterLabel,'select');filter.setAttribute('aria-label','Review state');
  for(const [value,label] of STATES){const option=add(filter,'option',label);option.value=value;}
  const sortLabel=add(controls,'label','Sort by');const sort=add(sortLabel,'select');sort.setAttribute('aria-label','Sort by');
  for(const [value,label] of [['member-asc','Member A–Z'],['member-desc','Member Z–A'],['state','Review state']]){const option=add(sort,'option',label);option.value=value;}
  const clear=button(controls,'Clear filters');
  const actions=add(panel,'div',undefined,'hc-discord-controls');
  for(const label of ['Scan guild members','Refresh review','Export review CSV','Verify selected account','Apply verified link']) button(actions,label,true);
  const tableWrap=add(panel,'div',undefined,'hc-discord-table');const table=add(tableWrap,'table');
  add(table,'caption','Member link review');const header=add(add(table,'thead'),'tr');
  for(const label of ['Select','Discord member','Review state','Candidate customer IDs']){const th=add(header,'th',label);th.scope='col';}
  const tbody=add(table,'tbody');const empty=add(add(tbody,'tr'),'td','No records loaded.');empty.colSpan=4;
  const detail=add(panel,'section',undefined,'hc-discord-detail');add(detail,'h3','Selected account');
  add(detail,'p','No account selected. Verification and link changes require the approved customer association service and current staff authorization.');
  const notice=add(panel,'p','Search and filters are local controls only; no records are available to filter.','hc-discord-status');notice.setAttribute('role','status');
  const update=()=>{notice.textContent='Filters ready. No member scan has been retrieved.';};
  search.addEventListener('input',update);filter.addEventListener('change',update);sort.addEventListener('change',update);
  clear.addEventListener('click',()=>{search.value='';filter.value='all';sort.value='member-asc';update();});
  let disposed=false;
  return Object.freeze({dispose(){if(disposed)return;disposed=true;search.value='';panel.remove();mounted.delete(root);}});
}
