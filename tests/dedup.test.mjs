// Node tests for the shared algorithm. Run: node --test tests/dedup.test.mjs
// They run on the text-native part of samples/ (PDF and DOCX need the browser
// libraries and are covered by tests/browser.test.mjs).
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, mkdirSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  findDuplicates, shingleHashes, wordHashes, jaccard, minhashSignature, permSeeds, estimateJaccard,
  lshParams, UnionFind, chooseKeep, csvCell, toKeepListCsv, tokenize, DEFAULTS, sha256Hex,
} from '../src/dedup.js';
import {
  extractText, htmlToText, markdownToText, jsonToText, decodeText, extensionOf,
} from '../src/extract.js';
import { loadDocs } from '../tools/corpus.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));
const samples = path.join(here, '..', 'samples');
const truth = JSON.parse(readFileSync(path.join(samples, 'truth.json'), 'utf8'));
const NATIVE = (p) => !/\.(docx|pdf)$/i.test(p);
const overrides = Object.fromEntries(Object.entries(truth.files).map(([p, f]) => [p, { lastModified: f.mtime_ms }]));
const docs = await loadDocs(samples, { overrides, only: NATIVE });
const present = new Set(docs.map((d) => d.path));
const shaOf = Object.fromEntries(docs.map((d) => [d.path, d.sha256]));

// ---- truth, restricted to the files this test reads ------------------------
const truthDoc = Object.fromEntries([...present].map((p) => [p, truth.files[p].doc_id]));
const pk = (a, b) => (a < b ? a + '\u0000' + b : b + '\u0000' + a);
function pairsOf(groups) {
  const s = new Set();
  for (const g of groups) for (let i = 0; i < g.length; i++) for (let j = i + 1; j < g.length; j++) s.add(pk(g[i], g[j]));
  return s;
}
const truthGroups = (() => {
  const m = new Map();
  for (const [p, id] of Object.entries(truthDoc)) m.set(id, [...(m.get(id) || []), p]);
  return [...m.values()].filter((g) => g.length > 1);
})();
const truthPairs = pairsOf(truthGroups);
const sameBytes = (key) => shaOf[key.split('\u0000')[0]] === shaOf[key.split('\u0000')[1]];

function score(report, { nonIdenticalOnly = false } = {}) {
  let pred = pairsOf(report.groups.map((g) => g.members.map((m) => m.path)));
  let tru = new Set(truthPairs);
  if (nonIdenticalOnly) {
    pred = new Set([...pred].filter((k) => !sameBytes(k)));
    tru = new Set([...tru].filter((k) => !sameBytes(k)));
  }
  let tp = 0;
  for (const k of pred) if (tru.has(k)) tp++;
  const fp = pred.size - tp;
  const fn = tru.size - tp;
  return { tp, fp, fn, precision: pred.size ? tp / pred.size : 1, recall: tru.size ? tp / tru.size : 1, truePairs: tru.size, predictedPairs: pred.size };
}

const report = findDuplicates(docs);
const metrics = { corpus: {}, atDefault: {}, sweep: [], categories: {} };

test('corpus: at least 40 text-native files, truth covers every file', () => {
  assert.ok(docs.length >= 40, 'files: ' + docs.length);
  assert.equal(Object.keys(truth.files).length, docs.length + 9, 'truth lists the 9 PDF/DOCX files too');
  const kinds = new Set(truth.groups.map((g) => g.kind));
  for (const k of ['exact', 'format', 'near']) assert.ok(kinds.has(k), 'truth has kind ' + k);
  metrics.corpus = { files: Object.keys(truth.files).length, textNativeFiles: docs.length, truthGroups: truth.groups.length };
});

test('exact duplicates: groups found equal the byte-identical groups in truth', () => {
  // Truth: files with identical bytes (sha256 recorded by the generator, verified here).
  for (const p of present) assert.equal(shaOf[p], truth.files[p].sha256, 'sha256 matches generator for ' + p);
  const byHash = new Map();
  for (const p of present) byHash.set(shaOf[p], [...(byHash.get(shaOf[p]) || []), p]);
  const expected = [...byHash.values()].filter((g) => g.length > 1).map((g) => g.sort().join('|')).sort();
  // Found: split every reported group by sha256, keep the parts with 2+ files.
  const found = [];
  for (const g of report.groups) {
    const parts = new Map();
    for (const m of g.members) parts.set(m.sha256, [...(parts.get(m.sha256) || []), m.path]);
    for (const part of parts.values()) if (part.length > 1) found.push(part.sort().join('|'));
  }
  assert.deepEqual(found.sort(), expected);
  assert.equal(expected.length, 4, 'four byte-identical groups among the text-native files');
  // And no group of kind "exact" contains different bytes.
  for (const g of report.groups.filter((x) => x.kind === 'exact')) assert.equal(new Set(g.members.map((m) => m.sha256)).size, 1);
});

