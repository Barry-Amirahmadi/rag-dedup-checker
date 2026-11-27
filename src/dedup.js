// dedup.js - the duplicate-finding algorithm. Pure ES module: no DOM, no Node-only
// APIs. It runs unchanged in a browser and in Node 20+ (tests).
//
// Pipeline
//   1. exact duplicates   SHA-256 of the raw bytes (computed by the caller).
//   2. text fingerprint   words -> 32-bit hashes -> word shingles -> MinHash signature.
//   3. candidate pairs    LSH banding over the signatures (avoids comparing every pair).
//   4. verification       exact Jaccard similarity of the two shingle sets; a pair
//                         counts when it reaches the threshold.
//   5. grouping           union-find over exact matches and verified pairs.
//   6. keep suggestion    one file per group by a stated rule; the user may override.
//
// The same hash functions and constants are mirrored in ragflow_dedup.py so the
// browser tool and the command-line auditor produce the same groups.

export const VERSION = '1.0.0';

export const DEFAULTS = Object.freeze({
  threshold: 0.85, // Jaccard similarity of word-shingle sets
  shingleSize: 3, // words per shingle
  numPerm: 256, // MinHash permutations
  seed: 0x5eed1234, // seed for the permutation constants
  keepRule: 'newest',
});

export const KEEP_RULES = Object.freeze({
  newest: 'newest modified date (ties: larger file, then shorter path)',
  oldest: 'oldest modified date (ties: larger file, then shorter path)',
  largest: 'largest file (ties: newer, then shorter path)',
  shortest: 'shortest path (ties: newer, then larger file)',
});

// ---------------------------------------------------------------- hashing

export async function sha256Hex(bytes) {
  const digest = await globalThis.crypto.subtle.digest('SHA-256', bytes);
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, '0')).join('');
}

/** FNV-1a over UTF-16 code units. */
export function fnv1a(str) {
  let h = 0x811c9dc5;
  for (let i = 0; i < str.length; i++) {
    h ^= str.charCodeAt(i);
    h = Math.imul(h, 0x01000193);
  }
  return h >>> 0;
}

/** Murmur3 32-bit finaliser: a fast bijective mixer. */
export function mix32(h) {
  h ^= h >>> 16;
  h = Math.imul(h, 0x85ebca6b);
  h ^= h >>> 13;
  h = Math.imul(h, 0xc2b2ae35);
  h ^= h >>> 16;
  return h >>> 0;
}

/** mulberry32 PRNG, returns unsigned 32-bit integers. */
export function mulberry32(seed) {
  let a = seed | 0;
  return function next() {
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return (t ^ (t >>> 14)) >>> 0;
  };
}

// ----------------------------------------------------------- text -> shingles

const WORD_RE = /[\p{L}\p{N}]+/gu;

/** Lower-case words of a text (Unicode letters and digits; everything else separates). */
export function tokenize(text) {
  return text.normalize('NFKC').toLowerCase().match(WORD_RE) ?? [];
}

/** 32-bit hash per word of a text. */
export function wordHashes(text) {
  const words = tokenize(text);
  const out = new Uint32Array(words.length);
  for (let i = 0; i < words.length; i++) out[i] = fnv1a(words[i]);
  return out;
}

/** Sorted, de-duplicated 32-bit hashes of every run of k consecutive words. */
export function shingleHashes(wh, k) {
  const n = wh.length;
  if (n === 0) return new Uint32Array(0);
  const kk = Math.min(k, n);
  const set = new Set();
  for (let i = 0; i + kk <= n; i++) {
    let h = 0x9747b28c;
    for (let j = 0; j < kk; j++) h = mix32((Math.imul(h, 0x01000193) ^ wh[i + j]) >>> 0);
    set.add(h);
  }
  const arr = Uint32Array.from(set);
  arr.sort();
  return arr;
}

const seedCache = new Map();
export function permSeeds(numPerm, seed) {
  const key = numPerm + ':' + seed;
  let s = seedCache.get(key);
  if (!s) {
    const next = mulberry32(seed);
    s = new Uint32Array(numPerm);
    for (let i = 0; i < numPerm; i++) s[i] = next();
    seedCache.set(key, s);
  }
  return s;
}

