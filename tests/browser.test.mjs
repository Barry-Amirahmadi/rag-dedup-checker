// Headless-browser test of index.html. No screenshots: every check is text or a number.
//   node tests/browser.test.mjs
// Needs a headless Chrome. Looks for CHROME_PATH, then the Playwright headless shell.
// It talks to Chrome over the DevTools protocol with Node's built-in WebSocket, so it has no dependencies.
// PDF and DOCX files are read through the real pdf.js and mammoth.js from cdnjs, so it needs internet.
import test from 'node:test';
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync, mkdirSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { startServer } from '../tools/serve.mjs';
import { findDuplicates } from '../src/dedup.js';
import { loadDocs } from '../tools/corpus.mjs';
import { LIBS } from '../src/loaders.js';

const here = path.dirname(fileURLToPath(import.meta.url));
const samples = path.join(here, '..', 'samples');
const truth = JSON.parse(readFileSync(path.join(samples, 'truth.json'), 'utf8'));
const TOTAL = Object.keys(truth.files).length; // corpus files listed in truth.json
const IN_FOLDER = TOTAL + 1; // the folder also holds truth.json itself, which the page reads like any other file

function findChrome() {
  const cands = [process.env.CHROME_PATH];
  if (process.env.LOCALAPPDATA) {
    for (const v of ['1243', '1194']) {
      cands.push(path.join(process.env.LOCALAPPDATA, 'ms-playwright', `chromium_headless_shell-${v}`, 'chrome-headless-shell-win64', 'chrome-headless-shell.exe'));
    }
  }
  return cands.find((c) => c && existsSync(c)) || null;
}

const chromePath = findChrome();
const skip = chromePath ? false : 'no headless Chrome found (set CHROME_PATH)';

// ------------------------------------------------------------- tiny CDP client
class Cdp {
  constructor(url) {
    this.ws = new WebSocket(url);
    this.id = 0;
    this.pending = new Map();
    this.handlers = [];
    this.opened = new Promise((res, rej) => {
      this.ws.onopen = res;
      this.ws.onerror = () => rej(new Error('websocket error'));
    });
    this.ws.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.id && this.pending.has(msg.id)) {
        const { res, rej } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) rej(new Error(msg.error.message));
        else res(msg.result);
      } else if (msg.method) for (const h of this.handlers) h(msg);
    };
  }
  send(method, params = {}, sessionId) {
    const id = ++this.id;
    this.ws.send(JSON.stringify({ id, method, params, sessionId }));
    return new Promise((res, rej) => this.pending.set(id, { res, rej }));
  }
  on(fn) {
    this.handlers.push(fn);
  }
  close() {
    this.ws.close();
  }
}

const S = { server: null, chrome: null, cdp: null, sid: null, tmp: null, errors: [], requests: [], failed: [], statuses: [], base: null };

async function ev(expression) {
  const r = await S.cdp.send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true }, S.sid);
  if (r.exceptionDetails) throw new Error('page eval failed: ' + (r.exceptionDetails.exception?.description || r.exceptionDetails.text));
  return r.result.value;
}

async function waitFor(fn, what, ms = 120000) {
  const t0 = Date.now();
  for (;;) {
    const v = await fn();
    if (v) return v;
    if (Date.now() - t0 > ms) throw new Error('timeout waiting for ' + what);
    await new Promise((r) => setTimeout(r, 250));
  }
}