test('precision and recall against truth at the default threshold (0.85)', () => {
  const near = score(report, { nonIdenticalOnly: true });
  const all = score(report);
  const predictedSets = new Set(report.groups.map((g) => g.members.map((m) => m.path).sort().join('|')));
  const truthSets = truthGroups.map((g) => g.sort().join('|'));
  const groupsExact = truthSets.filter((s) => predictedSets.has(s)).length;
  metrics.atDefault = {
    threshold: DEFAULTS.threshold,
    nearAndFormatPairs: near,
    allPairs: all,
    truthGroups: truthGroups.length,
    predictedGroups: report.groups.length,
    truthGroupsRecoveredExactly: groupsExact,
  };
  console.log(`# near/format pairs: precision ${near.precision.toFixed(3)} recall ${near.recall.toFixed(3)} (tp ${near.tp}, fp ${near.fp}, fn ${near.fn})`);
  console.log(`# all pairs:         precision ${all.precision.toFixed(3)} recall ${all.recall.toFixed(3)} (tp ${all.tp}, fp ${all.fp}, fn ${all.fn})`);
  console.log(`# groups recovered exactly: ${groupsExact} of ${truthGroups.length}`);
  assert.ok(near.precision >= 0.9, 'near-duplicate precision ' + near.precision);
  assert.ok(near.recall >= 0.9, 'near-duplicate recall ' + near.recall);
  assert.equal(near.fp, 0, 'no false merges at the default threshold');
});

test('missed pairs at the default threshold are only the heavy edit', () => {
  const pred = pairsOf(report.groups.map((g) => g.members.map((m) => m.path)));
  const missed = [...truthPairs].filter((k) => !pred.has(k));
  const heavy = new Set(truth.groups.filter((g) => g.intensity === 'heavy').flatMap((g) => g.members));
  for (const k of missed) for (const p of k.split('\u0000')) assert.ok(heavy.has(p), 'unexpected miss: ' + p);
  metrics.atDefault.missedPairs = missed.map((k) => {
    const [a, b] = k.split('\u0000');
    const sa = shingleHashes(docs.find((d) => d.path === a).wordHashes, DEFAULTS.shingleSize);
    const sb = shingleHashes(docs.find((d) => d.path === b).wordHashes, DEFAULTS.shingleSize);
    const sim = Math.round(jaccard(sa, sb) * 10000) / 10000;
    console.log(`# missed at 0.85: ${a} vs ${b}, similarity ${sim}`);
    return { a, b, similarity: sim };
  });
});

test('distinct but similar documents are not merged', () => {
  const cache = new Map();
  const shingles = (p) => {
    const d = docs.find((x) => x.path === p);
    return shingleHashes(d.wordHashes, DEFAULTS.shingleSize);
  };
  const grouped = new Map();
  for (const g of report.groups) for (const m of g.members) grouped.set(m.path, g.id);
  for (const [cat, pairs] of Object.entries(truth.categories)) {
    let max = 0;
    let n = 0;
    for (const [a, b] of pairs) {
      if (!present.has(a) || !present.has(b)) continue;
      n++;
      const s = jaccard(shingles(a), shingles(b));
      if (s > max) max = s;
      assert.ok(!(grouped.has(a) && grouped.get(a) === grouped.get(b)), `${a} and ${b} must not share a group`);
      assert.ok(s < DEFAULTS.threshold, `${a} vs ${b}: ${s}`);
    }
    metrics.categories[cat] = { pairs: n, maxSimilarity: Math.round(max * 10000) / 10000 };
    console.log(`# ${cat}: ${n} pairs, highest similarity ${max.toFixed(3)}`);
  }
  void cache;
  assert.ok(Object.keys(metrics.categories).length === 3);
});