/** MinHash signature: for each permutation, the minimum mixed shingle hash. */
export function minhashSignature(shingles, seeds) {
  const sig = new Uint32Array(seeds.length).fill(0xffffffff);
  for (let j = 0; j < shingles.length; j++) {
    const s = shingles[j];
    for (let i = 0; i < seeds.length; i++) {
      const v = mix32(s ^ seeds[i]);
      if (v < sig[i]) sig[i] = v;
    }
  }
  return sig;
}

/** Fraction of equal signature positions: an unbiased estimate of Jaccard. */
export function estimateJaccard(a, b) {
  let eq = 0;
  for (let i = 0; i < a.length; i++) if (a[i] === b[i]) eq++;
  return eq / a.length;
}

/** Exact Jaccard similarity of two sorted Uint32Array sets. */
export function jaccard(a, b) {
  if (a.length === 0 || b.length === 0) return 0;
  let i = 0;
  let j = 0;
  let inter = 0;
  while (i < a.length && j < b.length) {
    if (a[i] === b[j]) {
      inter++;
      i++;
      j++;
    } else if (a[i] < b[j]) i++;
    else j++;
  }
  return inter / (a.length + b.length - inter);
}

/**
 * Pick LSH banding so that a pair exactly at the threshold becomes a candidate
 * with probability at least minRecall. Largest rows-per-band that still meets it.
 */
export function lshParams(threshold, numPerm, minRecall = 0.995) {
  let best = { rows: 1, bands: numPerm };
  for (let r = 1; r <= Math.min(32, numPerm); r++) {
    const bands = Math.floor(numPerm / r);
    const p = 1 - Math.pow(1 - Math.pow(threshold, r), bands);
    if (p >= minRecall) best = { rows: r, bands };
    else break;
  }
  return best;
}

function lshCandidatePairs(items, rows, bands) {
  // items: [{id, signature}] - returns array of [idA, idB] with idA < idB
  const seen = new Set();
  const pairs = [];
  for (let band = 0; band < bands; band++) {
    const buckets = new Map();
    for (const it of items) {
      let key = '';
      for (let r = 0; r < rows; r++) key += it.signature[band * rows + r] + ',';
      const arr = buckets.get(key);
      if (arr) arr.push(it.id);
      else buckets.set(key, [it.id]);
    }
    for (const ids of buckets.values()) {
      for (let x = 0; x < ids.length; x++) {
        for (let y = x + 1; y < ids.length; y++) {
          const a = Math.min(ids[x], ids[y]);
          const b = Math.max(ids[x], ids[y]);
          const k = a * 4294967296 + b;
          if (!seen.has(k)) {
            seen.add(k);
            pairs.push([a, b]);
          }
        }
      }
    }
  }
  return pairs;
}

export class UnionFind {
  constructor(n) {
    this.parent = Int32Array.from({ length: n }, (_, i) => i);
    this.rank = new Uint8Array(n);
  }
  find(x) {
    while (this.parent[x] !== x) {
      this.parent[x] = this.parent[this.parent[x]];
      x = this.parent[x];
    }
    return x;
  }
  union(a, b) {
    let ra = this.find(a);
    let rb = this.find(b);
    if (ra === rb) return false;
    if (this.rank[ra] < this.rank[rb]) [ra, rb] = [rb, ra];
    this.parent[rb] = ra;
    if (this.rank[ra] === this.rank[rb]) this.rank[ra]++;
    return true;
  }
}

// ------------------------------------------------------------ keep suggestion

const cmpStr = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
const lm = (d) => d.lastModified || 0;

const KEEP_COMPARATORS = {
  newest: (a, b) => lm(b) - lm(a) || b.size - a.size || a.path.length - b.path.length || cmpStr(a.path, b.path),
  oldest: (a, b) => lm(a) - lm(b) || b.size - a.size || a.path.length - b.path.length || cmpStr(a.path, b.path),
  largest: (a, b) => b.size - a.size || lm(b) - lm(a) || a.path.length - b.path.length || cmpStr(a.path, b.path),
  shortest: (a, b) => a.path.length - b.path.length || lm(b) - lm(a) || b.size - a.size || cmpStr(a.path, b.path),
};

export function chooseKeep(members, rule = 'newest', preferred = null) {
  const cmp = KEEP_COMPARATORS[rule];
  if (!cmp) throw new Error('Unknown keep rule: ' + rule);
  let pool = members;
  if (preferred && preferred.size) {
    const chosen = members.filter((m) => preferred.has(m.path));
    if (chosen.length) pool = chosen;
  }
  return [...pool].sort(cmp)[0];
}

