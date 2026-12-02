// Offline-only shared-contract rehearsal. Never import production startup.
import { readFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { pathToFileURL } from 'node:url';
const [customerPath, settingsPath] = process.argv.slice(2);
const sha = (alg, bytes) => createHash(alg).update(bytes).digest('hex');
function blob(bytes) { return sha('sha1', Buffer.concat([Buffer.from(`blob ${bytes.length}\0`), bytes])); }
const customerBytes = readFileSync(customerPath), settingsBytes = readFileSync(settingsPath);
// Preserve the historical rehearsal pin and admit the reviewed uint64 successor only.
if (!['b2bbb9fc1b7ae3c7f1de5acc4d8f00ccddb88a80','d175b58c7584c66c8b1629e2ba0da68b9d2b4902'].includes(blob(customerBytes)) &&
    !['74acba47f2ce9f2e94d56c2b2361a79cceb7f7c5fc368f8ed3e20bb741583c92','f8e78935b69efbb468adc29e2e5808e0ce812ba3e53ffae2b4b1010945f4f31f'].includes(sha('sha256', customerBytes))) throw Error('Wrong customer fixture source');
if (blob(settingsBytes) !== '0b5b80a1fe13ce0c66838d271bab61601cd946bc') throw Error('Wrong Admin resolver');
const shared = await import(pathToFileURL(customerPath).href);
const admin = await import(pathToFileURL(settingsPath).href);
const input = JSON.parse(readFileSync(0, 'utf8'));
const now = Date.parse('2026-12-02T20:00:00.000Z');
const utc = n => new Date(n).toISOString();
const guildId = '123456789012345678';
const d = n => String(123456789012345678n + BigInt(n));
const scope = {tenant:'fictional',environment:'test',location:'fixture',sourceRef:'fixture-source',revision:'1'};
const cohort = {kind:'fixture',migrationState:'complete',evidenceId:'fixture-cohort'};
const customers = [['0001','Linked Member'],['0002','Same Name'],['0003','Same Name'],['0004','Other Member']].map(([customerId,name])=>({customerId,name,origin:'fixture',verified:true}));
const snapshot = {verified:true,complete:true,scope,cohort,sourceRevision:'fixture-r1',observedAt:utc(now),customers,rmsMappings:[],staging:[{sourceRef:'fixture-registration',active:true,discordUserId:d(2)}],links:[{customerId:'0001',discordUserId:d(1),status:'verified',evidenceId:'fixture-link'}],consents:[{customerId:'0001',channel:'discord',purpose:'order-ready',status:'opt-in',evidenceId:'fixture-consent'}]};
const auth = {verified:true,binding:'fixture-binding',scope,cohort,guildId};
const fingerprint = o => sha('sha256',JSON.stringify(o));
const clock = ()=>now;
let output;
if (input.action === 'members') {
  const memberSnapshot = {verified:true,complete:true,scope,cohort,guildId,sourceRevision:'fixture-members',observedAt:utc(now),members:input.rows};
  output = shared.planJanuaryDiscordMemberScan({snapshot,memberSnapshot,scope,guildId,now});
} else if (input.action === 'link') {
  const scenario = input.scenario;
  if (!['linked','new','conflict','expired','withdrawn','staff','staff-wrong'].includes(scenario)) throw Error('Unknown scenario');
  const staff = scenario.startsWith('staff');
  const proof = {verified:true,proofRef:'fixture-proof',binding:auth.binding,scope,cohort,method:staff?'staff-order':'self',customerId:['linked','conflict'].includes(scenario)?'0001':'0002',discordUserId:scenario==='linked'?d(1):d(2),orderId:staff?'0007':null,expiresAt:utc(now+(scenario==='expired'?-1:60000)),evidenceId:'fixture-proof-evidence'};
  let reads=0;
  const propose = shared.createJanuaryDiscordLinkProposal({readCurrent:async()=>snapshot,readVerification:async()=>++reads>1&&scenario==='withdrawn'?null:proof,authorize:async q=>q.phase==='before'?auth:true,fingerprint,clock});
  output = await propose(input.request);
} else if (input.action === 'intake') {
  const scenarios = {linked:d(1),review:d(2),unlinked:d(4),unavailable:d(4)};
  if (!Object.hasOwn(scenarios,input.scenario)) throw Error('Unknown scenario');
  const lookup = shared.createJanuaryDiscordOrderCustomerLookup({readCurrent:async()=>snapshot,readInteraction:async()=>({verified:true,interactionRef:'fixture-interaction',orderRef:'0007',binding:auth.binding,scope,cohort,guildId,discordUserId:scenarios[input.scenario],bot:false,expiresAt:utc(now+60000),evidenceId:'fixture-interaction-evidence'}),authorize:async q=>q.phase==='before'?(input.scenario==='unavailable'?null:{...auth,audience:'order-intake-service'}):true,fingerprint,clock});
  output = await lookup(input.request);
} else if (input.action === 'recipient') {
  const resolve = shared.createJanuaryDiscordRecipientResolver({readCurrent:async()=>snapshot,authorize:async q=>q.phase==='before'?{...auth,audience:'notification-service'}:true,fingerprint,clock});
  output = await resolve({context:'fixture',request:{customerId:'0001',orderId:'0007',eventId:'fixture-event',purpose:'order-ready'}});
} else if (input.action === 'settings') {
  output = admin.resolveNotificationPreview(input.request);
} else throw Error('Unknown fixture action');
process.stdout.write(JSON.stringify(output));