test('same file name with different content is not grouped (name is never used)', () => {
  const [a, b] = truth.categories.same_file_name_different_content[0];
  assert.equal(a.split('/').pop(), b.split('/').pop());
  const grouped = report.groups.flatMap((g) => g.members.map((m) => m.path));
  assert.ok(!grouped.includes(a) && !grouped.includes(b));
});

test('determinism: two runs give byte-identical reports, and input order does not matter', async () => {
  const a = JSON.stringify(findDuplicates(docs));
  const docs2 = await loadDocs(samples, { overrides, only: NATIVE });
  const b = JSON.stringify(findDuplicates(docs2));
  assert.equal(a, b);
  const shuffled = [...docs].sort(() => Math.random() - 0.5);
  assert.equal(JSON.stringify(findDuplicates(shuffled)), a);
  assert.equal(toKeepListCsv(report, docs), toKeepListCsv(findDuplicates(docs2), docs2));
});

test('LSH candidates give the same groups as comparing every pair', () => {
  for (const t of [0.5, 0.7, 0.85, 0.95, 1]) {
    const fast = findDuplicates(docs, { threshold: t });
    const full = findDuplicates(docs, { threshold: t, exhaustive: true });
    assert.deepEqual(fast.groups, full.groups, 'threshold ' + t);
  }
  const p = lshParams(0.85, 256);
  assert.ok(p.rows * p.bands <= 256);
  assert.ok(1 - Math.pow(1 - Math.pow(0.85, p.rows), p.bands) >= 0.995);
});

test('MinHash estimate is close to the exact Jaccard similarity', () => {
  const seeds = permSeeds(DEFAULTS.numPerm, DEFAULTS.seed);
  const withText = docs.filter((d) => d.wordHashes);
  const sets = withText.map((d) => shingleHashes(d.wordHashes, 3));
  const sigs = sets.map((s) => minhashSignature(s, seeds));
  let n = 0;
  let sum = 0;
  let max = 0;
  for (let i = 0; i < sets.length; i++) {
    for (let j = i + 1; j < sets.length; j++) {
      const exact = jaccard(sets[i], sets[j]);
      if (exact < 0.3) continue; // focus on pairs that matter
      const err = Math.abs(estimateJaccard(sigs[i], sigs[j]) - exact);
      n++;
      sum += err;
      if (err > max) max = err;
    }
  }
  assert.ok(n >= 20, 'pairs compared: ' + n);
  metrics.minhash = { pairsCompared: n, meanAbsError: Math.round((sum / n) * 10000) / 10000, maxAbsError: Math.round(max * 10000) / 10000 };
  console.log(`# MinHash vs exact on ${n} pairs with J >= 0.3: mean abs error ${(sum / n).toFixed(4)}, max ${max.toFixed(4)}`);
  assert.ok(sum / n < 0.03);
  assert.ok(max < 0.12);
});

test('threshold sweep (reported, with sanity checks)', () => {
  for (const t of [0.5, 0.6, 0.7, 0.8, 0.85, 0.9, 0.95, 1]) {
    const r = findDuplicates(docs, { threshold: t });
    const s = score(r, { nonIdenticalOnly: true });
    metrics.sweep.push({ threshold: t, precision: Math.round(s.precision * 1000) / 1000, recall: Math.round(s.recall * 1000) / 1000, groups: r.groups.length });
  }
  console.log('# sweep threshold: precision/recall ' + metrics.sweep.map((x) => `${x.threshold}: ${x.precision}/${x.recall}`).join(' | '));
  const recalls = metrics.sweep.map((x) => x.recall);
  for (let i = 1; i < recalls.length; i++) assert.ok(recalls[i] <= recalls[i - 1] + 1e-9, 'recall never rises with the threshold');
  const at1 = findDuplicates(docs, { threshold: 1 });
  for (const g of at1.groups) assert.ok(g.kind !== 'near', 'threshold 1.0 only groups identical text');
});

test('report totals are consistent', () => {
  const s = report.summary;
  assert.equal(s.files, docs.length);
  const removable = report.groups.reduce((n, g) => n + g.members.filter((m) => m.action === 'remove').length, 0);
  assert.equal(s.removableFiles, removable);
  assert.equal(report.unique.length + report.groups.reduce((n, g) => n + g.members.length, 0), docs.length);
  for (const g of report.groups) assert.equal(g.members.filter((m) => m.action === 'keep').length, 1);
  assert.equal(s.groups, s.exactGroups + s.sameTextGroups + s.nearGroups);
});

