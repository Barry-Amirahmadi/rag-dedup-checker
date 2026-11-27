// extract.js - turn file bytes into plain text. Pure ES module (no DOM).
// Plain text, Markdown, HTML, CSV/TSV and JSON are handled natively here.
// PDF and DOCX need pdf.js and mammoth.js; the caller passes them in as `libs`
// (the browser loads them on demand, see loaders.js).

export const NATIVE_EXTENSIONS = Object.freeze(['txt', 'text', 'log', 'md', 'markdown', 'html', 'htm', 'csv', 'tsv', 'json']);
export const LIBRARY_EXTENSIONS = Object.freeze({ pdf: 'pdf', docx: 'docx' });

export function extensionOf(name) {
  const base = name.split('/').pop();
  const i = base.lastIndexOf('.');
  return i <= 0 ? '' : base.slice(i + 1).toLowerCase();
}

export function isNative(name) {
  return NATIVE_EXTENSIONS.includes(extensionOf(name));
}

export function libraryFor(name) {
  return LIBRARY_EXTENSIONS[extensionOf(name)] || null;
}

/** Decode bytes as text: honours UTF-8 and UTF-16 byte-order marks, else UTF-8. */
export function decodeText(bytes) {
  if (bytes.length >= 2 && bytes[0] === 0xff && bytes[1] === 0xfe) return new TextDecoder('utf-16le').decode(bytes);
  if (bytes.length >= 2 && bytes[0] === 0xfe && bytes[1] === 0xff) return new TextDecoder('utf-16be').decode(bytes);
  return new TextDecoder('utf-8').decode(bytes); // strips a UTF-8 BOM
}

const ENTITIES = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ', ndash: '-', mdash: '-',
  hellip: '...', lsquo: "'", rsquo: "'", ldquo: '"', rdquo: '"', copy: '(c)', reg: '(r)',
};

export function decodeEntities(s) {
  return s.replace(/&(#x[0-9a-f]+|#[0-9]+|[a-z]+);/gi, (m, e) => {
    if (e[0] === '#') {
      const code = e[1] === 'x' || e[1] === 'X' ? parseInt(e.slice(2), 16) : parseInt(e.slice(1), 10);
      return Number.isFinite(code) && code > 0 && code <= 0x10ffff ? String.fromCodePoint(code) : ' ';
    }
    const v = ENTITIES[e.toLowerCase()];
    return v === undefined ? m : v;
  });
}

const INLINE_TAGS = 'a|b|i|em|strong|span|code|u|small|sup|sub|mark|abbr|cite|q|font|s|del|ins';

/** Visible text of an HTML page: drops head, scripts, styles and comments. */
export function htmlToText(html) {
  let s = html.replace(/<!--[\s\S]*?-->/g, ' ');
  s = s.replace(/<(script|style|head|noscript|template|svg)\b[\s\S]*?<\/\1\s*>/gi, ' ');
  s = s.replace(new RegExp('</?(?:' + INLINE_TAGS + ')\\b[^>]*>', 'gi'), '');
  s = s.replace(/<[^>]*>/g, ' ');
  return decodeEntities(s);
}

/** Markdown to text: keeps link and image text, drops URLs and markup characters. */
export function markdownToText(md) {
  let s = md;
  s = s.replace(/^\s*\[[^\]]+\]:\s*\S+.*$/gm, ' '); // reference definitions
  s = s.replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1'); // images -> alt text
  s = s.replace(/\[([^\]]*)\]\([^)]*\)/g, '$1'); // links -> text
  s = s.replace(/\[([^\]]*)\]\[[^\]]*\]/g, '$1'); // reference links -> text
  s = s.replace(/<(?:https?:\/\/|mailto:)[^>\s]*>/gi, ' '); // autolinks
  s = s.replace(/<\/?[a-z][^>]*>/gi, ' '); // inline html
  return decodeEntities(s);
}

function walkJson(v, out) {
  if (Array.isArray(v)) {
    for (const x of v) walkJson(x, out);
  } else if (v !== null && typeof v === 'object') {
    for (const k of Object.keys(v)) {
      out.push(k);
      walkJson(v[k], out);
    }
  } else {
    out.push(String(v));
  }
}

/** JSON to text: keys and values in document order, so formatting does not matter. */
export function jsonToText(src) {
  try {
    const out = [];
    walkJson(JSON.parse(src), out);
    return out.join('\n');
  } catch {
    return src;
  }
}

async function pdfToText(bytes, pdfjs) {
  const task = pdfjs.getDocument({ data: bytes.slice(), isEvalSupported: false, disableFontFace: true });
  const pdf = await task.promise;
  try {
    const parts = [];
    for (let p = 1; p <= pdf.numPages; p++) {
      const page = await pdf.getPage(p);
      const content = await page.getTextContent();
      parts.push(content.items.map((it) => it.str + (it.hasEOL ? '\n' : ' ')).join(''));
      page.cleanup();
    }
    return parts.join('\n');
  } finally {
    await pdf.destroy();
  }
}

async function docxToText(bytes, mammoth) {
  const copy = bytes.slice();
  const res = await mammoth.extractRawText({ arrayBuffer: copy.buffer });
  return res.value;
}

const hasWords = (t) => /[\p{L}\p{N}]/u.test(t);

/**
 * @returns {Promise<{status:'ok'|'empty'|'unsupported'|'error', text:string, detail:string}>}
 *   ok          text found
 *   empty       readable file with no text (for example a scanned PDF)
 *   unsupported format not read; exact-byte matching only
 *   error       read failed; exact-byte matching only
 */
export async function extractText(name, bytes, libs = {}) {
  const ext = extensionOf(name);
  try {
    let text;
    if (NATIVE_EXTENSIONS.includes(ext)) {
      const raw = decodeText(bytes);
      if (ext === 'html' || ext === 'htm') text = htmlToText(raw);
      else if (ext === 'md' || ext === 'markdown') text = markdownToText(raw);
      else if (ext === 'json') text = jsonToText(raw);
      else text = raw;
    } else if (ext === 'pdf') {
      if (!libs.pdfjs) return { status: 'error', text: '', detail: 'PDF reader not available' };
      text = await pdfToText(bytes, libs.pdfjs);
    } else if (ext === 'docx') {
      if (!libs.mammoth) return { status: 'error', text: '', detail: 'DOCX reader not available' };
      text = await docxToText(bytes, libs.mammoth);
    } else {
      return { status: 'unsupported', text: '', detail: 'format not read; matched on exact bytes only' };
    }
    if (!hasWords(text)) return { status: 'empty', text: '', detail: 'no extractable text; matched on exact bytes only' };
    return { status: 'ok', text, detail: '' };
  } catch (err) {
    return { status: 'error', text: '', detail: String((err && err.message) || err).slice(0, 160) + '; matched on exact bytes only' };
  }
}
