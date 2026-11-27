#!/usr/bin/env python3
"""Audit a RAGFlow dataset for duplicate documents.

Lists the documents of one dataset through RAGFlow's HTTP API, downloads them,
finds exact duplicates (SHA-256 of the bytes) and same-text or near duplicates
(word shingles, MinHash, exact Jaccard check), and writes a report. By default
it only reads. With --delete it removes the duplicates it reported and keeps
one document per group.

The algorithm is the same as the browser checker (src/dedup.js): same hash
functions, same constants, same grouping, so both produce the same groups.

Usage
    export RAGFLOW_API_KEY=...            # never pass the key on the command line
    python ragflow_dedup.py --base-url http://localhost:9380 --dataset-id <id>
    python ragflow_dedup.py --base-url ... --dataset-id <id> --delete --exact-only

Needs Python 3.9+ and the `requests` package. Everything else is the standard library.
It was tested against a local mock of the documented endpoints, not a live RAGFlow.
"""
import argparse
import csv
import hashlib
import io
import json
import math
import os
import re
import sys
import unicodedata
import zipfile
from urllib.parse import urlparse

VERSION = "1.0.0"
M = 0xFFFFFFFF
DEFAULTS = dict(threshold=0.85, shingle_size=3, num_perm=256, seed=0x5EED1234, keep_rule="newest")
KEEP_RULES = {
    "newest": "newest modified date (ties: larger file, then shorter path)",
    "oldest": "oldest modified date (ties: larger file, then shorter path)",
    "largest": "largest file (ties: newer, then shorter path)",
    "shortest": "shortest path (ties: newer, then larger file)",
}
NATIVE_EXTENSIONS = ("txt", "text", "log", "md", "markdown", "html", "htm", "csv", "tsv", "json")
CSV_HEADER = ["path", "action", "group_id", "group_kind", "kept_path", "similarity_to_kept",
              "size_bytes", "sha256", "note", "document_id"]


# ---------------------------------------------------------------- hashing
# Mirrors src/dedup.js. All arithmetic is masked to 32 bits.

def fnv1a(s):
    h = 0x811C9DC5
    units = s.encode("utf-16-le", "surrogatepass")
    for i in range(0, len(units), 2):
        h ^= units[i] | (units[i + 1] << 8)
        h = (h * 0x01000193) & M
    return h


def mix32(h):
    h &= M
    h ^= h >> 16
    h = (h * 0x85EBCA6B) & M
    h ^= h >> 13
    h = (h * 0xC2B2AE35) & M
    h ^= h >> 16
    return h


def mulberry32(seed):
    a = seed & M

    def nxt():
        nonlocal a
        a = (a + 0x6D2B79F5) & M
        t = ((a ^ (a >> 15)) * (1 | a)) & M
        t = (((t + (((t ^ (t >> 7)) * (61 | t)) & M)) & M) ^ t)
        return (t ^ (t >> 14)) & M

    return nxt


_WORD_RE = re.compile(r"[^\W_]+")


def tokenize(text):
    return _WORD_RE.findall(unicodedata.normalize("NFKC", text).lower())


def word_hashes(text):
    return [fnv1a(w) for w in tokenize(text)]


def shingle_hashes(wh, k):
    n = len(wh)
    if n == 0:
        return frozenset()
    kk = min(k, n)
    out = set()
    for i in range(n - kk + 1):
        h = 0x9747B28C
        for j in range(kk):
            h = mix32(((h * 0x01000193) & M) ^ wh[i + j])
        out.add(h)
    return frozenset(out)


_seed_cache = {}


def perm_seeds(num_perm, seed):
    key = (num_perm, seed)
    if key not in _seed_cache:
        nxt = mulberry32(seed)
        _seed_cache[key] = [nxt() for _ in range(num_perm)]
    return _seed_cache[key]


def minhash_signature(shingles, seeds):
    sig = [M] * len(seeds)
    for s in shingles:
        for i, sd in enumerate(seeds):
            h = s ^ sd
            h ^= h >> 16
            h = (h * 0x85EBCA6B) & M
            h ^= h >> 13
            h = (h * 0xC2B2AE35) & M
            h ^= h >> 16
            if h < sig[i]:
                sig[i] = h
    return sig


