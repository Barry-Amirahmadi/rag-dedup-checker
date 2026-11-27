"""Tests for ragflow_dedup.py against the local mock (tests/mock_ragflow.py).
Run from the case folder:  python -m unittest discover -s tests -p "test_*.py" -v

These tests use a mock of the documented endpoints. They do not touch a live RAGFlow.
"""
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
import ragflow_dedup as rd  # noqa: E402
from mock_ragflow import MockRagflow  # noqa: E402

SAMPLES = ROOT / "samples"
TRUTH = json.loads((SAMPLES / "truth.json").read_text(encoding="utf-8"))
KEY = "mock-key-0123456789"
SIG_CACHE = {}  # reused between runs: signatures depend only on content


def flat(rel):
    """RAGFlow dataset document names are flat; folders become a double underscore."""
    return rel.replace("/", "__")


def unflat(name):
    return name.replace("__", "/")


def dataset_docs(only=None):
    out = []
    for i, rel in enumerate(sorted(TRUTH["files"])):
        if only and not only(rel):
            continue
        out.append(("doc-%03d" % i, flat(rel), TRUTH["files"][rel]["mtime_ms"], (SAMPLES / rel).read_bytes()))
    return out


def is_native(rel):
    return rd.extension_of(rel) in rd.NATIVE_EXTENSIONS


def new_session():
    s = requests.Session()
    s.trust_env = False  # a system proxy must not intercept the localhost mock
    return s


