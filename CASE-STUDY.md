# Case study: keeping duplicates out of a RAG knowledge base

*Draft written 2026-11-27. Status: built and tested on synthetic data; not yet delivered to the person who asked.*

## Problem

A RAGFlow user maintaining a team knowledge base posted a feature request on the project's public issue tracker. When they add a file or a folder that is already in a dataset, RAGFlow adds a second copy. They wanted one copy per file, a notice when identical content is uploaded again, and parsing switched on by default because every added file needs it. What they needed underneath was a clean knowledge base without redundant content, and less manual work to keep it that way.

Redundant documents matter in retrieval: the same passage can come back several times and crowd out other results, and every copy costs embedding and storage.

## Discovery

I read the whole thread (10 comments), the release notes up to v1.0.0, the HTTP API reference and the upload code on the main branch.

- The maintainers declined twice, giving a reasonable argument: duplicates can be intentional, for example the same file in two datasets with different parse settings. A repo member closed the issue as declined and reopened it about half an hour later, saying issues are closed only once a fix is merged. It is open and undecided.
- A second user in the thread asked why anyone would want the same file twice in one dataset. He said some users upload files twice by accident and that he would write his own uploader to exclude them. The need is real, and someone else is already planning a client-side filter.
- A repo member summarised the current behaviour: re-linking a file to the same dataset is a silent no-op with no notice; uploading the same bytes as a new file creates a second document; filename-only checks would break the legitimate case of re-uploading an updated file under the same name.
- I checked the three most recent releases: nothing on duplicate documents. The upload code renames a name collision to `name(N).ext` and keeps both. It records a content hash per document, but I found no place where the hash is compared at upload.
- The "parse by default" request was answered by pointing to an existing "Parse on creation" option. I could not verify the default from outside the application, so I left that part alone.

Conclusion: the need remained, a change inside RAGFlow was not going to come soon, and the maintainers' objection pointed to a design: report and let people decide, instead of silently blocking.

## Solution

One algorithm, two front ends.

**A browser checker (the core).** A static page: choose a folder or files, and it groups identical files (SHA-256), the same text in another format, and lightly edited copies (word shingles, MinHash to find candidates, exact Jaccard similarity to decide, union-find to group). It suggests one file to keep per group by a stated rule, lets the user override, and exports a keep-list CSV and a JSON report. It reads plain text, Markdown, HTML, CSV, JSON, PDF and DOCX. Nothing is uploaded: the page has no server, and its security policy allows network access only to the CDN that serves two pinned, hash-checked reader libraries.

**A command-line auditor for a dataset that already exists.** It lists a dataset's documents through RAGFlow's documented API, downloads them, applies the same logic and writes the same report. It is read-only by default, prints a dry run, and deletes only on `--delete`, with an `--exact-only` mode, a hold-back for documents that are linked to a group only through another file, and the API key taken from an environment variable only.

Design choices that follow from the discovery: names are never used to decide, so updated files with the same name survive; groups are suggestions; no language model, because exact hashing and a measured similarity were enough and sending document text to a model would break the privacy promise.

**Verification, on a synthetic corpus.** I generated 65 invented files (35 distinct documents: identical copies, the same text in .txt, .md, .html, .docx and .pdf, edited copies, and look-alike documents that must stay apart) and recorded the true groups before measuring anything. At the default 0.85 threshold, on pairs that are not byte-identical: precision 1.000 and recall 0.962 in the headless-browser run over all 65 files (25 correct, 0 wrong, 1 missed). The one miss is a heavily edited copy that scores 0.810. The closest look-alike pair scores 0.799, so the margin between the two is thin, and the write-up says so. All 55 automated tests pass (24 algorithm, 11 headless-browser, 20 auditor against a mock). The auditor was tested against a mock of the documented endpoints, not a live RAGFlow.

## Deployment

Not deployed yet. The browser checker is a static folder (`index.html` and `src/`) that any static host can serve; a public URL has not been created. The auditor is a single Python file. Nothing has been posted or sent to anyone.

## Outcome

**Not yet delivered.** No one has used the tool, so there are no usage or satisfaction results to report. The only measurements are the synthetic-corpus numbers above. Whether it helps depends on how real duplicates look in the original user's documents, which is unknown.

## Next

- Publish the page and share it as a comment on the issue, offering to adapt it to how the duplicates arrive (re-uploaded folders, several contributors, mixed formats).
- If the person replies: run it on their kind of documents with their consent, then measure how many duplicates it finds and whether its keep suggestions were right.
- Test the auditor against a live RAGFlow instance, and handle whatever differs from the documentation.
- Decide whether a check against what is already in a dataset, before upload, is worth building; the current page checks only the files you give it.