// ---- keep rules ------------------------------------------------------------
const mk = (p, size, lastModified) => ({ path: p, size, lastModified, sha256: 'x' });

test('keep rules: newest, oldest, largest, shortest, with deterministic ties', () => {
  const m = [mk('a/long-name-copy.txt', 100, 5), mk('b/x.txt', 300, 9), mk('c/y.txt', 300, 9), mk('d/z.txt', 50, 1)];
  assert.equal(chooseKeep(m, 'newest').path, 'b/x.txt'); // tie with c/y.txt: same size, same length, path order
  assert.equal(chooseKeep(m, 'oldest').path, 'd/z.txt');
  assert.equal(chooseKeep(m, 'largest').path, 'b/x.txt');
  assert.equal(chooseKeep(m, 'shortest').path, 'b/x.txt');
  assert.equal(chooseKeep([...m].reverse(), 'newest').path, 'b/x.txt', 'order of input does not matter');
  assert.throws(() => chooseKeep(m, 'bogus'));
});

test('keep override: the person can pick another file in the group', () => {
  const texts = 'alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu';
  const wh = wordHashes(texts);
  const d = [
    { path: 'old.txt', size: 10, lastModified: 1, sha256: 'h1', wordHashes: wh, textStatus: 'ok' },
    { path: 'new.txt', size: 10, lastModified: 2, sha256: 'h2', wordHashes: wh, textStatus: 'ok' },
  ];
  assert.equal(findDuplicates(d).groups[0].keep, 'new.txt');
  const r = findDuplicates(d, { keepOverrides: new Set(['old.txt']) });
  assert.equal(r.groups[0].keep, 'old.txt');
  assert.equal(r.groups[0].kind, 'same-text');
  assert.equal(r.summary.removableFiles, 1);
});

// ---- extraction ------------------------------------------------------------
test('extraction: the same words in txt, md and html tokenize identically', async () => {
  const dir = path.join(samples, 'legal');
  const read = async (n) => (await extractText(n, new Uint8Array(readFileSync(path.join(dir, n))))).text;
  const [t, m, h] = [await read('data-retention.txt'), await read('data-retention.md'), await read('data-retention.html')];
  assert.deepEqual(tokenize(m), tokenize(t));
  assert.deepEqual(tokenize(h), tokenize(t));
  assert.ok(!tokenize(h).includes('tracking'), 'script text is not indexed');
});

test('extraction: html', () => {
  const html = '<html><head><title>Hidden title</title><style>p{}</style></head><body><!-- c --><h1>Big &amp; small</h1><p>caf&#233; <b>bold</b>text&nbsp;here</p><script>var x=1</script></body></html>';
  assert.deepEqual(tokenize(htmlToText(html)), ['big', 'small', 'café', 'boldtext', 'here']);
});

test('extraction: markdown keeps link text and drops urls', () => {
  const md = '# Title\n\nSee [the **guide**](https://x.test/a?b=1) and ![logo](img.png).\n\n[ref]: https://x.test/ref\n';
  assert.deepEqual(tokenize(markdownToText(md)), ['title', 'see', 'the', 'guide', 'and', 'logo']);
});

test('extraction: json ignores formatting and reads keys and values in order', () => {
  const a = jsonToText(JSON.stringify({ q: 'How are you', n: [1, 2], ok: true, z: null }, null, 2));
  const b = jsonToText(JSON.stringify({ q: 'How are you', n: [1, 2], ok: true, z: null }));
  assert.equal(a, b);
  assert.deepEqual(tokenize(a), ['q', 'how', 'are', 'you', 'n', '1', '2', 'ok', 'true', 'z', 'null']);
  assert.equal(jsonToText('{not json'), '{not json');
});

test('extraction: encodings, case and Unicode', async () => {
  assert.equal(decodeText(new Uint8Array([0xef, 0xbb, 0xbf, 0x68, 0x69])), 'hi');
  assert.equal(decodeText(new Uint8Array([0xff, 0xfe, 0x68, 0x00, 0x69, 0x00])), 'hi');
  assert.deepEqual(tokenize('CAFÉ Café café'), ['café', 'café', 'café']);
  assert.deepEqual(tokenize('ﬁne ①'), ['fine', '1']); // NFKC: ligature and circled digit
  assert.deepEqual(tokenize('naïve—text, "quoted"'), ['naïve', 'text', 'quoted']);
});