// --------------------------------------------------------------- main routine

const round4 = (x) => Math.floor(x * 10000 + 0.5) / 10000;

/**
 * @param docs  [{path, size, lastModified, sha256, wordHashes|null, textStatus, detail}]
 *              wordHashes is null/empty when no text could be extracted (exact match only).
 * @param options {threshold, shingleSize, numPerm, seed, keepRule, keepOverrides:Set<path>,
 *                 exhaustive:boolean (compare every pair; used as a test oracle),
 *                 cache:Map (reuse shingles and signatures between calls)}
 */
export function findDuplicates(docs, options = {}) {
  const opt = { ...DEFAULTS, ...options };
  if (!(opt.threshold > 0 && opt.threshold <= 1)) throw new Error('threshold must be in (0, 1]');
  const sorted = [...docs].sort((a, b) => cmpStr(a.path, b.path));
  for (let i = 1; i < sorted.length; i++) {
    if (sorted[i].path === sorted[i - 1].path) throw new Error('Duplicate path in input: ' + sorted[i].path);
  }
  const n = sorted.length;
  const uf = new UnionFind(n);

  // 1. exact duplicates: same bytes
  const bySha = new Map();
  sorted.forEach((d, i) => {
    const arr = bySha.get(d.sha256);
    if (arr) arr.push(i);
    else bySha.set(d.sha256, [i]);
  });
  for (const idxs of bySha.values()) for (let k = 1; k < idxs.length; k++) uf.union(idxs[0], idxs[k]);

  // 2. fingerprints, once per distinct content
  const cache = opt.cache || new Map();
  const seeds = permSeeds(opt.numPerm, opt.seed);
  const nodes = []; // one per distinct sha with text
  for (const idxs of bySha.values()) {
    const rep = sorted[idxs[0]];
    if (!rep.wordHashes || rep.wordHashes.length === 0) continue;
    const key = rep.sha256 + '|' + opt.shingleSize + '|' + opt.numPerm + '|' + opt.seed;
    let fp = cache.get(key);
    if (!fp) {
      const shingles = shingleHashes(rep.wordHashes, opt.shingleSize);
      fp = { shingles, signature: minhashSignature(shingles, seeds) };
      cache.set(key, fp);
    }
    nodes.push({ id: idxs[0], sha: rep.sha256, shingles: fp.shingles, signature: fp.signature });
  }

  // 3-4. candidate pairs, verified by exact Jaccard
  const nodeById = new Map(nodes.map((nd) => [nd.id, nd]));
  let candidates;
  const lsh = lshParams(opt.threshold, opt.numPerm);
  if (opt.exhaustive) {
    candidates = [];
    for (let x = 0; x < nodes.length; x++) for (let y = x + 1; y < nodes.length; y++) candidates.push([nodes[x].id, nodes[y].id]);
  } else {
    candidates = lshCandidatePairs(nodes.map((nd) => ({ id: nd.id, signature: nd.signature })), lsh.rows, lsh.bands);
  }
  let verified = 0;
  for (const [a, b] of candidates) {
    const s = jaccard(nodeById.get(a).shingles, nodeById.get(b).shingles);
    if (s >= opt.threshold) {
      uf.union(a, b);
      verified++;
    }
  }

  // 5. components -> groups
  const comps = new Map();
  for (let i = 0; i < n; i++) {
    const r = uf.find(i);
    const arr = comps.get(r);
    if (arr) arr.push(i);
    else comps.set(r, [i]);
  }
  const preferred = opt.keepOverrides instanceof Set ? opt.keepOverrides : new Set(opt.keepOverrides || []);
  const groups = [];
  const inGroup = new Set();
  for (const idxs of comps.values()) {
    if (idxs.length < 2) continue;
    const members = idxs.map((i) => sorted[i]);
    const keep = chooseKeep(members, opt.keepRule, preferred);
    const keepNode = nodeById.get(bySha.get(keep.sha256)[0]);
    const rows = members.map((m) => {
      let sim;
      if (m.sha256 === keep.sha256) sim = 1;
      else {
        const nd = nodeById.get(bySha.get(m.sha256)[0]);
        sim = nd && keepNode ? jaccard(nd.shingles, keepNode.shingles) : 0;
      }
      return {
        path: m.path,
        size: m.size,
        lastModified: m.lastModified || 0,
        sha256: m.sha256,
        similarityToKeep: round4(sim),
        action: m === keep ? 'keep' : 'remove',
      };
    });
    rows.sort((a, b) => (a.action === b.action ? cmpStr(a.path, b.path) : a.action === 'keep' ? -1 : 1));
    for (const r of rows) {
      r.chained = r.action === 'remove' && r.similarityToKeep < opt.threshold;
      inGroup.add(r.path);
    }
    const shas = new Set(rows.map((r) => r.sha256));
    const minSim = Math.min(...rows.map((r) => r.similarityToKeep));
    const kind = shas.size === 1 ? 'exact' : minSim === 1 ? 'same-text' : 'near';
    groups.push({ kind, keep: keep.path, minSimilarity: minSim, members: rows });
  }
  groups.sort((a, b) => cmpStr(a.keep, b.keep));
  const width = Math.max(3, String(groups.length).length);
  groups.forEach((g, i) => {
    g.id = 'g' + String(i + 1).padStart(width, '0');
  });

  // 6. report
  const removable = groups.flatMap((g) => g.members.filter((m) => m.action === 'remove'));
  const notes = sorted
    .filter((d) => d.textStatus && d.textStatus !== 'ok')
    .map((d) => ({ path: d.path, status: d.textStatus, detail: d.detail || '' }));
  const unique = sorted.filter((d) => !inGroup.has(d.path)).map((d) => d.path);
  return {
    tool: 'dup-checker',
    version: VERSION,
    config: {
      threshold: opt.threshold,
      shingleSize: opt.shingleSize,
      numPerm: opt.numPerm,
      seed: opt.seed,
      keepRule: opt.keepRule,
      keepRuleText: KEEP_RULES[opt.keepRule],
      lsh,
    },
    summary: {
      files: n,
      groups: groups.length,
      exactGroups: groups.filter((g) => g.kind === 'exact').length,
      sameTextGroups: groups.filter((g) => g.kind === 'same-text').length,
      nearGroups: groups.filter((g) => g.kind === 'near').length,
      removableFiles: removable.length,
      reclaimableBytes: removable.reduce((s, m) => s + m.size, 0),
      uniqueFiles: unique.length,
      filesWithoutText: notes.length,
      candidatePairsChecked: candidates.length,
      verifiedPairs: verified,
    },
    groups,
    unique,
    notes,
  };
}