def jaccard(a, b):
    if not a or not b:
        return 0.0
    inter = len(a & b)
    return inter / (len(a) + len(b) - inter)


def lsh_params(threshold, num_perm, min_recall=0.995):
    best = (1, num_perm)
    for r in range(1, min(32, num_perm) + 1):
        bands = num_perm // r
        p = 1 - (1 - threshold ** r) ** bands
        if p >= min_recall:
            best = (r, bands)
        else:
            break
    return best


def lsh_candidate_pairs(items, rows, bands):
    seen = set()
    pairs = []
    for band in range(bands):
        buckets = {}
        for ident, sig in items:
            key = tuple(sig[band * rows:(band + 1) * rows])
            buckets.setdefault(key, []).append(ident)
        for ids in buckets.values():
            for x in range(len(ids)):
                for y in range(x + 1, len(ids)):
                    a, b = min(ids[x], ids[y]), max(ids[x], ids[y])
                    if (a, b) not in seen:
                        seen.add((a, b))
                        pairs.append((a, b))
    return pairs


class UnionFind:
    def __init__(self, n):
        self.parent = list(range(n))
        self.rank = [0] * n

    def find(self, x):
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return False
        if self.rank[ra] < self.rank[rb]:
            ra, rb = rb, ra
        self.parent[rb] = ra
        if self.rank[ra] == self.rank[rb]:
            self.rank[ra] += 1
        return True


def _keep_key(rule):
    if rule == "newest":
        return lambda d: (-d["lastModified"], -d["size"], len(d["path"]), d["path"])
    if rule == "oldest":
        return lambda d: (d["lastModified"], -d["size"], len(d["path"]), d["path"])
    if rule == "largest":
        return lambda d: (-d["size"], -d["lastModified"], len(d["path"]), d["path"])
    if rule == "shortest":
        return lambda d: (len(d["path"]), -d["lastModified"], -d["size"], d["path"])
    raise ValueError("Unknown keep rule: " + rule)


def _round4(x):
    return math.floor(x * 10000 + 0.5) / 10000


