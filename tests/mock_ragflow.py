"""A local mock of the RAGFlow endpoints that ragflow_dedup.py uses, written from the
documented HTTP API (docs/references/http_api_reference.md on RAGFlow main, read 2026-11-27):

  GET    /api/v1/datasets/{dataset_id}/documents?page=&page_size=   list (data.docs, page_size 1..100)
  GET    /api/v1/datasets/{dataset_id}/documents/{document_id}      download (raw bytes)
  DELETE /api/v1/datasets/{dataset_id}/documents  {"ids": [...]}    delete ({"code": 0})

Auth is "Authorization: Bearer <key>". Errors are JSON envelopes with a non-zero code.
This is a mock. Passing tests against it says nothing about a live RAGFlow instance.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse


class MockRagflow:
    def __init__(self, api_key="test-key-not-secret"):
        self.api_key = api_key
        self.datasets = {}          # dataset_id -> {doc_id: {"name","create_time","data"}}
        self.calls = []             # (method, path, body)
        self.deleted = []           # document ids, in order
        self.delete_bodies = []     # raw JSON bodies received by DELETE
        self.seen_auth = []         # Authorization headers received
        self._srv = None

    def add_dataset(self, dataset_id, docs):
        """docs: iterable of (doc_id, name, create_time_ms, bytes)."""
        self.datasets[dataset_id] = {d[0]: {"name": d[1], "create_time": d[2], "data": d[3]} for d in docs}

    # ---- server lifecycle
    def start(self):
        mock = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):  # keep test output quiet
                pass

            def _json(self, obj, status=200):
                body = json.dumps(obj).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _auth(self):
                got = self.headers.get("Authorization", "")
                mock.seen_auth.append(got)
                if got != "Bearer " + mock.api_key:
                    self._json({"code": 109, "message": "Authentication error: API key is invalid!"}, 401)
                    return False
                return True

            def _route(self):
                u = urlparse(self.path)
                parts = [p for p in u.path.split("/") if p]
                # api v1 datasets {id} documents [{doc}]
                if len(parts) >= 5 and parts[:3] == ["api", "v1", "datasets"] and parts[4] == "documents":
                    return parts[3], (parts[5] if len(parts) > 5 else None), parse_qs(u.query)
                return None, None, None

            def _dataset(self, ds):
                if ds not in mock.datasets:
                    self._json({"code": 102, "message": "You don't own the dataset %s." % ds})
                    return None
                return mock.datasets[ds]

            def do_GET(self):
                ds_id, doc_id, q = self._route()
                mock.calls.append(("GET", self.path, None))
                if ds_id is None:
                    return self._json({"code": 404, "message": "not found"}, 404)
                if not self._auth():
                    return
                ds = self._dataset(ds_id)
                if ds is None:
                    return
                if doc_id is None:
                    page = int(q.get("page", ["1"])[0])
                    size = int(q.get("page_size", ["30"])[0])
                    if page < 1 or not 1 <= size <= 100:
                        return self._json({"code": 101, "message": "page_size must be between 1 and 100"})
                    order = sorted(ds.items(), key=lambda kv: (kv[1]["create_time"], kv[0]))
                    chunk = order[(page - 1) * size: page * size]
                    docs = [{"id": i, "name": d["name"], "location": d["name"], "size": len(d["data"]),
                             "create_time": d["create_time"], "update_time": d["create_time"],
                             "knowledgebase_id": ds_id, "run": "UNSTART", "type": "doc", "status": "1"}
                            for i, d in chunk]
                    # The reference names the count total_datasets; the client must not depend on it.
                    return self._json({"code": 0, "data": {"docs": docs, "total_datasets": len(ds)}})
                if doc_id not in ds:
                    return self._json({"code": 102, "message": "Document not found!"})
                data = ds[doc_id]["data"]
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_DELETE(self):
                ds_id, doc_id, _ = self._route()
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                try:
                    body = json.loads(raw) if raw else {}
                except ValueError:
                    body = {}
                mock.calls.append(("DELETE", self.path, body))
                mock.delete_bodies.append(body)
                if ds_id is None or doc_id is not None:
                    return self._json({"code": 404, "message": "not found"}, 404)
                if not self._auth():
                    return
                ds = self._dataset(ds_id)
                if ds is None:
                    return
                ids = body.get("ids") or []
                if body.get("delete_all") and not ids:
                    ids = list(ds)
                for i in ids:
                    if i in ds:
                        del ds[i]
                        mock.deleted.append(i)
                return self._json({"code": 0})

        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self._srv.serve_forever, daemon=True).start()
        return "http://127.0.0.1:%d" % self._srv.server_address[1]

    def stop(self):
        if self._srv:
            self._srv.shutdown()
            self._srv.server_close()