// -------------------------------------------------------------------- exports

export function csvCell(value) {
  let s = value === null || value === undefined ? '' : String(value);
  // Spreadsheet formula guard: a cell that starts with = + - @ or a control char is text.
  if (/^[=+\-@\t\r]/.test(s)) s = "'" + s;
  if (/[",\r\n]/.test(s)) s = '"' + s.replace(/"/g, '""') + '"';
  return s;
}

export const CSV_HEADER = ['path', 'action', 'group_id', 'group_kind', 'kept_path', 'similarity_to_kept', 'size_bytes', 'sha256', 'note'];

/** Keep-list CSV: one row per scanned file. Upload the rows whose action is "keep". */
export function toKeepListCsv(report, docs) {
  const rows = [];
  const grouped = new Map();
  for (const g of report.groups) for (const m of g.members) grouped.set(m.path, { g, m });
  const noteBy = new Map(report.notes.map((x) => [x.path, x]));
  const all = [...docs].sort((a, b) => cmpStr(a.path, b.path));
  for (const d of all) {
    const hit = grouped.get(d.path);
    const note = noteBy.get(d.path);
    const noteText = note ? note.status + (note.detail ? ': ' + note.detail : '') : '';
    if (hit) {
      rows.push([d.path, hit.m.action, hit.g.id, hit.g.kind, hit.g.keep, hit.m.similarityToKeep.toFixed(4), d.size, d.sha256, noteText]);
    } else {
      rows.push([d.path, 'keep', '', '', '', '', d.size, d.sha256, noteText]);
    }
  }
  return [CSV_HEADER, ...rows].map((r) => r.map(csvCell).join(',')).join('\r\n') + '\r\n';
}

export function toReportJson(report) {
  return JSON.stringify(report, null, 2) + '\n';
}
