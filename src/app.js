// app.js - the page. Reads the chosen files in this browser, runs the shared algorithm
// from dedup.js, and renders the result. Nothing is sent anywhere.
import {
  DEFAULTS, KEEP_RULES, findDuplicates, sha256Hex, wordHashes, toKeepListCsv, toReportJson,
} from './dedup.js';
import { extractText, extensionOf, libraryFor } from './extract.js';
import { loadPdfJs, loadMammoth } from './loaders.js';

const MAX_BYTES = 300 * 1024 * 1024;
const IGNORED = /^(\.|~\$|thumbs\.db$|desktop\.ini$)/i;

const $ = (id) => document.getElementById(id);
const state = {
  docs: new Map(), // path -> document for findDuplicates
  textByContent: new Map(), // sha256|ext -> extraction result, so copies are read once
  skipped: [], // files that were not read at all
  ignored: 0,
  overrides: new Set(),
  cache: new Map(),
  report: null,
  busy: false,
  settings: { threshold: DEFAULTS.threshold, keepRule: DEFAULTS.keepRule, shingleSize: DEFAULTS.shingleSize },
};

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === false || v === null || v === undefined) continue;
    if (k === 'class') el.className = v;
    else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? '' : v);
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

const fmtSize = (n) => (n < 1024 ? n + ' B' : n < 1048576 ? (n / 1024).toFixed(1) + ' KB' : (n / 1048576).toFixed(1) + ' MB');
const fmtDate = (ms) => (ms ? new Date(ms).toISOString().slice(0, 10) : 'unknown');
const fmtPct = (x) => (x * 100).toFixed(1) + '%';
const KIND_LABEL = { exact: 'Identical files', 'same-text': 'Same text, different format', near: 'Near duplicates' };

function setStatus(text) {
  $('status').textContent = text;
}

// ------------------------------------------------------------------ reading

async function readOne(file, path) {
  const bytes = new Uint8Array(await file.arrayBuffer());
  const sha256 = await sha256Hex(bytes);
  const key = sha256 + '|' + extensionOf(file.name);
  let ex = state.textByContent.get(key);
  if (!ex) {
    const libs = {};
    let libError = '';
    const lib = libraryFor(file.name);
    try {
      if (lib === 'pdf') libs.pdfjs = await loadPdfJs();
      if (lib === 'docx') libs.mammoth = await loadMammoth();
    } catch (err) {
      libError = 'reader could not be loaded (' + String(err.message || err).slice(0, 80) + ')';
    }
    const r = libError ? { status: 'error', text: '', detail: libError + '; matched on exact bytes only' } : await extractText(file.name, bytes, libs);
    ex = { wordHashes: r.status === 'ok' ? wordHashes(r.text) : null, textStatus: r.status, detail: r.detail };
    if (!libError) state.textByContent.set(key, ex); // do not remember a failed library load
  }
  state.docs.set(path, {
    path, size: file.size, lastModified: file.lastModified, sha256,
    wordHashes: ex.wordHashes, textStatus: ex.textStatus, detail: ex.detail,
  });
}

function uniquePath(path, file) {
  const prior = state.docs.get(path);
  if (!prior) return path;
  if (prior.size === file.size && prior.lastModified === file.lastModified) return null; // same file picked twice
  let n = 2;
  while (state.docs.has(`${path} [${n}]`)) n++;
  return `${path} [${n}]`;
}

