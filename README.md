# RAG duplicate checker

Find identical, re-saved and lightly edited copies of documents **before** they go into a RAG knowledge base such as RAGFlow, and get a suggested file to keep in each group plus a keep-list you can export.

It started from a public feature request, [infiniflow/ragflow#20237](https://github.com/infiniflow/ragflow/issues/20237): re-adding a file or folder to a dataset creates a second copy, and there is no notice. The maintainers have not decided whether RAGFlow will do this itself, so this is a stand-alone check that works with RAGFlow or any other tool. Background is in [DISCOVERY.md](DISCOVERY.md).

> **Tested on a synthetic corpus only.** All numbers below come from 65 invented files that I generated for this purpose. Nobody has used the tool on a real knowledge base yet, and the command-line auditor has been tested against a mock of RAGFlow's API, **not a live RAGFlow instance**.

Two parts, one algorithm:

| Part | What it is | Status |
|---|---|---|
| A. Browser checker | `index.html` plus `src/*.js`, static, no build step, no server | built and tested |
| B. Dataset auditor | `ragflow_dedup.py`, a command-line tool for a dataset that already exists | built and tested against a mock only |

## Try the browser checker

The page is a static folder: `index.html` and `src/`. Any static host works, for example GitHub Pages. Hosted copy: https://barry-amirahmadi.github.io/rag-dedup-checker/

To run it on your own machine, serve the folder (module scripts do not load from `file://`):

```
node tools/serve.mjs          # then open http://127.0.0.1:8080/
# or: python -m http.server 8080
```

1. Choose a folder (subfolders included) or individual files. You can pick more than once; each pick is added.
2. Set the similarity threshold (default 0.85) and the rule that suggests which file to keep. Open **Advanced** to change the shingle size.
3. Review the groups. Each shows its members with size, date and similarity to the kept file. Click another radio button to keep a different file.
4. Export the **keep-list CSV** (one row per file, `action` = `keep` or `remove`; upload the rows marked `keep`) or the **full report as JSON**.

The page never deletes or changes your files. CSV cells that begin with `=`, `+`, `-` or `@` get a leading apostrophe so a spreadsheet does not run them as formulas.

## Privacy

- The page reads the files you choose inside your browser and has no server to send them to.
- It enforces this with a Content-Security-Policy: scripts only from the page itself and `blob:`, network access only to `https://cdnjs.cloudflare.com`, no forms, no frames.
- The only thing it fetches is the PDF reader (pdf.js 4.10.38) and the DOCX reader (mammoth.js 1.11.0), and only when you choose a PDF or DOCX file. Both are pinned to an exact version and checked against a SHA-512 hash before they run.
- Checked in the headless-browser test: after loading the page and reading all 65 files, it had made 14 requests, every one a GET with no body; the only ones to another host were the three pinned library files. A deliberately wrong hash is refused by the browser.

## How it works

1. **Identical files:** the same SHA-256 of the bytes, whatever the name.
2. **Text:** PDF (pdf.js), DOCX (mammoth.js), HTML (script, style and head dropped), Markdown (link text kept, URLs dropped), JSON (keys and values, so pretty and minified match), CSV, TSV and plain text are turned into words: Unicode NFKC, lower case, letters and digits only.
3. **Fingerprint:** every run of 3 consecutive words becomes a 32-bit hash (a shingle); a 256-value MinHash signature summarises the set.
4. **Candidates:** LSH banding over the signatures picks likely pairs without comparing every pair. Banding is chosen so a pair exactly at the threshold is a candidate with probability at least 0.995.
5. **Decision:** each candidate pair is checked with the exact Jaccard similarity of the two shingle sets; it counts at or above the threshold.
6. **Groups:** union-find over identical-byte matches and verified pairs. A group is labelled *identical*, *same text in another format* (similarity exactly 1) or *near duplicate*. A member that joined only through another file and scores below the threshold against the kept file is flagged.
7. **Keep suggestion:** newest modified date (default), oldest, largest, or shortest path, with fixed tie-breaks so the output is the same on every run.

File names and folders are never used to decide. A file re-uploaded under the same name with new content stays separate.

## Command-line auditor for an existing RAGFlow dataset

`ragflow_dedup.py` is written for Python 3.9+ (tested on 3.13) and needs `requests`. It lists the documents of one dataset, downloads them, runs the same logic, writes the same report, and can delete duplicates.

```
export RAGFLOW_API_KEY=...        # the key is read from the environment only
python ragflow_dedup.py --base-url http://localhost:9380 --dataset-id <dataset id>
```

- **Read-only by default.** It prints the groups and a dry-run list ("with --delete these N documents would be deleted") and writes `ragflow-dedup-report.json` and `ragflow-dedup-keep-list.csv`.
- **`--delete`** removes exactly the documents listed in the dry run and keeps one per group. It uses `DELETE /api/v1/datasets/{id}/documents` with explicit `ids` in batches of 50 and never sends `delete_all`.
- **`--exact-only`** narrows both the dry run and `--delete` to byte-identical copies. Use it first.
- A document that is linked into a group only through another file, and scores below the threshold against the kept file, is **held back** and never deleted.
- The API key is never accepted as an argument (`--api-key` is refused without echoing it), never printed, and never written to a report. Plain `http://` to a non-local host prints a warning.
- Other options: `--threshold`, `--shingle-size`, `--keep newest|oldest|largest|shortest`, `--report-json`, `--report-csv`, `--max-bytes`, `--api-key-env NAME` (the name of the variable, not the key).
- Endpoints used, from RAGFlow's HTTP API reference (read 2026-11-27): list documents, download document, delete documents.
- **Limits:** PDFs are matched on exact bytes only (the standard library cannot read PDF text). DOCX is read with `zipfile`. The pure-Python MinHash is slow: the 65-file corpus takes a few seconds.

**Tested against a mock, not a live RAGFlow instance.** `tests/mock_ragflow.py` implements the three documented endpoints, including pagination limits, bearer authentication and error envelopes. A live server may differ in ways the documentation does not show.

## Test results

Run on 2026-11-27 (Windows 10) with Node 24.20.0, Python 3.13.14 and the Playwright Chromium headless shell (build 1243). **55 tests, 55 passed, 0 failed.**

| Suite | Command | Passed / total |
|---|---|---|
| Algorithm and extraction, Node | `node --test tests/dedup.test.mjs` | 24 / 24 |
| Headless browser, real pdf.js and mammoth.js | `node tests/browser.test.mjs` | 11 / 11 |
| Dataset auditor against the mock, Python | `python -m unittest discover -s tests -p "test_*.py"` | 20 / 20 |

### The corpus

`samples/` holds 65 files from 35 distinct synthetic documents (31 .txt, 15 .md, 8 .html, 2 .json, 6 .docx, 3 .pdf), made by `tools/make_corpus.py` with a fixed seed. Text files run from about 340 to 760 whitespace-separated tokens, mean about 580. `samples/truth.json` records the true groups: 5 identical-copy groups, 6 same-text-different-format groups, 12 edited-copy groups (2 light, 9 medium, 1 heavy) and 12 singletons. Edits are applied by rule (typos, header and footer added, two sections swapped, sentences rewritten) and truth is set by that intent, not by any similarity score. It also holds the hard negatives: 30 pairs of different documents on the same topic, 3 "sibling" pairs (same structure, other organisation, numbers and times), and two different files with the same file name.

The Node tests read the 56 text files; the 9 PDF and DOCX files go through the browser test.

### Precision and recall at the default threshold (0.85)

Counted over pairs of files, ignoring byte-identical pairs (which hashing finds trivially), so this is the hard part: same text in another format, and edited copies.

| Run | Files | Precision | Recall | Counts |
|---|---|---|---|---|
| Node, text files | 56 | **1.000** | **0.952** | 20 correct, 0 wrong, 1 missed |
| Browser, all files incl. PDF and DOCX | 65 | **1.000** | **0.962** | 25 correct, 0 wrong, 1 missed |
| Python against the mock (no PDF) | 62 | **1.000** | **0.957** | 22 correct, 0 wrong, 1 missed |

Counting all pairs including identical copies: precision 1.000, recall 0.969 (Node). 18 of 19 truth groups were recovered exactly. The target was at least 0.9 for both, and it was met.

The one miss is the heavy edit: a handbook with 6 typos, a header, a footer and 2 rewritten sentences, which scores **0.810** against its original, below 0.85. That is a limit of the threshold, not a bug.

### Not merged, as required

| Pair type | Pairs | Highest similarity |
|---|---|---|
| Same file name, different content | 1 | 0.219 |
| Same topic, different document | 30 | 0.252 |
| Sibling: same structure, other organisation and numbers | 3 | **0.799** |

None share a group at 0.85. The siblings are the close call, and the heavy edit above sits at 0.810, only 0.011 higher. No threshold separates "heavily edited copy" from "regional variant" on similarity alone, so read the score before you skip a file.

### Threshold sweep (Node corpus, non-identical pairs)

| Threshold | 0.5 | 0.6 | 0.7 | 0.8 | **0.85** | 0.9 | 0.95 | 1.0 |
|---|---|---|---|---|---|---|---|---|
| Precision | 0.677 | 0.677 | 0.677 | 1.000 | **1.000** | 1.000 | 1.000 | 1.000 |
| Recall | 1.000 | 1.000 | 1.000 | 1.000 | **0.952** | 0.857 | 0.667 | 0.381 |

At 0.8 both are 1.0 on this corpus, but the margin is the 0.011 above, so I kept the specified default of 0.85 rather than tuning to this data.

### Other checks

- **Exact groups:** the 4 byte-identical groups among the text files are found exactly (SHA-256 also matches the generator's record); the browser run finds the fifth, a pair of identical DOCX files.
- **Determinism:** two runs give byte-identical JSON; shuffling the input order changes nothing.
- **LSH versus every pair:** at thresholds 0.5, 0.7, 0.85, 0.95 and 1.0 the grouped output is identical to comparing every pair.
- **MinHash accuracy:** on 42 pairs with exact similarity of at least 0.3, mean absolute error 0.013, maximum 0.072 (256 permutations).
- **Same answers everywhere:** the browser run and the Node run give the same groups on the text files; the Python auditor gives the same groups and similarity scores as Node on the same files, and the first 12 MinHash values of a test sentence equal the JavaScript ones.
- **Auditor against the mock:** listing paginates; downloaded bytes equal the originals; the dry run sends no DELETE; `--delete` removes exactly the non-kept documents and leaves one per group; `--exact-only` removes only byte-identical copies; a chained member is held back; the key does not appear in output or reports.
- **Headless browser:** zero console errors, zero exceptions, zero failed requests across the whole session; the file picker was automated (the folder input accepted the `samples/` folder); no horizontal overflow at 375 px and 1280 px; export and settings work.
- **Speed:** grouping 2,000 synthetic documents of about 560 words took 1.2 s in Node (one run, file reading and hashing not included). The browser and a real folder will be slower.

## Limits

- Everything above is synthetic. Real documents have tables, scans, boilerplate and layout that these do not.
- Word shingles are sensitive to how much changed, not to what. By arithmetic, with 3-word shingles, about 15 scattered word edits in a 570-word document (under 3 percent of the words) put a copy near 0.85. Lower the threshold to catch more heavily edited copies, and expect more look-alikes.
- A scanned PDF with no text layer can only be matched by exact bytes. pdf.js sometimes splits or joins words at line ends and in multi-column layouts. DOCX is read as raw text by mammoth; I did not test tables, text boxes or tracked changes. PDFs here were simple generated files.
- The browser holds files in memory. Files over 300 MB are skipped. Only Chrome (headless) was tested; Firefox and Safari were not.
- Some duplicates are intentional, for example the same file in two datasets with different parse settings. A group is a suggestion for a person to review.
- This does not solve the second ask in the issue, "parse by default", and it cannot show a notice inside RAGFlow.
- No language model is used. Exact hashing and a measured similarity were enough on this corpus, and sending document text to a model would break the privacy promise.

## Files

```
index.html            the page
src/dedup.js          the algorithm (pure ES module; runs in browsers and Node)
src/extract.js        text extraction (txt, md, html, csv, tsv, json; pdf and docx via injected libraries)
src/loaders.js        pinned, hash-checked loading of pdf.js and mammoth.js
src/app.js, style.css the page
ragflow_dedup.py      command-line auditor (stdlib + requests)
tools/make_corpus.py  seeded generator for samples/ and samples/truth.json
tools/serve.mjs       local static server
tools/analyze_folder.mjs   run the algorithm on a folder from the command line (text files only)
samples/              65 synthetic files + truth.json
tests/                Node, browser and Python tests; running them writes the measured numbers to tests/results/*.json
DISCOVERY.md, CASE-STUDY.md   background and write-up
```

To regenerate the corpus: `python tools/make_corpus.py` (the same seed gives the same files).