def find_duplicates(docs, threshold=0.85, shingle_size=3, num_perm=256, seed=0x5EED1234,
                    keep_rule="newest", cache=None, exhaustive=False):
    """docs: [{path, size, lastModified, sha256, wordHashes|None, textStatus, detail, documentId?}]"""
    if not (0 < threshold <= 1):
        raise ValueError("threshold must be in (0, 1]")
    srt = sorted(docs, key=lambda d: d["path"])
    for i in range(1, len(srt)):
        if srt[i]["path"] == srt[i - 1]["path"]:
            raise ValueError("Duplicate path in input: " + srt[i]["path"])
    n = len(srt)
    uf = UnionFind(n)
    by_sha = {}
    for i, d in enumerate(srt):
        by_sha.setdefault(d["sha256"], []).append(i)
    for idxs in by_sha.values():
        for k in range(1, len(idxs)):
            uf.union(idxs[0], idxs[k])

    cache = cache if cache is not None else {}
    seeds = perm_seeds(num_perm, seed)
    nodes = {}
    for idxs in by_sha.values():
        rep = srt[idxs[0]]
        if not rep.get("wordHashes"):
            continue
        key = (rep["sha256"], shingle_size, num_perm, seed)
        if key not in cache:
            sh = shingle_hashes(rep["wordHashes"], shingle_size)
            cache[key] = (sh, minhash_signature(sh, seeds))
        nodes[idxs[0]] = cache[key]

    rows_, bands_ = lsh_params(threshold, num_perm)
    if exhaustive:
        ids = sorted(nodes)
        candidates = [(a, b) for x, a in enumerate(ids) for b in ids[x + 1:]]
    else:
        candidates = lsh_candidate_pairs([(i, nd[1]) for i, nd in nodes.items()], rows_, bands_)
    verified = 0
    for a, b in candidates:
        if jaccard(nodes[a][0], nodes[b][0]) >= threshold:
            uf.union(a, b)
            verified += 1

    comps = {}
    for i in range(n):
        comps.setdefault(uf.find(i), []).append(i)
    key_fn = _keep_key(keep_rule)
    groups, in_group = [], set()
    for idxs in comps.values():
        if len(idxs) < 2:
            continue
        members = [srt[i] for i in idxs]
        keep = sorted(members, key=key_fn)[0]
        keep_node = nodes.get(by_sha[keep["sha256"]][0])
        rows = []
        for m in members:
            if m["sha256"] == keep["sha256"]:
                sim = 1.0
            else:
                nd = nodes.get(by_sha[m["sha256"]][0])
                sim = jaccard(nd[0], keep_node[0]) if nd and keep_node else 0.0
            row = {"path": m["path"], "size": m["size"], "lastModified": m["lastModified"], "sha256": m["sha256"],
                   "similarityToKeep": _round4(sim), "action": "keep" if m is keep else "remove"}
            if m.get("documentId") is not None:
                row["documentId"] = m["documentId"]
            rows.append(row)
        rows.sort(key=lambda r: (0 if r["action"] == "keep" else 1, r["path"]))
        for r in rows:
            r["chained"] = r["action"] == "remove" and r["similarityToKeep"] < threshold
            in_group.add(r["path"])
        shas = {r["sha256"] for r in rows}
        min_sim = min(r["similarityToKeep"] for r in rows)
        kind = "exact" if len(shas) == 1 else ("same-text" if min_sim == 1 else "near")
        groups.append({"kind": kind, "keep": keep["path"], "minSimilarity": min_sim, "members": rows})
    groups.sort(key=lambda g: g["keep"])
    width = max(3, len(str(len(groups))))
    for i, g in enumerate(groups):
        g["id"] = "g" + str(i + 1).zfill(width)

    removable = [m for g in groups for m in g["members"] if m["action"] == "remove"]
    notes = [{"path": d["path"], "status": d["textStatus"], "detail": d.get("detail", "")}
             for d in srt if d.get("textStatus") and d["textStatus"] != "ok"]
    unique = [d["path"] for d in srt if d["path"] not in in_group]
    return {
        "tool": "ragflow-dedup",
        "version": VERSION,
        "config": {"threshold": threshold, "shingleSize": shingle_size, "numPerm": num_perm, "seed": seed,
                   "keepRule": keep_rule, "keepRuleText": KEEP_RULES[keep_rule],
                   "lsh": {"rows": rows_, "bands": bands_}},
        "summary": {
            "files": n, "groups": len(groups),
            "exactGroups": sum(1 for g in groups if g["kind"] == "exact"),
            "sameTextGroups": sum(1 for g in groups if g["kind"] == "same-text"),
            "nearGroups": sum(1 for g in groups if g["kind"] == "near"),
            "removableFiles": len(removable), "reclaimableBytes": sum(m["size"] for m in removable),
            "uniqueFiles": len(unique), "filesWithoutText": len(notes),
            "candidatePairsChecked": len(candidates), "verifiedPairs": verified,
        },
        "groups": groups, "unique": unique, "notes": notes,
    }


# ------------------------------------------------------------- extraction
# Mirrors src/extract.js for text formats. DOCX is read with zipfile. PDF is not
# supported without a third-party library, so PDFs are matched on exact bytes only.

_ENTITIES = {"amp": "&", "lt": "<", "gt": ">", "quot": '"', "apos": "'", "nbsp": " ", "ndash": "-", "mdash": "-",
             "hellip": "...", "lsquo": "'", "rsquo": "'", "ldquo": '"', "rdquo": '"', "copy": "(c)", "reg": "(r)"}
_INLINE = "a|b|i|em|strong|span|code|u|small|sup|sub|mark|abbr|cite|q|font|s|del|ins"


def decode_entities(s):
    def rep(m):
        e = m.group(1)
        if e[0] == "#":
            try:
                code = int(e[2:], 16) if e[1] in "xX" else int(e[1:])
            except ValueError:
                return " "
            return chr(code) if 0 < code <= 0x10FFFF else " "
        v = _ENTITIES.get(e.lower())
        return m.group(0) if v is None else v
    return re.sub(r"&(#x[0-9a-f]+|#[0-9]+|[a-z]+);", rep, s, flags=re.I)