async function addFiles(fileList) {
  if (state.busy) return;
  const files = [...fileList];
  if (!files.length) return;
  state.busy = true;
  $('app').setAttribute('aria-busy', 'true');
  try {
    const todo = [];
    for (const f of files) {
      if (IGNORED.test(f.name)) {
        state.ignored++;
        continue;
      }
      const path = uniquePath(f.webkitRelativePath || f.name, f);
      if (path === null) continue;
      if (f.size > MAX_BYTES) {
        state.skipped.push({ path, reason: 'larger than 300 MB, not read' });
        continue;
      }
      todo.push([f, path]);
    }
    for (let i = 0; i < todo.length; i++) {
      setStatus(`Reading file ${i + 1} of ${todo.length}: ${todo[i][1]}`);
      try {
        await readOne(todo[i][0], todo[i][1]);
      } catch (err) {
        state.skipped.push({ path: todo[i][1], reason: 'could not be read: ' + String(err.message || err).slice(0, 100) });
      }
      if (i % 5 === 4) await new Promise((r) => setTimeout(r, 0)); // keep the page responsive
    }
    recompute();
    setStatus(`Done. ${state.docs.size} files checked.`);
  } finally {
    state.busy = false;
    $('app').removeAttribute('aria-busy');
  }
}

// ---------------------------------------------------------------- computing

function recompute() {
  const docs = [...state.docs.values()];
  state.report = findDuplicates(docs, {
    threshold: state.settings.threshold,
    keepRule: state.settings.keepRule,
    shingleSize: state.settings.shingleSize,
    keepOverrides: state.overrides,
    cache: state.cache,
  });
  render();
}

// ---------------------------------------------------------------- rendering

function render() {
  const r = state.report;
  const has = !!r && r.summary.files > 0;
  $('export-csv').disabled = !has;
  $('export-json').disabled = !has;
  $('clear').disabled = !has && !state.skipped.length;
  const sum = $('summary');
  const groups = $('groups');
  sum.replaceChildren();
  groups.replaceChildren();
  if (!has) {
    sum.append(h('p', { class: 'empty' }, 'Choose a folder or some files to begin. Nothing is uploaded.'));
    renderNotes();
    return;
  }
  const s = r.summary;
  sum.append(
    h('ul', { class: 'stats' },
      stat(s.files, 'files checked'),
      stat(s.groups, s.groups === 1 ? 'duplicate group' : 'duplicate groups'),
      stat(s.removableFiles, 'files you can skip'),
      stat(fmtSize(s.reclaimableBytes), 'saved'),
    ),
    h('p', { class: 'muted' },
      `${s.exactGroups} identical, ${s.sameTextGroups} same text in another format, ${s.nearGroups} near duplicate. ` +
      `Threshold ${Math.round(r.config.threshold * 100)}% similarity. Suggested keep-file: ${r.config.keepRuleText}.`),
  );
  if (!s.groups) groups.append(h('p', { class: 'empty' }, 'No duplicates found at this threshold. Every file looks unique.'));
  for (const g of r.groups) groups.append(groupCard(g));
  renderNotes();
}

function stat(value, label) {
  return h('li', {}, h('strong', {}, value), h('span', {}, label));
}

function groupCard(g) {
  const name = 'keep-' + g.id;
  const rows = g.members.map((m) =>
    h('tr', { class: m.action === 'keep' ? 'is-keep' : '' },
      h('td', {},
        h('input', {
          type: 'radio', name, value: m.path, checked: m.action === 'keep',
          'aria-label': 'Keep ' + m.path,
          onchange: () => chooseKeep(g, m.path),
        })),
      h('td', { class: 'path' }, m.path, m.chained ? h('span', { class: 'warn' }, ' linked through another file; below the threshold on its own') : null),
      h('td', {}, fmtSize(m.size)),
      h('td', {}, fmtDate(m.lastModified)),
      h('td', {}, m.action === 'keep' ? 'kept file' : fmtPct(m.similarityToKeep)),
      h('td', {}, m.action === 'keep' ? 'Keep' : 'Skip')));
  return h('article', { class: 'group', 'data-kind': g.kind, id: g.id },
    h('header', {},
      h('h3', {}, 'Group ' + g.id),
      h('span', { class: 'badge badge-' + g.kind }, KIND_LABEL[g.kind]),
      h('span', { class: 'muted' }, `${g.members.length} files, lowest similarity to the kept file ${fmtPct(g.minSimilarity)}`)),
    h('div', { class: 'table-wrap' },
      h('table', {},
        h('thead', {}, h('tr', {},
          h('th', { scope: 'col' }, 'Keep'), h('th', { scope: 'col' }, 'File'), h('th', { scope: 'col' }, 'Size'),
          h('th', { scope: 'col' }, 'Modified'), h('th', { scope: 'col' }, 'Similarity'), h('th', { scope: 'col' }, 'Suggestion'))),
        h('tbody', {}, rows))));
}

