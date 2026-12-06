// Executes frontend/app.js against a fake DOM + canned API; fails on any exception or broken flow. Not a visual test.
const fs = require('fs'), vm = require('vm'), path = require('path');
const src = fs.readFileSync(path.join(__dirname, '..', 'frontend', 'app.js'), 'utf8');
const errors = [];
process.on('unhandledRejection', e => { errors.push('unhandledRejection: ' + (e && e.stack || e)); });
class El {
  constructor(id) { this.id = id; this.children = []; this.style = {}; this._text = ''; this.className = ''; this.value = ''; this.checked = true;
    this.width = 800; this.height = 600; this.parentNode = null; this.listeners = {}; this.hiddenCalls = []; this.attrs = {};
    const self = this; this.classList = { add: c => self.hiddenCalls.push('+' + c), remove: c => self.hiddenCalls.push('-' + c), toggle: (c, f) => self.hiddenCalls.push((f ? '+' : '-') + c), contains: () => false }; }
  get firstChild() { return this.children[0] || null; }
  removeChild(c) { const i = this.children.indexOf(c); if (i >= 0) this.children.splice(i, 1); }
  appendChild(c) { c.parentNode = this; this.children.push(c); return c; }
  set textContent(v) { this._text = String(v); this.children = []; } get textContent() { return this._text; }
  addEventListener(t, f) { (this.listeners[t] = this.listeners[t] || []).push(f); }
  getBoundingClientRect() { return { width: 800, height: 600 }; }
  getContext() { return new Proxy({}, { get: (t, k) => (k === 'measureText' ? () => ({ width: 10 }) : () => {}), set: () => true }); }
  getAttribute(k) { return this.attrs[k]; } setAttribute(k, v) { this.attrs[k] = v; }
}
const els = {}; const timers = [];
els['map'] = new El('map'); els['map'].parentNode = new El('mapwrap');   // in the real page the canvas sits inside #mapwrap
const document = { getElementById: id => (els[id] = els[id] || new El(id)), createElement: t => new El(t), querySelectorAll: () => [] };
const ent = (id, dom, lat, lon, extra) => Object.assign({ entity_id: id, track_id: 'T-' + id, key: id, kind: 'VESSEL', domain: dom, status: 'CONFIRMED', lat, lon, speed_mps: 8, course_deg: 45,
  confidence: 0.9, last_ts: Date.now() / 1000, identifiers: { mmsi: '4190001' + id.slice(-2) }, sensors: ['ais-1'], classification: 'RESTRICTED', unit: dom === 'AIR' ? 'IAF' : 'NAVY' }, extra || {});
const canned = {
  'POST /api/login': { token: 'tok123', user: {} },
  'GET /api/state': { now: Date.now() / 1000, me: { user: 'cmd', roles: ['COMMANDER', 'ANALYST'], clearance: 'SECRET', units: ['JOINT'], compartments: [] },
    entities: [ent('E-01', 'SEA', 18.5, 72.5), ent('E-02', 'AIR', 19.0, 73.0), ent('E-03', 'LAND', 26.9, 75.7)],
    events: [{ event_id: 'ev1', type: 'AIS_DARK', severity: 'WARN', summary: 'silent 25s', entity_ids: ['E-01'], ts: Date.now() / 1000, details: { lat: 18.5, lon: 72.5 } }],
    zones: [{ zone_id: 'Z', name: 'Zone A', kind: 'RESTRICTED', polygon: [[18.4, 72.4], [18.4, 72.6], [18.6, 72.6], [18.6, 72.4]] }] },
  'GET /api/actions': [{ id: 'A-1', kind: 'REPORT_ESCALATE', status: 'PENDING', target: 'E-01', requester: 'x', approvals: [], justification: 'why', created: 1 }],
  'POST /api/actions': { id: 'A-2', status: 'PENDING' }, 'POST /api/logout': { ok: true },
  'POST /api/query': { ok: true, summary: '2 matching', intent: { op: 'list_entities', params: {} }, planner: 'rules', results: [ent('E-01', 'SEA', 18.5, 72.5), { event_id: 'e', type: 'AIS_DARK', severity: 'WARN', summary: 's', ts: 1, entity_ids: [] }, { group: 'SEA', count: 3 }, { ts: 1, lat: 1, lon: 2 }] },
};
const calls = [];
function fetch(url, opts) {
  const m = (opts && opts.method) || 'GET', key = m + ' ' + url.split('?')[0]; calls.push(key);
  const body = canned[key] || (url.indexOf('/api/history/') >= 0 ? [{ ts: 1, lat: 18.5, lon: 72.4 }, { ts: 2, lat: 18.5, lon: 72.5 }] : null);
  if (body === null) return Promise.resolve({ ok: false, status: 404, json: () => Promise.resolve({ error: 'nf' }) });
  return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
}
let es = null;
class EventSource { constructor(u) { this.url = u; this.l = {}; es = this; } addEventListener(t, f) { this.l[t] = f; } close() {} emit(t, d) { this.l[t]({ data: JSON.stringify(d) }); } }
const sandbox = { document, fetch, EventSource, Image: class { }, console, Math, JSON, Date, Object, Array, String, Number, encodeURIComponent, parseFloat, isNaN,
  setInterval: (f, ms) => { timers.push(f); return 1; }, setTimeout: (f, ms) => { return 1; }, addEventListener: () => {} };