def decode_text(b):
    if b[:2] == b"\xff\xfe":
        return b[2:].decode("utf-16-le", "replace")
    if b[:2] == b"\xfe\xff":
        return b[2:].decode("utf-16-be", "replace")
    return b.decode("utf-8-sig", "replace")


def html_to_text(html):
    s = re.sub(r"<!--[\s\S]*?-->", " ", html)
    s = re.sub(r"<(script|style|head|noscript|template|svg)\b[\s\S]*?</\1\s*>", " ", s, flags=re.I)
    s = re.sub(r"</?(?:" + _INLINE + r")\b[^>]*>", "", s, flags=re.I)
    s = re.sub(r"<[^>]*>", " ", s)
    return decode_entities(s)


def markdown_to_text(md):
    s = re.sub(r"^\s*\[[^\]]+\]:\s*\S+.*$", " ", md, flags=re.M)
    s = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"\[([^\]]*)\]\[[^\]]*\]", r"\1", s)
    s = re.sub(r"<(?:https?://|mailto:)[^>\s]*>", " ", s, flags=re.I)
    s = re.sub(r"</?[a-z][^>]*>", " ", s, flags=re.I)
    return decode_entities(s)


def _json_scalar(v):
    if v is None:
        return "null"
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _walk_json(v, out):
    if isinstance(v, list):
        for x in v:
            _walk_json(x, out)
    elif isinstance(v, dict):
        for k, x in v.items():
            out.append(k)
            _walk_json(x, out)
    else:
        out.append(_json_scalar(v))


def json_to_text(src):
    try:
        out = []
        _walk_json(json.loads(src), out)
        return "\n".join(out)
    except ValueError:
        return src


def docx_to_text(b):
    with zipfile.ZipFile(io.BytesIO(b)) as z:
        xml = z.read("word/document.xml").decode("utf-8", "replace")
    paras = []
    for p in re.findall(r"<w:p[ >][\s\S]*?</w:p>", xml):
        paras.append("".join(re.findall(r"<w:t(?:\s[^>]*)?>([\s\S]*?)</w:t>", p)))
    text = "\n\n".join(paras)
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"').replace("&apos;", "'").replace("&amp;", "&")


def extension_of(name):
    base = name.rsplit("/", 1)[-1]
    i = base.rfind(".")
    return "" if i <= 0 else base[i + 1:].lower()


def extract_text(name, data):
    """Returns (status, text, detail). status: ok | empty | unsupported | error."""
    ext = extension_of(name)
    try:
        if ext in NATIVE_EXTENSIONS:
            raw = decode_text(data)
            if ext in ("html", "htm"):
                text = html_to_text(raw)
            elif ext in ("md", "markdown"):
                text = markdown_to_text(raw)
            elif ext == "json":
                text = json_to_text(raw)
            else:
                text = raw
        elif ext == "docx":
            text = docx_to_text(data)
        elif ext == "pdf":
            return "unsupported", "", "PDF text needs a library outside the standard library; matched on exact bytes only"
        else:
            return "unsupported", "", "format not read; matched on exact bytes only"
    except Exception as err:  # noqa: BLE001 - any parse failure falls back to exact-byte matching
        return "error", "", (str(err)[:160] + "; matched on exact bytes only")
    if not re.search(r"[^\W_]", text):
        return "empty", "", "no extractable text; matched on exact bytes only"
    return "ok", text, ""


# -------------------------------------------------------------- exports

def csv_cell(value):
    s = "" if value is None else str(value)
    if re.match(r"^[=+\-@\t\r]", s):
        s = "'" + s
    return s


