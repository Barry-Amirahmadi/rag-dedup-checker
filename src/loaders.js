// loaders.js - load pdf.js and mammoth.js on demand, only when a PDF or DOCX is read.
// Each file is pinned to an exact version and fetched with a Subresource Integrity
// hash (the browser refuses it if one byte differs), then run from a blob: URL.
// The page's Content-Security-Policy allows network access to cdnjs and nowhere else.

const CDN = 'https://cdnjs.cloudflare.com/ajax/libs/';

export const LIBS = Object.freeze({
  pdfjs: {
    name: 'pdf.js 4.10.38',
    url: CDN + 'pdf.js/4.10.38/pdf.min.mjs',
    integrity: 'sha512-K759UcqPOazaRfbfxhXn1AEIDPCD6G7v8GJtV2nnAxWkrsVAZ4aIPqqiak9jch/1fCrMClzcJ8CGwsS/kv6yUg==',
  },
  pdfWorker: {
    name: 'pdf.js worker 4.10.38',
    url: CDN + 'pdf.js/4.10.38/pdf.worker.min.mjs',
    integrity: 'sha512-LkP/Nl1ZM0kBlm2mLvBeAea2ARsIkbvJ/uXCI3P7K3ofDmlRYnnahPvHLQWZd5p40VSrhtgdfmZ76mpAUHwsSQ==',
  },
  mammoth: {
    name: 'mammoth.js 1.11.0',
    url: CDN + 'mammoth/1.11.0/mammoth.browser.min.js',
    integrity: 'sha512-Bpw1G70k1RT4pADRSajgVrcxVbAl0Ymw1UVr1EmeXxidZLp5MzAqkBx3zPK02UuvCnz4Ly7trvpJ1Zu/t2X1kQ==',
  },
});

async function fetchVerified(lib, mime) {
  const res = await fetch(lib.url, { integrity: lib.integrity, mode: 'cors', credentials: 'omit', cache: 'force-cache' });
  if (!res.ok) throw new Error(lib.name + ': HTTP ' + res.status);
  return URL.createObjectURL(new Blob([await res.arrayBuffer()], { type: mime }));
}

let pdfPromise = null;
export function loadPdfJs() {
  if (!pdfPromise) {
    pdfPromise = (async () => {
      const [codeUrl, workerUrl] = await Promise.all([
        fetchVerified(LIBS.pdfjs, 'text/javascript'),
        fetchVerified(LIBS.pdfWorker, 'text/javascript'),
      ]);
      const mod = await import(codeUrl);
      mod.GlobalWorkerOptions.workerSrc = workerUrl;
      return mod;
    })().catch((err) => {
      pdfPromise = null;
      throw err;
    });
  }
  return pdfPromise;
}

let mammothPromise = null;
export function loadMammoth() {
  if (!mammothPromise) {
    mammothPromise = (async () => {
      const url = await fetchVerified(LIBS.mammoth, 'text/javascript');
      await new Promise((resolve, reject) => {
        const s = document.createElement('script');
        s.src = url;
        s.onload = resolve;
        s.onerror = () => reject(new Error(LIBS.mammoth.name + ': could not run'));
        document.head.appendChild(s);
      });
      if (!window.mammoth) throw new Error(LIBS.mammoth.name + ': not defined after load');
      return window.mammoth;
    })().catch((err) => {
      mammothPromise = null;
      throw err;
    });
  }
  return mammothPromise;
}