test('extraction: status values', async () => {
  const enc = (s) => new TextEncoder().encode(s);
  assert.equal((await extractText('a.txt', enc('hello world'))).status, 'ok');
  assert.equal((await extractText('a.txt', enc(' \n\t -- '))).status, 'empty');
  assert.equal((await extractText('a.png', enc('x'))).status, 'unsupported');
  assert.equal((await extractText('a.pdf', enc('x'))).status, 'error');
  assert.equal((await extractText('a.docx', enc('x'), { mammoth: { extractRawText: async () => { throw new Error('bad zip'); } } })).status, 'error');
  assert.equal((await extractText('a.docx', enc('x'), { mammoth: { extractRawText: async () => ({ value: 'from docx' }) } })).text, 'from docx');
  assert.equal(extensionOf('dir.v2/Report.FINAL.PDF'), 'pdf');
  assert.equal(extensionOf('.hidden'), '');
});

test('files without text still match on exact bytes', () => {
  const d = [
    { path: 'a.bin', size: 3, lastModified: 1, sha256: 'same', wordHashes: null, textStatus: 'unsupported', detail: 'x' },
    { path: 'b.bin', size: 3, lastModified: 2, sha256: 'same', wordHashes: null, textStatus: 'unsupported', detail: 'x' },
    { path: 'c.bin', size: 3, lastModified: 3, sha256: 'other', wordHashes: null, textStatus: 'unsupported', detail: 'x' },
  ];
  const r = findDuplicates(d);
  assert.equal(r.groups.length, 1);
  assert.equal(r.groups[0].kind, 'exact');
  assert.equal(r.summary.filesWithoutText, 3);
});

test('input checks', () => {
  assert.throws(() => findDuplicates([mk('a', 1, 1), mk('a', 1, 1)]), /Duplicate path/);
  assert.throws(() => findDuplicates([], { threshold: 0 }), /threshold/);
  assert.throws(() => findDuplicates([], { threshold: 1.5 }), /threshold/);
  assert.equal(findDuplicates([]).groups.length, 0);
});

// ---- exports ---------------------------------------------------------------
test('csv: quoting, CRLF, and spreadsheet formula guard', () => {
  assert.equal(csvCell('plain'), 'plain');
  assert.equal(csvCell('a,b'), '"a,b"');
  assert.equal(csvCell('say "hi"'), '"say ""hi"""');
  assert.equal(csvCell('=HYPERLINK("http://x")'), '"\'=HYPERLINK(""http://x"")"');
  assert.equal(csvCell('+1'), "'+1");
  assert.equal(csvCell('-cmd'), "'-cmd");
  assert.equal(csvCell('@sum'), "'@sum");
  assert.equal(csvCell(0.5), '0.5');
  assert.equal(csvCell(null), '');
});

test('keep-list csv lists every file once, with one kept file per group', () => {
  const csv = toKeepListCsv(report, docs);
  const lines = csv.trimEnd().split('\r\n');
  assert.equal(lines.length, docs.length + 1);
  assert.ok(lines[0].startsWith('path,action,group_id'));
  const keeps = lines.slice(1).filter((l) => l.includes(',keep,')).length;
  const removes = lines.slice(1).filter((l) => l.includes(',remove,')).length;
  assert.equal(removes, report.summary.removableFiles);
  assert.equal(keeps + removes, docs.length);
});

test('union-find and sha256', async () => {
  const uf = new UnionFind(5);
  uf.union(0, 1);
  uf.union(3, 4);
  uf.union(1, 4);
  assert.equal(uf.find(0), uf.find(3));
  assert.notEqual(uf.find(0), uf.find(2));
  assert.equal(await sha256Hex(new TextEncoder().encode('abc')), 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad');
});

test.after(() => {
  const dir = path.join(here, 'results');
  mkdirSync(dir, { recursive: true });
  writeFileSync(path.join(dir, 'metrics.json'), JSON.stringify(metrics, null, 2) + '\n');
});