def keep_list_csv(report, docs):
    """One row per document. Same columns as the browser export, plus document_id."""
    grouped = {}
    for g in report["groups"]:
        for m in g["members"]:
            grouped[m["path"]] = (g, m)
    notes = {n["path"]: n for n in report["notes"]}
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(CSV_HEADER)
    for d in sorted(docs, key=lambda x: x["path"]):
        note = notes.get(d["path"])
        note_text = (note["status"] + (": " + note["detail"] if note["detail"] else "")) if note else ""
        hit = grouped.get(d["path"])
        if hit:
            g, m = hit
            row = [d["path"], m["action"], g["id"], g["kind"], g["keep"], "%.4f" % m["similarityToKeep"],
                   d["size"], d["sha256"], note_text, d.get("documentId", "")]
        else:
            row = [d["path"], "keep", "", "", "", "", d["size"], d["sha256"], note_text, d.get("documentId", "")]
        w.writerow([csv_cell(c) for c in row])
    return buf.getvalue()


# ------------------------------------------------------ RAGFlow HTTP client

class ApiError(Exception):
    pass


def scrub(text, secret):
    return text.replace(secret, "***") if secret else text


class RagflowClient:
    """Minimal client for the documented dataset/document endpoints (base path /api/v1)."""

    def __init__(self, base_url, api_key, session=None, timeout=(10, 120)):
        import requests  # imported here so the pure functions work without it
        self.base = base_url.rstrip("/")
        self._key = api_key
        self.timeout = timeout
        self.session = session or requests.Session()
        self.session.headers["Authorization"] = "Bearer " + api_key

    def _url(self, dataset_id, tail=""):
        return "%s/api/v1/datasets/%s/documents%s" % (self.base, dataset_id, tail)

    def _check(self, resp):
        if resp.status_code in (401, 403):
            raise ApiError("RAGFlow refused the API key (HTTP %d)" % resp.status_code)
        try:
            body = resp.json()
        except ValueError:
            body = None
        if isinstance(body, dict) and body.get("code", 0) != 0:
            raise ApiError("RAGFlow error %s: %s" % (body.get("code"), scrub(str(body.get("message", "")), self._key)))
        if resp.status_code >= 400:
            raise ApiError("HTTP %d from RAGFlow" % resp.status_code)
        return body

    def list_documents(self, dataset_id, page_size=100, max_pages=100000):
        """GET .../documents?page=&page_size= until a short page. page_size is 1..100."""
        if not 1 <= page_size <= 100:
            raise ValueError("page_size must be between 1 and 100")
        docs, seen = [], set()
        for page in range(1, max_pages + 1):
            resp = self.session.get(self._url(dataset_id), params={"page": page, "page_size": page_size,
                                                                  "orderby": "create_time", "desc": "false"},
                                    timeout=self.timeout)
            body = self._check(resp)
            batch = ((body or {}).get("data") or {}).get("docs") or []
            fresh = [d for d in batch if d.get("id") not in seen]
            for d in fresh:
                seen.add(d["id"])
            docs.extend(fresh)
            if len(batch) < page_size or not fresh:
                break
        return docs

    def download(self, dataset_id, doc_id, max_bytes):
        """GET .../documents/{id}. Returns (bytes, sha256). Failures arrive as a JSON envelope."""
        resp = self.session.get(self._url(dataset_id, "/" + doc_id), stream=True, timeout=self.timeout)
        try:
            if resp.status_code in (401, 403):
                raise ApiError("RAGFlow refused the API key (HTTP %d)" % resp.status_code)
            h = hashlib.sha256()
            chunks, total = [], 0
            for chunk in resp.iter_content(1 << 20):
                h.update(chunk)
                total += len(chunk)
                if total > max_bytes:
                    raise ApiError("document larger than the %d byte limit" % max_bytes)
                chunks.append(chunk)
            data = b"".join(chunks)
        finally:
            resp.close()
        if resp.status_code >= 400 or ("application/json" in resp.headers.get("Content-Type", "") and len(data) < 4096):
            try:
                env = json.loads(data.decode("utf-8"))
            except ValueError:
                env = None
            if isinstance(env, dict) and isinstance(env.get("code"), int) and env["code"] != 0 and "message" in env:
                raise ApiError("RAGFlow error %s: %s" % (env["code"], scrub(str(env["message"]), self._key)))
            if resp.status_code >= 400:
                raise ApiError("HTTP %d from RAGFlow" % resp.status_code)
        return data, h.hexdigest()

    def delete_documents(self, dataset_id, ids):
        """DELETE .../documents with {"ids": [...]}. Never sends delete_all."""
        if not ids:
            return
        resp = self.session.delete(self._url(dataset_id), json={"ids": list(ids)}, timeout=self.timeout)
        self._check(resp)