def run_cli(args, mock_url, env_key=KEY, extra_env=None, cwd=None):
    """Run main() in-process and capture its output. Returns (code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    env_before = dict(os.environ)
    try:
        if env_key is None:
            os.environ.pop("RAGFLOW_API_KEY", None)
        else:
            os.environ["RAGFLOW_API_KEY"] = env_key
        os.environ.update(extra_env or {})
        old = os.getcwd()
        os.chdir(cwd or tempfile.gettempdir())
        try:
            code = rd.main(["--base-url", mock_url] + args, session=new_session(), out=out, err=err, cache=SIG_CACHE)
        finally:
            os.chdir(old)
    finally:
        os.environ.clear()
        os.environ.update(env_before)
    return code, out.getvalue(), err.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        self.mock = MockRagflow(api_key=KEY)
        self.url = self.mock.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.mock.stop)

    def cli(self, dataset, extra=None, **kw):
        rj = os.path.join(self.tmp.name, "r.json")
        rc = os.path.join(self.tmp.name, "r.csv")
        code, out, err = run_cli(["--dataset-id", dataset, "--report-json", rj, "--report-csv", rc] + (extra or []), self.url, **kw)
        report = json.loads(Path(rj).read_text(encoding="utf-8")) if os.path.exists(rj) else None
        return code, out, err, report


class TestClient(Base):
    def test_list_documents_paginates_and_returns_every_document(self):
        self.mock.add_dataset("ds", dataset_docs())
        c = rd.RagflowClient(self.url, KEY, session=new_session())
        docs = c.list_documents("ds", page_size=7)
        self.assertEqual(len(docs), len(TRUTH["files"]))
        self.assertEqual(len({d["id"] for d in docs}), len(docs))
        pages = [call for call in self.mock.calls if call[0] == "GET"]
        self.assertGreater(len(pages), 5)  # 65 documents at 7 per page
        self.assertEqual(len(c.list_documents("ds", page_size=100)), len(TRUTH["files"]))
        with self.assertRaises(ValueError):
            c.list_documents("ds", page_size=101)

    def test_download_returns_the_exact_bytes(self):
        docs = dataset_docs()
        self.mock.add_dataset("ds", docs)
        c = rd.RagflowClient(self.url, KEY, session=new_session())
        for doc_id, name, _, data in docs:
            got, sha = c.download("ds", doc_id, 10 ** 8)
            self.assertEqual(got, data)
            self.assertEqual(sha, hashlib.sha256(data).hexdigest())
            self.assertEqual(sha, TRUTH["files"][unflat(name)]["sha256"])

    def test_error_envelopes_become_api_errors(self):
        self.mock.add_dataset("ds", dataset_docs()[:2])
        c = rd.RagflowClient(self.url, KEY, session=new_session())
        with self.assertRaisesRegex(rd.ApiError, "Document not found"):
            c.download("ds", "nope", 10 ** 6)
        with self.assertRaisesRegex(rd.ApiError, "don't own the dataset"):
            c.list_documents("other-dataset")
        bad = rd.RagflowClient(self.url, "wrong-key", session=new_session())
        with self.assertRaisesRegex(rd.ApiError, "refused the API key"):
            bad.list_documents("ds")

    def test_delete_sends_ids_and_never_delete_all(self):
        docs = dataset_docs()[:5]
        self.mock.add_dataset("ds", docs)
        c = rd.RagflowClient(self.url, KEY, session=new_session())
        c.delete_documents("ds", [docs[0][0], docs[1][0]])
        c.delete_documents("ds", [])  # nothing sent
        self.assertEqual(self.mock.delete_bodies, [{"ids": [docs[0][0], docs[1][0]]}])
        self.assertEqual(self.mock.deleted, [docs[0][0], docs[1][0]])


class TestAudit(Base):
    def test_native_files_match_the_node_implementation(self):
        """Same corpus through the API and through tools/analyze_folder.mjs: same groups and scores."""
        self.mock.add_dataset("ds", dataset_docs(only=is_native))
        code, out, err, py = self.cli("ds")
        self.assertEqual(code, 0, err)
        nodejs = subprocess.run(["node", str(ROOT / "tools" / "analyze_folder.mjs"), str(SAMPLES), "--json",
                                 os.path.join(self.tmp.name, "node.json")], capture_output=True, text=True)
        self.assertEqual(nodejs.returncode, 0, nodejs.stderr)
        js = json.loads(Path(self.tmp.name, "node.json").read_text(encoding="utf-8"))

        def norm(report, native_only):
            groups = []
            for g in report["groups"]:
                members = [(unflat(m["path"]), m["action"], round(m["similarityToKeep"], 4)) for m in g["members"]
                           if not native_only or is_native(unflat(m["path"]))]
                if len(members) > 1:
                    groups.append((g["kind"], unflat(g["keep"]), tuple(sorted(members))))
            return sorted(groups)

        self.assertEqual(norm(py, True), norm(js, True))
        self.assertGreater(len(py["groups"]), 10)

    def test_minhash_signature_equals_the_javascript_one(self):
        text = "The quick brown fox jumps over the lazy dog while the cat watches quietly from the garden wall"
        script = ("import {wordHashes, shingleHashes, permSeeds, minhashSignature} from './src/dedup.js';"
                  "const s = shingleHashes(wordHashes(%s), 3);"
                  "console.log(JSON.stringify({n: s.length, first: Array.from(s).slice(0, 5), sig: Array.from(minhashSignature(s, permSeeds(256, 0x5eed1234))).slice(0, 12)}))" % json.dumps(text))
        res = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(res.returncode, 0, res.stderr)
        js = json.loads(res.stdout)
        sh = rd.shingle_hashes(rd.word_hashes(text), 3)
        self.assertEqual(js["n"], len(sh))
        self.assertEqual(js["first"], sorted(sh)[:5])
        self.assertEqual(js["sig"], rd.minhash_signature(sh, rd.perm_seeds(256, 0x5EED1234))[:12])

    def test_report_against_truth_on_files_python_can_read(self):
        """Python reads text formats and DOCX; PDF is matched on exact bytes only."""
        keep = lambda rel: not rel.endswith(".pdf")  # noqa: E731
        self.mock.add_dataset("ds", dataset_docs(only=keep))
        code, out, err, rep = self.cli("ds")
        self.assertEqual(code, 0, err)
        by_doc = {}
        for rel, f in TRUTH["files"].items():
            if keep(rel):
                by_doc.setdefault(f["doc_id"], []).append(rel)
        truth_groups = [g for g in by_doc.values() if len(g) > 1]

        def pairs(groups):
            s = set()
            for g in groups:
                g = sorted(g)
                s.update((a, b) for i, a in enumerate(g) for b in g[i + 1:])
            return s

        pred = pairs([[unflat(m["path"]) for m in g["members"]] for g in rep["groups"]])
        tru = pairs(truth_groups)
        sha = {r: f["sha256"] for r, f in TRUTH["files"].items()}
        non_identical = lambda p: sha[p[0]] != sha[p[1]]  # noqa: E731
        pn, tn = {p for p in pred if non_identical(p)}, {p for p in tru if non_identical(p)}
        tp = len(pn & tn)
        precision, recall = tp / len(pn), tp / len(tn)
        print("\n# python audit (%d documents, no PDF): near/format precision %.3f recall %.3f (tp %d, fp %d, fn %d)" % (
            rep["summary"]["files"], precision, recall, tp, len(pn) - tp, len(tn) - tp))
        self.assertGreaterEqual(precision, 0.9)
        self.assertGreaterEqual(recall, 0.9)
        self.assertEqual(len(pn - tn), 0)
        self.assertEqual(rep["summary"]["filesWithoutText"], 0)

    def test_pdf_is_exact_match_only(self):
        docs = [d for d in dataset_docs() if d[1].endswith(".pdf")]
        pdf = docs[0]
        self.mock.add_dataset("ds", [pdf, ("copy-1", "copy of " + pdf[1], pdf[2] + 5, pdf[3])])
        code, out, err, rep = self.cli("ds")
        self.assertEqual(code, 0, err)
        self.assertEqual(rep["summary"]["exactGroups"], 1)
        self.assertEqual(rep["summary"]["filesWithoutText"], 2)
        self.assertTrue(all(n["status"] == "unsupported" for n in rep["notes"]))

    def test_dry_run_deletes_nothing(self):
        self.mock.add_dataset("ds", dataset_docs())
        n = len(self.mock.datasets["ds"])
        code, out, err, rep = self.cli("ds")
        self.assertEqual(code, 0, err)
        self.assertIn("Dry run. Nothing was changed.", out)
        self.assertIn("would be deleted", out)
        self.assertEqual(self.mock.deleted, [])
        self.assertEqual([c for c in self.mock.calls if c[0] == "DELETE"], [])
        self.assertEqual(len(self.mock.datasets["ds"]), n)
        self.assertTrue(Path(self.tmp.name, "r.json").exists() and Path(self.tmp.name, "r.csv").exists())

    def test_delete_removes_exactly_the_non_kept_documents(self):
        docs = dataset_docs()
        self.mock.add_dataset("ds", docs)
        id_of = {d[1]: d[0] for d in docs}
        code, out, err, rep = self.cli("ds", ["--delete"])
        self.assertEqual(code, 0, err)
        expected = {id_of[m["path"]] for g in rep["groups"] for m in g["members"] if m["action"] == "remove" and not m["chained"]}
        kept = {id_of[m["path"]] for g in rep["groups"] for m in g["members"] if m["action"] == "keep"}
        self.assertGreater(len(expected), 20)
        self.assertEqual(set(self.mock.deleted), expected)
        self.assertEqual(len(self.mock.deleted), len(set(self.mock.deleted)), "no document deleted twice")
        remaining = set(self.mock.datasets["ds"])
        self.assertEqual(remaining, set(id_of.values()) - expected)
        self.assertTrue(kept <= remaining, "every kept document is still there")
        for g in rep["groups"]:  # exactly one survivor per group
            self.assertEqual(sum(1 for m in g["members"] if id_of[m["path"]] in remaining), 1)
        self.assertTrue(all("ids" in b and b["ids"] and "delete_all" not in b for b in self.mock.delete_bodies))

    def test_exact_only_deletes_only_byte_identical_copies(self):
        docs = dataset_docs()
        self.mock.add_dataset("ds", docs)
        sha = {d[0]: TRUTH["files"][unflat(d[1])]["sha256"] for d in docs}
        code, out, err, rep = self.cli("ds", ["--delete", "--exact-only"])
        self.assertEqual(code, 0, err)
        self.assertGreater(len(self.mock.deleted), 0)
        keep_sha = {m["sha256"] for g in rep["groups"] for m in g["members"] if m["action"] == "keep"}
        for doc_id in self.mock.deleted:
            self.assertIn(sha[doc_id], keep_sha, "a deleted document has a byte-identical kept copy")
        # And the non-identical members of near groups are all still there.
        near_removed = [m for g in rep["groups"] for m in g["members"] if m["action"] == "remove" and m["sha256"] not in
                        {x["sha256"] for x in g["members"] if x["action"] == "keep"}]
        self.assertGreater(len(near_removed), 5)
        remaining = set(self.mock.datasets["ds"])
        self.assertEqual(len(self.mock.deleted), len(docs) - len(remaining))

    def test_keep_rule_decides_which_copy_survives(self):
        a = ("a", "old.txt", 1000, b"The same content in two files with enough words to make a shingle set here.")
        b = ("b", "new.txt", 2000, a[3])
        self.mock.add_dataset("ds", [a, b])
        code, out, err, rep = self.cli("ds", ["--delete", "--keep", "newest"])
        self.assertEqual((code, self.mock.deleted), (0, ["a"]))
        self.mock.add_dataset("ds", [a, b])
        self.mock.deleted.clear()
        code, out, err, rep = self.cli("ds", ["--delete", "--keep", "oldest"])
        self.assertEqual((code, self.mock.deleted), (0, ["b"]))

    def test_a_chained_member_is_held_back_not_deleted(self):
        words = ["w%03d" % i for i in range(200)]
        def variant(n_changed, tag):
            w = list(words)
            for i in range(n_changed):
                w[i] = "%s%03d" % (tag, i)
            return " ".join(w).encode()
        A = variant(0, "x")
        B = variant(12, "x")                      # 12 words changed vs A
        C = bytearray(B).decode().split(" ")
        for i in range(12, 24):
            C[i] = "y%03d" % i                    # 12 more words changed vs B
        C = " ".join(C).encode()
        self.mock.add_dataset("ds", [("a", "a.txt", 1000, A), ("b", "b.txt", 2000, B), ("c", "c.txt", 3000, C)])
        code, out, err, rep = self.cli("ds", ["--delete"])
        self.assertEqual(code, 0, err)
        self.assertEqual(len(rep["groups"]), 1)
        sims = {m["path"]: m["similarityToKeep"] for m in rep["groups"][0]["members"]}
        self.assertEqual(rep["groups"][0]["keep"], "c.txt")
        self.assertGreaterEqual(sims["b.txt"], 0.85)
        self.assertLess(sims["a.txt"], 0.85)
        self.assertEqual(self.mock.deleted, ["b"], "a.txt is linked only through b.txt and is held back")
        self.assertIn("held back", out)

    def test_duplicate_names_in_a_dataset_stay_distinct(self):
        d = b"identical text repeated for two documents that share one display name in this dataset"
        self.mock.add_dataset("ds", [("id-aaaaaaaa1", "same.txt", 1, d), ("id-bbbbbbbb2", "same.txt", 2, d)])
        code, out, err, rep = self.cli("ds")
        self.assertEqual(code, 0, err)
        self.assertEqual(rep["summary"]["files"], 2)
        self.assertEqual(rep["summary"]["exactGroups"], 1)


class TestSecrets(Base):
    def setUp(self):
        super().setUp()
        self.mock.add_dataset("ds", dataset_docs()[:3])

    def test_key_is_read_from_the_environment_only(self):
        for flag in (["--api-key", KEY], ["--api-key=" + KEY], ["--key", KEY]):
            err = io.StringIO()
            code = rd.main(["--base-url", self.url, "--dataset-id", "ds"] + flag, session=new_session(), out=io.StringIO(), err=err)
            self.assertEqual(code, 2)
            self.assertNotIn(KEY, err.getvalue())
        # A key typed as a stray argument, or as the env-var name, is not echoed either.
        with redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
            rd.main(["--base-url", self.url, "--dataset-id", "ds", KEY])
        self.assertNotIn(KEY, err.getvalue())
        code, out, err, _ = self.cli("ds", extra=["--api-key-env", KEY])
        self.assertEqual(code, 2)
        self.assertNotIn(KEY, err)
        self.assertEqual(self.mock.seen_auth, [], "no request was sent without a key")
        code, out, err, _ = self.cli("ds", env_key=None)
        self.assertEqual(code, 2)
        self.assertIn("RAGFLOW_API_KEY", err)

    def test_key_never_appears_in_output_or_reports(self):
        env = {k: v for k, v in os.environ.items() if "proxy" not in k.lower()}
        env["RAGFLOW_API_KEY"] = KEY
        env["NO_PROXY"] = "127.0.0.1"
        for key, expect in ((KEY, 0), ("wrong-" + KEY, 1)):
            env["RAGFLOW_API_KEY"] = key
            res = subprocess.run([sys.executable, str(ROOT / "ragflow_dedup.py"), "--base-url", self.url, "--dataset-id", "ds",
                                  "--report-json", os.path.join(self.tmp.name, "k.json"), "--report-csv", os.path.join(self.tmp.name, "k.csv")],
                                 capture_output=True, text=True, env=env)
            self.assertEqual(res.returncode, expect, res.stderr)
            self.assertNotIn(key, res.stdout + res.stderr)
            self.assertNotIn(KEY, res.stdout + res.stderr)
        self.assertNotIn(KEY, Path(self.tmp.name, "k.json").read_text(encoding="utf-8"))
        self.assertNotIn(KEY, Path(self.tmp.name, "k.csv").read_text(encoding="utf-8"))
        self.assertIn("refused the API key", res.stderr)

    def test_scrub_and_plain_http_warning(self):
        self.assertEqual(rd.scrub("token abc123 failed", "abc123"), "token *** failed")
        code, out, err, _ = self.cli("ds", extra=None)
        self.assertEqual(code, 0)
        self.assertNotIn("unencrypted", err)  # localhost needs no warning
        out2, err2 = io.StringIO(), io.StringIO()
        old = os.environ.get("RAGFLOW_API_KEY")
        os.environ["RAGFLOW_API_KEY"] = KEY
        try:
            rd.main(["--base-url", "http://rag.example.invalid:9380", "--dataset-id", "x"], session=new_session(), out=out2, err=err2)
        finally:
            if old is None:
                os.environ.pop("RAGFLOW_API_KEY", None)
            else:
                os.environ["RAGFLOW_API_KEY"] = old
        self.assertIn("unencrypted", err2.getvalue())
        self.assertNotIn(KEY, err2.getvalue())


class TestPureFunctions(unittest.TestCase):
    def test_csv_formula_guard_and_columns(self):
        self.assertEqual(rd.csv_cell("=1+1"), "'=1+1")
        self.assertEqual(rd.csv_cell("-x"), "'-x")
        self.assertEqual(rd.csv_cell(None), "")
        self.assertEqual(rd.CSV_HEADER[:9], ["path", "action", "group_id", "group_kind", "kept_path", "similarity_to_kept", "size_bytes", "sha256", "note"])

    def test_extraction_matches_the_javascript_rules(self):
        self.assertEqual(rd.tokenize(rd.html_to_text('<head><title>x</title></head><h1>Big &amp; small</h1><p>caf&#233; <b>bold</b>text&nbsp;here</p><script>var x</script>')),
                         ["big", "small", "café", "boldtext", "here"])
        self.assertEqual(rd.tokenize(rd.markdown_to_text("# Title\n\nSee [the **guide**](https://x.test/a?b=1) and ![logo](img.png).\n\n[ref]: https://x.test/ref\n")),
                         ["title", "see", "the", "guide", "and", "logo"])
        a = rd.json_to_text(json.dumps({"q": "How are you", "n": [1, 2], "ok": True, "z": None, "f": 2.0}, indent=2))
        self.assertEqual(rd.tokenize(a), ["q", "how", "are", "you", "n", "1", "2", "ok", "true", "z", "null", "f", "2"])
        self.assertEqual(rd.tokenize("CAFÉ Café café ﬁne ①"), ["café", "café", "café", "fine", "1"])
        self.assertEqual(rd.extract_text("a.png", b"x")[0], "unsupported")
        self.assertEqual(rd.extract_text("a.txt", b" \n -- ")[0], "empty")

    def test_find_duplicates_validates_input(self):
        with self.assertRaises(ValueError):
            rd.find_duplicates([], threshold=0)
        d = {"path": "a", "size": 1, "lastModified": 1, "sha256": "x", "wordHashes": None, "textStatus": "unsupported"}
        with self.assertRaisesRegex(ValueError, "Duplicate path"):
            rd.find_duplicates([d, dict(d)])


if __name__ == "__main__":
    unittest.main()