async function launch() {
  S.server = await startServer(0);
  S.base = `http://127.0.0.1:${S.server.port}/`;
  S.tmp = mkdtempSync(path.join(os.tmpdir(), 'dedup-chrome-'));
  S.chrome = spawn(chromePath, ['--no-sandbox', '--disable-gpu', '--remote-debugging-port=0', `--user-data-dir=${S.tmp}`, '--no-first-run', 'about:blank'], { stdio: ['ignore', 'ignore', 'pipe'] });
  const wsUrl = await new Promise((resolve, reject) => {
    let buf = '';
    const t = setTimeout(() => reject(new Error('Chrome did not report a DevTools port')), 30000);
    S.chrome.stderr.on('data', (d) => {
      buf += d;
      const m = buf.match(/DevTools listening on (ws:\/\/\S+)/);
      if (m) {
        clearTimeout(t);
        resolve(m[1]);
      }
    });
    S.chrome.on('exit', (c) => reject(new Error('Chrome exited early: ' + c)));
  });
  S.cdp = new Cdp(wsUrl);
  await S.cdp.opened;
  const { targetId } = await S.cdp.send('Target.createTarget', { url: 'about:blank' });
  const { sessionId } = await S.cdp.send('Target.attachToTarget', { targetId, flatten: true });
  S.sid = sessionId;
  S.cdp.on((m) => {
    if (m.sessionId !== S.sid) return;
    const p = m.params;
    if (m.method === 'Runtime.exceptionThrown') S.errors.push('exception: ' + (p.exceptionDetails.exception?.description || p.exceptionDetails.text));
    else if (m.method === 'Runtime.consoleAPICalled' && p.type === 'error') S.errors.push('console.error: ' + p.args.map((a) => a.value ?? a.description).join(' '));
    else if (m.method === 'Log.entryAdded' && p.entry.level === 'error') S.errors.push('log: ' + p.entry.text + ' ' + (p.entry.url || ''));
    else if (m.method === 'Network.requestWillBeSent') S.requests.push({ url: p.request.url, method: p.request.method, hasBody: !!p.request.postData || !!p.request.hasPostData });
    else if (m.method === 'Network.loadingFailed') S.failed.push(p.errorText + ' ' + (p.canceled ? '(canceled)' : ''));
    else if (m.method === 'Network.responseReceived') S.statuses.push({ url: p.response.url, status: p.response.status });
  });
  for (const d of ['Page', 'Runtime', 'Log', 'Network', 'DOM']) await S.cdp.send(d + '.enable', {}, S.sid);
  await S.cdp.send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false }, S.sid);
}

async function openPage() {
  await S.cdp.send('Page.navigate', { url: S.base }, S.sid);
  await waitFor(() => ev('!!(window.dedupApp && window.dedupApp.ready)'), 'page ready', 20000);
}

async function chooseFolder() {
  const { result } = await S.cdp.send('Runtime.evaluate', { expression: 'document.querySelector("#pick-folder")' }, S.sid);
  await S.cdp.send('DOM.setFileInputFiles', { files: [samples], objectId: result.objectId }, S.sid);
  await waitFor(async () => {
    const s = JSON.parse(await ev('JSON.stringify({busy: dedupApp.isBusy(), n: dedupApp.getReport() ? dedupApp.getReport().summary.files : 0})'));
    return !s.busy && s.n > 0 ? s : null;
  }, 'files processed');
}

const noRoot = (p) => p.split('/').slice(1).join('/'); // drop the folder name that webkitRelativePath adds
const pk = (a, b) => (a < b ? a + '\u0000' + b : b + '\u0000' + a);
function pairsOf(groups) {
  const s = new Set();
  for (const g of groups) for (let i = 0; i < g.length; i++) for (let j = i + 1; j < g.length; j++) s.add(pk(g[i], g[j]));
  return s;
}

const out = { loaded: false };

test.before(async () => {
  if (skip) return;
  await launch();
  await openPage();
});

test.after(async () => {
  try { S.cdp?.close(); } catch {}
  try { S.chrome?.kill(); } catch {}
  try { S.server?.server.close(); } catch {}
  await new Promise((r) => setTimeout(r, 500));
  try { rmSync(S.tmp, { recursive: true, force: true, maxRetries: 3 }); } catch {}
  mkdirSync(path.join(here, 'results'), { recursive: true });
  writeFileSync(path.join(here, 'results', 'browser-metrics.json'), JSON.stringify(out, null, 2) + '\n');
});

test('page loads with no console errors, exceptions or failed requests', { skip }, async () => {
  assert.deepEqual(S.errors, []);
  assert.deepEqual(S.failed, []);
  const bad = S.statuses.filter((s) => s.status >= 400);
  assert.deepEqual(bad, []);
  const title = await ev('document.title');
  assert.equal(title, 'RAG Duplicate Checker');
  const text = await ev('document.body.innerText');
  assert.match(text, /Your files stay on your computer/);
  assert.match(text, /does not upload them/);
  assert.equal(await ev('document.querySelector("#pick-folder").hasAttribute("webkitdirectory")'), true);
  out.pageLoad = { consoleErrors: S.errors.length, failedRequests: S.failed.length, httpErrors: bad.length };
});

test('choosing a folder reads every file (file-picker automation worked)', { skip }, async () => {
  await chooseFolder();
  const rep = JSON.parse(await ev('JSON.stringify(dedupApp.getReport().summary)'));
  out.loaded = true;
  out.summary = rep;
  assert.equal(rep.files, IN_FOLDER, 'files read: ' + rep.files + ' of ' + IN_FOLDER);
  assert.deepEqual(S.errors, [], 'no errors while reading');
});