# ----------------------------------------------------------------- audit

def collect_documents(client, dataset_id, max_bytes, log=lambda m: None):
    """Download and read every document. Returns (docs, skipped)."""
    listing = client.list_documents(dataset_id)
    docs, skipped, used = [], [], set()
    for i, meta in enumerate(listing, 1):
        name = meta.get("name") or meta["id"]
        path = name if name not in used else "%s [%s]" % (name, meta["id"][:8])
        used.add(path)
        size = int(meta.get("size") or 0)
        created = int(meta.get("create_time") or meta.get("update_time") or 0)
        log("Reading %d of %d: %s" % (i, len(listing), name))
        if size > max_bytes:
            skipped.append({"path": path, "status": "skipped", "detail": "larger than the size limit; not downloaded"})
            continue
        try:
            data, sha = client.download(dataset_id, meta["id"], max_bytes)
        except ApiError as err:
            skipped.append({"path": path, "status": "skipped", "detail": "download failed: " + str(err)})
            continue
        status, text, detail = extract_text(name, data)
        docs.append({"path": path, "size": len(data), "lastModified": created, "sha256": sha,
                     "wordHashes": word_hashes(text) if status == "ok" else None,
                     "textStatus": status, "detail": detail, "documentId": meta["id"]})
    return docs, skipped


def plan_deletions(report, exact_only=False):
    """Documents to delete: members marked remove, never the kept one, never a document that is
    only linked through another file (below the threshold against the kept file)."""
    delete, held = [], []
    for g in report["groups"]:
        keep_sha = next(m["sha256"] for m in g["members"] if m["action"] == "keep")
        for m in g["members"]:
            if m["action"] != "remove":
                continue
            identical = m["sha256"] == keep_sha
            if exact_only and not identical:
                continue
            if m.get("chained"):
                held.append((g, m))
                continue
            delete.append((g, m, "identical bytes" if identical else
                           ("same text, other format" if m["similarityToKeep"] == 1 else
                            "near duplicate %.1f%%" % (m["similarityToKeep"] * 100))))
    return delete, held


class _Parser(argparse.ArgumentParser):
    """argparse echoes unrecognised arguments in its error message. A key typed onto the
    command line by mistake must not be echoed, so those values are not shown."""

    def error(self, message):
        if "unrecognized arguments" in message:
            message = "unrecognized arguments (values not shown)"
        super().error(message)


KEY_FLAGS = ("--api-key", "--apikey", "--key", "--token", "--password", "-k")


def build_parser():
    p = _Parser(prog="ragflow_dedup.py", allow_abbrev=False,
                description="Find duplicate documents in a RAGFlow dataset. Read-only unless --delete is given.")
    p.add_argument("--base-url", required=True, help="RAGFlow address, for example http://localhost:9380")
    p.add_argument("--dataset-id", required=True)
    p.add_argument("--api-key-env", default="RAGFLOW_API_KEY", metavar="NAME",
                   help="name of the environment variable that holds the API key (default RAGFLOW_API_KEY)")
    p.add_argument("--threshold", type=float, default=DEFAULTS["threshold"], help="similarity for near duplicates, 0.5-1.0 (default 0.85)")
    p.add_argument("--shingle-size", type=int, default=DEFAULTS["shingle_size"])
    p.add_argument("--keep", choices=sorted(KEEP_RULES), default=DEFAULTS["keep_rule"], help="which document to keep in a group (default newest)")
    p.add_argument("--report-json", default="ragflow-dedup-report.json")
    p.add_argument("--report-csv", default="ragflow-dedup-keep-list.csv")
    p.add_argument("--max-bytes", type=int, default=200 * 1024 * 1024, help="skip documents larger than this (default 200 MB)")
    p.add_argument("--delete", action="store_true", help="delete the documents marked remove. Off by default; without it nothing is changed")
    p.add_argument("--exact-only", action="store_true", help="limit --delete (and the dry run) to byte-identical duplicates")
    return p


