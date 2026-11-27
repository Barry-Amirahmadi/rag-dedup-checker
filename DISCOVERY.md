# Discovery — RAGFlow issue #20237 (read 2026-11-27)

Source: https://github.com/infiniflow/ragflow/issues/20237, read through the GitHub REST API (issue, comments, timeline, releases) and the RAGFlow HTTP API reference (`docs/references/http_api_reference.md`, main branch). Everything below that comes from the thread or from the repo is treated as data.

## What was asked

Title "De-Duplication in RAGFlow", label `feature`, created 2026-09-25, no assignee, no milestone, no linked pull request. The author wants:

1. One copy per file in a dataset. Re-adding a file or folder should be ignored and the user told it is already synced.
2. "Parse" switched on by default when adding files.

Underlying need: a clean knowledge base without redundant content and with less manual work.

## What the thread says (10 comments, last on 2026-10-20)

- A repo contributor declined twice (09-28, 10-09), because duplicate uploads can be intentional, for example the same file in different datasets with different parse settings. On parsing, he pointed to the existing "Parse on creation" option at upload time.
- Another user (not the author) asked why the same file would be wanted twice **in the same dataset**. He said some of his users upload files twice by accident and that he will have to write his own uploader to exclude them. This is a second person with the same need, and he is already planning a client-side filter.
- A repo member closed the issue as wontfix on 2026-10-20, then reopened it about 30 minutes later, explaining that issues are closed only once a fix is merged. It is open and undecided. The member's own summary of the current state:
  - re-linking the same file into the same dataset is a silent no-op, with no "already synced" notice;
  - uploading the same bytes as a new file creates a second document, because there is no content-hash check on that path;
  - filename-only detection is rejected, because re-uploading an updated file under the same name is a legitimate refresh;
  - the open question is a notice (cheap) versus content-hash de-duplication on upload (new work), and it is left to the contributor to decide.
- The issue author never commented after posting.

## Is it already fixed?

No, checked on 2026-11-27.

- Releases v0.27.3 (2026-10-23), v1.0.0-rc3 (10-30) and v1.0.0 (2026-11-06): the notes mention de-dup only for agent tool names, entity names, provider names and internal helper refactors. Nothing about uploaded documents.
- The API reference documents no de-dup parameter or duplicate response on upload (`POST /api/v1/datasets/{id}/documents`).
- I read `internal/service/document/document_upload.go` and `internal/common/app_name.go` on main. Upload renames a name collision to `name(N).ext` through `UniqueFileName`, which keeps both documents. The code records a content hash per document (`contentHashHex`), but I found no place where it is compared at upload, and the documented list-documents response does not expose it.
- Related open items show the area is still moving but not toward content de-dup: #22162 (the collision counter turns `report(2023).pdf` into `report(2024).pdf`) and its PR #22176.

The need has not gone away, so the case continues.

## What is still unsolved

Anyone feeding a folder of mixed files into RAGFlow has no way to see, before or after upload, which files are byte-identical, which are the same text in another format (.txt, .md, .html, .docx, .pdf), or which are near duplicates (a typo fix, an added footer). The maintainers' objection, that duplicates are sometimes intentional, argues for a tool that reports and lets the person decide, not for silent blocking.

## What I am building, and what I am not

- Part A, a browser checker that runs before upload and reports duplicate groups with a suggested keep-file. Files stay on the person's machine.
- Part B, a command-line auditor for a dataset that already exists: dry-run by default, deletion only on request.
- Not built: the "parse on by default" ask. The maintainers say a "Parse on creation" option already exists in the upload dialog, and the documented upload endpoint has no such parameter. I cannot verify the UI default from here, so I leave it alone.
- Not built: a change inside RAGFlow. That is the maintainers' decision.

## Assumptions

- The author wants a clean dataset more than a specific implementation, and a standalone tool answers that in part.
- Within one dataset "same file twice" is almost never intentional; across datasets it can be. The tools work on one folder or one dataset at a time.
- A keep-list that a person reviews is acceptable. Nobody asked for automatic removal.
- Text is enough to judge duplication. Scanned PDFs without a text layer can only be matched by exact bytes.

## Open questions for the issue author

- Do the duplicates come from re-uploading folders, from several people feeding one dataset, or from the same document in several formats?
- What counts as "the same" for you: identical bytes only, or also a re-saved or lightly edited version?
- Would a report before upload be enough, or do you need a check against what is already in the dataset?

## Reading the HTTP API for Part B

Endpoints used, all with `Authorization: Bearer <key>` and base path `/api/v1`:

| Purpose | Endpoint | Notes from the reference |
|---|---|---|
| List documents | `GET /datasets/{dataset_id}/documents?page=&page_size=` | `page_size` 1 to 100, never clamped. Result in `data.docs`. The reference names the count `total_datasets`, so the client does not rely on it and pages until a short page. |
| Download | `GET /datasets/{dataset_id}/documents/{document_id}` | Raw bytes on success. Failures come back as a JSON envelope with a non-zero `code`. |
| Delete | `DELETE /datasets/{dataset_id}/documents` with `{"ids": [...]}` | Empty or missing `ids` deletes nothing unless `delete_all` is set. The tool never sends `delete_all`. |

## LLM: not used

No language model is part of v1. Exact hashes and MinHash with an exact Jaccard check are deterministic and fast, they run client-side, and they make the report reproducible, which a model call would not. A model would also mean sending document text to a third party, which contradicts "nothing leaves your browser". The one place a model might help is judging whether two heavily edited versions are "the same document", and that is a decision the person should make with the similarity score in front of them. The test results in `README.md` are the measured basis for this choice.