function chooseKeep(group, path) {
  for (const m of group.members) state.overrides.delete(m.path);
  state.overrides.add(path);
  recompute();
}

function renderNotes() {
  const box = $('notes');
  box.replaceChildren();
  const items = [...(state.report ? state.report.notes : []).map((n) => [n.path, n.status + (n.detail ? ': ' + n.detail : '')]),
    ...state.skipped.map((x) => [x.path, 'skipped: ' + x.reason])];
  if (state.ignored) items.push([`${state.ignored} hidden or temporary file(s)`, 'ignored (names starting with a dot or ~$, Thumbs.db, desktop.ini)']);
  if (!items.length) return;
  box.append(h('details', {},
    h('summary', {}, `${items.length} note${items.length === 1 ? '' : 's'} about files that were not fully read`),
    h('ul', {}, items.map(([p, t]) => h('li', {}, h('span', { class: 'path' }, p), ' - ', t)))));
}

// ------------------------------------------------------------------ exports

function download(name, text, type) {
  const blob = new Blob([text], { type });
  const url = URL.createObjectURL(blob);
  const a = h('a', { href: url, download: name });
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

const currentDocs = () => [...state.docs.values()];

// ------------------------------------------------------------------- wiring

function setThreshold(value, fromUser = true) {
  const v = Math.min(1, Math.max(0.5, Number(value) || DEFAULTS.threshold));
  state.settings.threshold = Math.round(v * 100) / 100;
  $('threshold').value = String(state.settings.threshold);
  $('threshold-number').value = state.settings.threshold.toFixed(2);
  if (fromUser && state.docs.size) recompute();
}

function init() {
  $('keep-rule').replaceChildren(...Object.entries(KEEP_RULES).map(([k, v]) => h('option', { value: k, selected: k === state.settings.keepRule }, v)));
  setThreshold(state.settings.threshold, false);
  $('pick-folder').addEventListener('change', (e) => {
    addFiles(e.target.files).finally(() => (e.target.value = ''));
  });
  $('pick-files').addEventListener('change', (e) => {
    addFiles(e.target.files).finally(() => (e.target.value = ''));
  });
  $('threshold').addEventListener('input', (e) => setThreshold(e.target.value));
  $('threshold-number').addEventListener('change', (e) => setThreshold(e.target.value));
  $('keep-rule').addEventListener('change', (e) => {
    state.settings.keepRule = e.target.value;
    state.overrides.clear(); // a new rule replaces manual choices
    if (state.docs.size) recompute();
  });
  $('shingle').addEventListener('change', (e) => {
    state.settings.shingleSize = Number(e.target.value);
    if (state.docs.size) recompute();
  });
  $('export-csv').addEventListener('click', () => download('keep-list.csv', '﻿' + toKeepListCsv(state.report, currentDocs()), 'text/csv;charset=utf-8'));
  $('export-json').addEventListener('click', () => download('duplicate-report.json', toReportJson(state.report), 'application/json'));
  $('clear').addEventListener('click', () => {
    state.docs.clear();
    state.textByContent.clear();
    state.cache.clear();
    state.overrides.clear();
    state.skipped = [];
    state.ignored = 0;
    state.report = null;
    render();
    setStatus('Cleared.');
  });
  render();
  // Hooks for automated checks; they expose no file contents.
  window.dedupApp = {
    ready: true,
    getReport: () => state.report,
    getCsv: () => (state.report ? toKeepListCsv(state.report, currentDocs()) : ''),
    getStatus: () => $('status').textContent,
    isBusy: () => state.busy,
  };
}

init();
