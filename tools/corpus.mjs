// Shared helpers for tests and the folder CLI: read a folder into the document
// shape that findDuplicates() expects. Node only (uses fs).
import { readFile, readdir, stat } from 'node:fs/promises';
import path from 'node:path';
import { sha256Hex, wordHashes } from '../src/dedup.js';
import { extractText } from '../src/extract.js';

export async function walk(dir, base = dir) {
  const out = [];
  for (const ent of (await readdir(dir, { withFileTypes: true })).sort((a, b) => (a.name < b.name ? -1 : 1))) {
    const full = path.join(dir, ent.name);
    if (ent.isDirectory()) out.push(...(await walk(full, base)));
    else if (ent.isFile()) out.push(path.relative(base, full).split(path.sep).join('/'));
  }
  return out;
}

/**
 * Read every file under dir. libs may carry {pdfjs, mammoth}; without them PDF and
 * DOCX files are reported as "error" and matched on exact bytes only.
 * overrides: {relPath: {lastModified}} to pin modification times.
 */
export async function loadDocs(dir, { overrides = {}, only = null, libs = {} } = {}) {
  const docs = [];
  for (const rel of await walk(dir)) {
    if (rel === 'truth.json') continue;
    if (only && !only(rel)) continue;
    const full = path.join(dir, rel);
    const bytes = new Uint8Array(await readFile(full));
    const st = await stat(full);
    const ex = await extractText(rel, bytes, libs);
    docs.push({
      path: rel,
      size: bytes.length,
      lastModified: overrides[rel]?.lastModified ?? Math.round(st.mtimeMs),
      sha256: await sha256Hex(bytes),
      wordHashes: ex.status === 'ok' ? wordHashes(ex.text) : null,
      textStatus: ex.status,
      detail: ex.detail,
    });
  }
  return docs;
}