test('PDF and DOCX files were really read (text found, not just hashed)', { skip }, async () => {
  const rep = JSON.parse(await ev('JSON.stringify(dedupApp.getReport())'));
  const noText = rep.notes.map((n) => n.path);
  const binary = Object.keys(truth.files).filter((p) => /\.(pdf|docx)$/.test(p));
  assert.equal(binary.length, 9);
  for (const p of binary) assert.ok(!noText.some((n) => noRoot(n) === p), 'text extracted from ' + p);
  assert.equal(rep.summary.filesWithoutText, 0);
});

test('duplicate groups against truth, all 65 files including PDF and DOCX', { skip }, async () => {
  const rep = JSON.parse(await ev('JSON.stringify(dedupApp.getReport())'));
  const predicted = rep.groups.map((g) => g.members.map((m) => noRoot(m.path)));
  const truthGroups = Object.entries(Object.groupBy(Object.entries(truth.files), ([, f]) => f.doc_id)).map(([, v]) => v.map(([p]) => p)).filter((g) => g.length > 1);
  const pred = pairsOf(predicted);
  const tru = pairsOf(truthGroups);
  const sha = Object.fromEntries(Object.entries(truth.files).map(([p, f]) => [p, f.sha256]));
  const nonIdentical = (k) => sha[k.split('\u0000')[0]] !== sha[k.split('\u0000')[1]];
  const stat = (P, T) => {
    let tp = 0;
    for (const k of P) if (T.has(k)) tp++;
    return { tp, fp: P.size - tp, fn: T.size - tp, precision: P.size ? tp / P.size : 1, recall: T.size ? tp / T.size : 1 };
  };
  const all = stat(pred, tru);
  const near = stat(new Set([...pred].filter(nonIdentical)), new Set([...tru].filter(nonIdentical)));
  out.fullCorpus = { files: TOTAL, allPairs: all, nearAndFormatPairs: near };
  console.log(`# browser, all ${TOTAL} files: near/format precision ${near.precision.toFixed(3)} recall ${near.recall.toFixed(3)}; all pairs precision ${all.precision.toFixed(3)} recall ${all.recall.toFixed(3)}`);
  assert.ok(near.precision >= 0.9 && near.recall >= 0.9);
  // The four groups that contain PDF or DOCX files must be found whole.
  for (const id of ['b01', 'b02', 'b03', 'b04']) {
    const members = Object.entries(truth.files).filter(([, f]) => f.doc_id === id).map(([p]) => p).sort();
    assert.ok(predicted.some((g) => g.slice().sort().join('|') === members.join('|')), 'group ' + id + ' found: ' + members.join(', '));
  }
  assert.ok(!predicted.some((g) => g.some((p) => /supplier-questionnaire|escalation-matrix/.test(p))), 'singleton docx and pdf stay alone');
});

test('same groups as the Node run on the text-native files', { skip }, async () => {
  const rep = JSON.parse(await ev('JSON.stringify(dedupApp.getReport())'));
  const isBin = (p) => /\.(pdf|docx)$/.test(p);
  const norm = (groups) => groups.map((g) => g.filter((p) => !isBin(p)).sort().join('|')).filter((s) => s.includes('|')).sort();
  const browser = norm(rep.groups.map((g) => g.members.map((m) => noRoot(m.path))));
  const overrides = Object.fromEntries(Object.entries(truth.files).map(([p, f]) => [p, { lastModified: f.mtime_ms }]));
  const node = findDuplicates(await loadDocs(samples, { overrides, only: (p) => !isBin(p) }));
  assert.deepEqual(browser, norm(node.groups.map((g) => g.members.map((m) => m.path))));
});

test('privacy: only the page, its own scripts and the pinned libraries were requested; nothing was sent', { skip }, async () => {
  const hosts = new Set(S.requests.map((r) => new URL(r.url).host).filter(Boolean));
  const allowedLibs = new Set([LIBS.pdfjs.url, LIBS.pdfWorker.url, LIBS.mammoth.url]);
  const external = S.requests.filter((r) => /^https?:/.test(r.url) && new URL(r.url).host !== `127.0.0.1:${S.server.port}`);
  for (const r of external) assert.ok(allowedLibs.has(r.url), 'unexpected external request: ' + r.url);
  assert.ok(external.length >= 3, 'the three pinned libraries were fetched: ' + external.length);
  assert.ok(S.requests.every((r) => r.method === 'GET'), 'every request is a GET');
  assert.ok(S.requests.every((r) => !r.hasBody), 'no request carries a body');
  out.network = { hosts: [...hosts], externalRequests: external.map((r) => r.url), totalRequests: S.requests.length, nonGet: S.requests.filter((r) => r.method !== 'GET').length };
});