sandbox.window = sandbox;
vm.createContext(sandbox);
const tick = () => new Promise(r => setImmediate(r));
(async () => {
  try {
    vm.runInContext(src, sandbox, { filename: 'app.js' });
    const $ = id => document.getElementById(id);
    $('u').value = 'cmd'; $('p').value = 'pw'; $('t').value = '123456';
    $('loginForm').onsubmit({ preventDefault() {} }); for (let i = 0; i < 6; i++) await tick();
    if (!calls.includes('POST /api/login') || !calls.includes('GET /api/state')) throw new Error('login/state flow not executed: ' + calls);
    if (!$('login').hiddenCalls.includes('+hidden')) throw new Error('login overlay not hidden');
    if (!es || !es.url.includes('token=tok123')) throw new Error('stream not opened with token');
    if (!/3 contacts/.test($('counts').textContent)) throw new Error('counts not rendered: ' + $('counts').textContent);
    if ($('alerts').children.length !== 1) throw new Error('initial alert not rendered');
    if (!/cmd/.test($('who').textContent)) throw new Error('who not rendered');
    es.emit('track', ent('E-04', 'SEA', 18.6, 72.6)); es.emit('track', ent('E-04', 'SEA', 18.61, 72.61));
    es.emit('event', { event_id: 'ev2', type: 'THREAT_SCORE_HIGH', severity: 'CRITICAL', summary: 'compound', entity_ids: ['E-04'], ts: Date.now() / 1000, details: { lat: 18.6, lon: 72.6 } });
    es.emit('event', { event_id: 'ev2', type: 'THREAT_SCORE_HIGH', severity: 'CRITICAL', summary: 'dup', entity_ids: ['E-04'], ts: Date.now() / 1000 });   // duplicate id ignored
    es.emit('action', { id: 'A-1' });
    if ($('alerts').children.length !== 2) throw new Error('alert feed wrong length ' + $('alerts').children.length);
    if ($('toast').children.length !== 1) throw new Error('critical toast missing');
    if (!/4 contacts/.test($('counts').textContent)) throw new Error('counts after stream: ' + $('counts').textContent);
    const c = $('map'), L = c.listeners;
    L.mousedown[0]({ offsetX: 400, offsetY: 300 }); L.mousemove[0]({ offsetX: 410, offsetY: 305, buttons: 1 }); L.mouseup[0]({ offsetX: 410, offsetY: 305 });
    L.wheel[0]({ preventDefault() {}, deltaY: -100 }); L.wheel[0]({ preventDefault() {}, deltaY: 100 });
    $('fit').onclick(); timers.forEach(f => f());
    $('alerts').children[0].onclick();                                      // clicking an alert selects + recentres
    for (let i = 0; i < 4; i++) await tick();
    if (!$('entityBody').children.length) throw new Error('entity panel empty after alert click');
    $('aKind').value = 'REPORT_ESCALATE'; $('aWhy').value = 'because';
    $('actionForm').onsubmit({ preventDefault() {} }); for (let i = 0; i < 4; i++) await tick();
    if (!calls.includes('POST /api/actions')) throw new Error('action request not sent');
    $('q').value = 'show all vessels'; $('askForm').onsubmit({ preventDefault() {} }); for (let i = 0; i < 4; i++) await tick();
    if ($('askOut').children.length < 4) throw new Error('query results not rendered');
    $('logout').onclick(); for (let i = 0; i < 3; i++) await tick();
    if (!calls.includes('POST /api/logout')) throw new Error('logout not sent');
  } catch (e) { errors.push(e.stack || String(e)); }
  if (errors.length) { console.error('FRONTEND SMOKE FAILED\n' + errors.join('\n')); process.exit(1); }
  console.log('FRONTEND SMOKE OK (' + calls.length + ' API calls simulated)');
})();
