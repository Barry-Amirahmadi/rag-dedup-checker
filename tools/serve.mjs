#!/usr/bin/env node
// Tiny static file server for trying the page locally (ES modules do not load from file://).
//   node tools/serve.mjs [port]      then open http://127.0.0.1:8080/
// Serves index.html and src/ only, on 127.0.0.1. Exports startServer() for the browser test.
import http from 'node:http';
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
};

export function startServer(port = 0) {
  const requests = [];
  const server = http.createServer(async (req, res) => {
    requests.push(req.method + ' ' + req.url);
    try {
      let rel = decodeURIComponent(new URL(req.url, 'http://x').pathname);
      if (rel === '/') rel = '/index.html';
      const allowed = rel === '/index.html' || rel.startsWith('/src/');
      const file = path.resolve(root, '.' + rel);
      if (!allowed || !file.startsWith(root + path.sep)) {
        res.writeHead(404).end('not found');
        return;
      }
      const body = await readFile(file);
      res.writeHead(200, { 'Content-Type': TYPES[path.extname(file)] || 'application/octet-stream', 'Cache-Control': 'no-store' });
      res.end(body);
    } catch {
      res.writeHead(404).end('not found');
    }
  });
  return new Promise((resolve) => server.listen(port, '127.0.0.1', () => resolve({ server, port: server.address().port, requests })));
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const { port } = await startServer(Number(process.argv[2]) || 8080);
  console.log(`Serving ${root} at http://127.0.0.1:${port}/ (Ctrl+C to stop)`);
}