test('exports: CSV has one row per file; JSON report is the report', { skip }, async () => {
  const csv = await ev('dedupApp.getCsv()');
  const lines = csv.trimEnd().split('\r\n');
  assert.equal(lines.length, IN_FOLDER + 1);
  const rep = JSON.parse(await ev('JSON.stringify(dedupApp.getReport())'));
  assert.equal(lines.filter((l) => l.includes(',remove,')).length, rep.summary.removableFiles);
  assert.ok(await ev('!document.querySelector("#export-csv").disabled && !document.querySelector("#export-json").disabled'));
});

test('settings: threshold 1.00 keeps only identical text; manual keep choice is respected', { skip }, async () => {
  const before = JSON.parse(await ev('JSON.stringify(dedupApp.getReport().summary)'));
  await ev(`(() => { const t = document.querySelector('#threshold'); t.value = '1'; t.dispatchEvent(new Event('input', {bubbles: true})); })()`);
  const strict = JSON.parse(await ev('JSON.stringify(dedupApp.getReport())'));
  assert.equal(strict.config.threshold, 1);
  assert.equal(strict.summary.nearGroups, 0);
  assert.ok(strict.summary.groups < before.groups);
  await ev(`(() => { const t = document.querySelector('#threshold-number'); t.value = '0.85'; t.dispatchEvent(new Event('change', {bubbles: true})); })()`);
  const back = JSON.parse(await ev('JSON.stringify(dedupApp.getReport().summary)'));
  assert.deepEqual(back, before);
  // Pick a different file to keep in the first group.
  const first = JSON.parse(await ev('JSON.stringify(dedupApp.getReport().groups[0])'));
  const other = first.members.find((m) => m.action === 'remove').path;
  await ev(`(() => { const r = [...document.querySelectorAll('#groups article')][0].querySelector('input[value=${JSON.stringify(other)}]'); r.click(); })()`);
  const after = JSON.parse(await ev('JSON.stringify(dedupApp.getReport().groups.find(g => g.members.some(m => m.path === ' + JSON.stringify(other) + ')))'));
  assert.equal(after.keep, other);
  const csv = await ev('dedupApp.getCsv()');
  assert.ok(csv.split('\r\n').some((l) => l.startsWith(other.includes(',') ? '"' + other : other) && l.includes(',keep,')));
  // Changing the rule resets manual choices.
  await ev(`(() => { const s = document.querySelector('#keep-rule'); s.value = 'largest'; s.dispatchEvent(new Event('change', {bubbles: true})); })()`);
  assert.equal(await ev('dedupApp.getReport().config.keepRule'), 'largest');
});

test('layout: no horizontal overflow at phone and desktop width', { skip }, async () => {
  const widths = {};
  for (const [w, h, mobile] of [[375, 812, true], [1280, 900, false]]) {
    await S.cdp.send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: 1, mobile }, S.sid);
    await new Promise((r) => setTimeout(r, 300));
    const m = JSON.parse(await ev('JSON.stringify({sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth, iw: window.innerWidth, groups: document.querySelectorAll("#groups article").length})'));
    widths[w] = m;
    assert.ok(m.sw <= m.cw + 1, `width ${w}: scrollWidth ${m.sw} > clientWidth ${m.cw}`);
    assert.ok(m.groups > 0);
  }
  out.layout = widths;
  await S.cdp.send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false }, S.sid);
});

test('no console errors anywhere in the session', { skip }, async () => {
  assert.deepEqual(S.errors, []);
  assert.deepEqual(S.failed, []);
  out.consoleErrorsTotal = S.errors.length;
});

test('integrity pinning is enforced: a wrong hash is refused by the browser', { skip }, async () => {
  const before = S.errors.length;
  const rejected = await ev(`fetch(${JSON.stringify(LIBS.mammoth.url)}, {integrity: 'sha512-${'A'.repeat(86)}=='}).then(() => 'accepted', () => 'rejected')`);
  assert.equal(rejected, 'rejected');
  assert.ok(S.errors.slice(before).every((e) => /integrity/i.test(e)), 'the only new console errors are the expected integrity refusals');
});