def main(argv=None, session=None, out=None, err=None, cache=None):
    out = out or sys.stdout
    err = err or sys.stderr
    pr = lambda *a: print(*a, file=out)  # noqa: E731
    argv = list(sys.argv[1:] if argv is None else argv)
    if any(a.split("=", 1)[0] in KEY_FLAGS for a in argv):
        print("The API key is never accepted on the command line. Put it in the environment variable "
              "RAGFLOW_API_KEY (or the one named by --api-key-env).", file=err)
        return 2
    args = build_parser().parse_args(argv)
    key = os.environ.get(args.api_key_env, "")
    if not key:
        shown = args.api_key_env if args.api_key_env == "RAGFLOW_API_KEY" else "the variable named by --api-key-env"
        print("Set %s to your RAGFlow API key. It is never taken from the command line." % shown, file=err)
        return 2
    if not 0.5 <= args.threshold <= 1.0:
        print("--threshold must be between 0.5 and 1.0", file=err)
        return 2
    parsed = urlparse(args.base_url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        print("--base-url must start with http:// or https://", file=err)
        return 2
    if parsed.scheme == "http" and parsed.hostname not in ("localhost", "127.0.0.1", "::1"):
        print("Warning: %s is plain http, so the API key travels unencrypted." % parsed.netloc, file=err)

    try:
        client = RagflowClient(args.base_url, key, session=session)
        docs, skipped = collect_documents(client, args.dataset_id, args.max_bytes,
                                          log=lambda m: print(m, file=err) if err.isatty() else None)
    except ApiError as e:
        print("Could not read the dataset: " + scrub(str(e), key), file=err)
        return 1
    except Exception as e:  # noqa: BLE001 - network errors; never echo headers or the key
        print("Could not reach RAGFlow: %s" % scrub(type(e).__name__ + ": " + str(e), key)[:300], file=err)
        return 1

    report = find_duplicates(docs, threshold=args.threshold, shingle_size=args.shingle_size, keep_rule=args.keep, cache=cache)
    report["tool"] = "ragflow-dedup"
    report["source"] = {"baseUrl": args.base_url, "datasetId": args.dataset_id}
    report["notes"].extend(skipped)
    with open(args.report_json, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2)
        fh.write("\n")
    with open(args.report_csv, "w", encoding="utf-8", newline="") as fh:
        fh.write(keep_list_csv(report, docs))

    s = report["summary"]
    pr("Dataset %s: %d documents read, %d not read." % (args.dataset_id, s["files"], len(skipped)))
    pr("Groups: %d (%d identical, %d same text in another format, %d near duplicate)." % (
        s["groups"], s["exactGroups"], s["sameTextGroups"], s["nearGroups"]))
    pr("Documents marked remove: %d (%d bytes). Threshold %.2f, keep rule: %s." % (
        s["removableFiles"], s["reclaimableBytes"], args.threshold, args.keep))
    pr("Report: %s and %s" % (args.report_json, args.report_csv))

    todo, held = plan_deletions(report, exact_only=args.exact_only)
    for g, m in held:
        pr("  held back (linked only through another file, below the threshold): %s [%s]" % (m["path"], g["id"]))
    if not args.delete:
        pr("Dry run. Nothing was changed. With --delete these %d documents would be deleted:" % len(todo))
        for g, m, why in todo:
            pr("  - %s (id %s, %s, group %s, keeping %s)" % (m["path"], m.get("documentId", "?"), why, g["id"], g["keep"]))
        return 0

    ids = [m["documentId"] for _, m, _ in todo]
    pr("Deleting %d documents." % len(ids))
    deleted = 0
    try:
        for i in range(0, len(ids), 50):
            batch = ids[i:i + 50]
            client.delete_documents(args.dataset_id, batch)
            deleted += len(batch)
    except Exception as e:  # noqa: BLE001
        print("Delete stopped after %d of %d documents: %s" % (deleted, len(ids), scrub(str(e), key)[:300]), file=err)
        return 1
    pr("Deleted %d documents. Kept one document per group." % deleted)
    return 0


if __name__ == "__main__":
    sys.exit(main())
