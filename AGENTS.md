# Agent Instructions / Hermes + OpenClaw

Project: WeRead Archive Agent (personal local ebook workflow)

Command manuals live in `docs/guide/`; start from `docs/README.md`.

## Capture one book (quick path)

When the user gives a reader URL and asks to capture the book, run these steps in order from the repository directory. Go on only when `status` matches; otherwise follow "When to stop". Details and exceptions are in the Contract below.

| Step | Command | Go on when `status` is |
| --- | --- | --- |
| 1. Environment | `python wereadlab.py doctor --json` | `READY` |
| 2. Catalog | `python wereadlab.py catalog "URL" --json` | `CATALOG_READY`; `BOOK` is the folder of the returned `catalog_file` |
| 3. Queue | `python wereadlab.py queue init --catalog "BOOK/catalog.json" --json` | `QUEUE_READY` |
| 4. Pilot | `python wereadlab.py queue run --db "BOOK/chapters.sqlite" --limit 1 --json`, then `python wereadlab.py inspect "BOOK/chapters/0001.epub" --json` | `WORKER_PROGRESS`, and a captured chapter has real body text. Repeat while the first chapters are only front matter |
| 5. All chapters | `python wereadlab.py queue run --db "BOOK/chapters.sqlite" --limit 4 --until-done --json` | `CHAPTERS_FETCHED_PENDING_FULL_QA`; on `next_action: REVIEW_RISKS`, look at the listed chapters first |
| 6. Reading edition | `python wereadlab.py make-book "BOOK" --json` | `BOOK_FILES_READY_COMPLETENESS_UNVERIFIED` with an empty `problems` list |

- Add `--pdf` to step 6 only when the user wants a PDF. `PDF_COMPONENTS_MISSING` is returned before any work starts and lists the install commands for the Python in use; run them only if the user agrees.
- Steps 5 and 6 can outlast a tool-call time limit. Run them in the background; for step 5, poll `queue status --db "BOOK/chapters.sqlite" --json`. After an interruption, confirm the old process has ended and rerun the same command; finished chapters are kept. Never start a second worker for the same book.
- To resume, find the book by the title in `.local/library/*/catalog.json` and start at step 5. A request for progress only needs `queue status`.
- `login` waits for Enter in a terminal, so ask the user to run it and scan the code themselves.
- Finish with a short report: title, chapters done / total, the files in `BOOK/final/reading/`, `missing_source_images`, `plain_text_chapters` and `review_chapters` from step 6, and what was not checked against the web reader. Do not upload anything unless asked.

### When to stop

| Status or `reason_code` | What to do |
| --- | --- |
| `NEEDS_SETUP`, `LOGIN_REQUIRED` | Install what `doctor` reports missing, or ask the user to run `login` |
| `MANUAL_VERIFICATION_REQUIRED`, `ACCESS_RESTRICTED`, `WEB_UNAVAILABLE` | Stop this book and tell the user. Do not work around it |
| `IMAGE_ASSETS_INCOMPLETE` | Rerun step 5 once with `--retry-failed`. If it fails again, ask the user to look at that chapter in the web reader |
| `QUEUE_RETRY_REQUIRED` | Read the failed chapter's error first; use `--retry-failed` only when the cause is understood |
| `UPSTREAM_ERROR`, or any sudden failure | Run `health-check --book-dir <a finished book> --live --json`; stop on `HEALTH_INTERFACE_CHANGED` |
| `OUTPUT_IN_USE` | Ask the user to close the file in their reader, then rerun step 6 |
| Anything else | Stop, keep all files, and report the exact status |

## Contract

- Use `python wereadlab.py ... --json` from the repository directory. JSON status values are stable for downstream orchestration; never parse Chinese terminal prose as state.
- First call `doctor --json`. If `NEEDS_SETUP`, ensure Git and Python exist. `login` requires an interactive browser on the Windows desktop. Do not request, read, print, transmit, or commit raw cookies.
- Accept only an actual `https://weread.qq.com/web/reader/...` URL supplied by the user, or resolved by a separate permitted book-discovery integration; never assume `bookDetail` IDs are interchangeable.
- Before any full-book export, run `python wereadlab.py catalog URL --json` to obtain an authenticated local catalog snapshot.
- If a chapter has `CONTENT_SUSPICIOUS` due to image-only EPUB but provider wordCount suggests substantive text, use the TXT fallback built into the worker after verification; never mark the EPUB-only tiny text as complete. Preserve the original EPUB checkpoint and report recovered `txt_fallback_ordinals` for visual QA.
- After a real authenticated `CATALOG_READY`, save the returned book-specific private directory. Call `python wereadlab.py queue init --catalog <this-book-dir>/catalog.json --json` and `python wereadlab.py queue status --db <this-book-dir>/chapters.sqlite --json`. `QUEUE_READY` means only task metadata is stored; no text has been fetched. Do not use `--latest` for a new-book workflow when other books are already present; always pin that book's directory and ID.
- Start with `python wereadlab.py queue run --db <this-book-dir>/chapters.sqlite --limit 1 --json` and inspect a real substantive chapter. If earliest items are front matter only, use bounded `export URL --sample 2 --min-words 1000 --format epub --format md --json` (or `--skip N`) on substantive chapters, not a whole-book shortcut. Stop and classify `WORKER_BLOCKED`, `WORKER_PARTIAL`, or `COMPLETED_ARTIFACT_INTEGRITY_ERROR` before retrying.
- After the pilot passes, resume with bounded `queue run --db <this-book-dir>/chapters.sqlite --limit 4 --json` calls and inspect the same queue until all eligible chapters are COMPLETE. Never use `export --full` as a shortcut; avoid aggressive concurrency or reading raw cookie values.
- If chapter text is preserved but image assets fail, repair the **specific current book's** preserved `.partial.epub` with the scoped image-repair routine, instead of re-fetching chapters or using `--latest` across multiple books. Do not disclose cookie values or book text. No success claim if `IMAGE_ASSETS_INCOMPLETE` remains. Use `--accept-missing-images` only after the user has confirmed that the web reader does not show the picture either, and always report `missing_source_images`.
- Preserve original H1/H2 and avoid cross-book title deletion. Original H2 secondTitle with id: explicit v4. Original H2 txtheading-1-15 with id: explicit v5. Original H2 secondTitle-1 with no id, adjacent to generated plain H1: explicit v6 (docs/P5B_SECOND_TITLE_DASH_ONE_H2.md). Policies v7–v13 cover further proven shapes; see the table in docs/guide/heading-policies.md. All require both titles to equal the frozen catalog; no intervening content, and an isolated versioned candidate. Previous policies remain unchanged, and source-reader visual/human sign-off are separate.
- For heading-fidelity experiments, first run `python -m tools.heading_fidelity --book-dir <private-book-dir>` read-only. Only with explicit candidate intent use `--build-versioned`; never overwrite delivered EPUB/PDF or chapter checkpoints. Separate local candidate QA, source reader visual review and owner-only Drive upload as distinct gates.
- To audit source-to-artifact text parity, run `tools/source_parity_audit.py` with explicit `--live` and no more than six selected chapter ordinals. Default to TXT recovered late chapters; do not print content, screenshots, raw URLs, credentials or remote response bodies. A same-upstream re-fetch is not independent visual fidelity proof. Store only metrics under `.local` and return explicit mismatch statuses.
- Before assembling, run `python -m tools.preassembly_risk_audit --book-dir <this-book-dir> --output .local/preassembly-risks.json` on the existing queue (works mid-capture): check low body-text/provider-word ratio and unreferenced large map/illustration assets. Treat both as review triggers; inspect original reader/TXT source and combine text + genuine original image only with exact evidence. Explain unresolved estimate-only metadata warnings. Do not treat a finished queue or valid EPUB CRC alone as complete visual fidelity.
- Only after all rows are COMPLETE, SHA checks pass, and preassembly risks are resolved or documented, call `python wereadlab.py book assemble --db <this-book-dir>/chapters.sqlite --format epub --format md --format pdf --format txt --json`. Never use `--latest` when handling multiple books. If Calibre renders hundreds of HTML chapters, the remote shell wrapper may finish before `ebook-convert.exe`; wait for actual converter process exit, valid output PDF and book-level QA rather than launching a duplicate conversion. CSS decorative warnings, catalog coverage, page layout and human approval are separate gates.
- For any versioned/deduplicated EPUB candidate, run `python -m tools.cached_source_parity --book-dir <private-book-dir> --compiled <candidate.epub> --heading-policy <policy-matching-source> --output .local/parity-receipt.json` before asserting cached-source fidelity. Require `P3H_CACHED_SOURCE_PARITY_PASS`; choose from v3–v13 based on proven actual markup, not blindly v4; for `--reading-edition` output use `reading`. This compares frozen local chapter EPUBs with the assembled version, not current live reader layout, publisher-master text, or human acceptance.
- When a book contains converted Images/note.png alt annotations, run `python -m tools.note_fidelity --book-dir <private-book-dir> --compiled <candidate.epub> --heading-policy <policy-matching-actual-source> --pdf <candidate.pdf> --output .local/note-fidelity-receipt.json`. Require `P3J_NOTE_TEXT_ANCHOR_PASS` for source text and body/block anchor fidelity, never equate it with source-reader popup interaction or human visual acceptance. Online reader DOM note order is not guaranteed to equal EPUB note order.
- P3-K reader preference: full inline annotation text is accepted for this personal reading workflow. Keep the existing versioned EPUB/PDF as the preferred reading candidate; do not create an interactive popup-only release or demand original-reader popup UI equivalence unless the user explicitly changes this preference. When --pdf is supplied, verify all note text occurrences including duplicate counts via tools.note_fidelity; distinguish note-style acceptance from a full-book human reading sign-off.
- New-book intake: follow the G0–G7 workflow in `docs/P6G_SIX_BOOK_RETROSPECTIVE_SEVENTH_PLAYBOOK.md`, section 3; "next book" and target-pending notes in every retrospective are historical snapshots, not current instructions. Every new book needs the user's actual authorized `https://weread.qq.com/web/reader/...` URL before catalog/text acquisition. Never reuse prior IDs, queue, source directory or Drive parent. New-book headings, illustrations, image-only sections and TXT fallback are evidence-specific, not fixed chapter counts or blindly forced heading policies.
- Do not claim complete just because the CLI returns `FILES_READY_COMPLETENESS_UNVERIFIED`. Compare the reader catalog, check front/middle/end and image references. Ask the user only for steps that truly require a person.
- If `LOGIN_REQUIRED`, `MANUAL_VERIFICATION_REQUIRED`, `WEB_UNAVAILABLE`, or `ACCESS_RESTRICTED`, stop that book and report a succinct blocker. No captcha bypass, simulated user identity, fingerprint evasion, high-rate retry loops, or scraping inaccessible pages.
- When capture fails unexpectedly or after a long pause, run `health-check --book-dir <finished-book> --live --json` before retrying. On `HEALTH_INTERFACE_CHANGED` stop capturing and report it. `CONTENT_SUSPICIOUS` and `EXPORT_RECEIPT_MISSING` from `export` are never success.
- Upstream removed all code from its main branch in December 2026. Fresh installs fetch the pinned commit `UPSTREAM_SHA`; never delete `.local/upstream/` or its backup. `upstream --update` is an explicit controlled step, not performed before every export, and refuses a head without the extraction script. Record SHA and re-run the fixture tests and 2-chapter sample after updates.
- Before reporting a private cloud delivery, prepare an allowlisted manifest with `tools.private_release_manifest`; require existing `tools.private_release_verify` to return `PRIVATE_DELIVERY_PASS` from real cloud IDs, correct parent folder, exact bytes, owner-only permissions and independently downloaded cloud SHA256. It is a verifier, **not an uploader**; do not create a second bespoke delivery gate. Real cases C and D had EPUB mistakenly uploaded to Drive root despite UI success: locate its exact ID, move that file to the intended private folder, then re-check metadata and full downloaded SHA. A non-200 response from one cloud download URL (e.g. TXT) is an unresolved readback, not content corruption; retry an authorized alternate Drive download endpoint, verify actual bytes and keep both receipts.
- Never commit/export credential files, copyrighted book contents, screenshots of real book chapters, or real user metadata into this public repository.
- External GUI/browser/login execution is on the user's authorized local computer only. GitHub Actions must only use synthetic fixtures and public repository metadata.

## Milestones

P0 CLI / offline EPUB tests; P1 sample real-book acceptance and report quality; P2 resume/checkpoints and canvas fallback; P3 local UI/EXE and NAS sync; P4 deeper catalog/visual QA and reading research integration.

## Optional public cover discovery

When the user requests a larger same-edition cover, use the workflow in docs/guide/assemble.md. If cloud_search_query is returned and public search is available, run that title/author query and pass the returned URL list to tools.edition_cover via --search-results before final assembly. Keep search files under .local. Only verified candidates may replace the cached edition. Report when the retailer did not list a title or when external search was needed. Do not send private chapters, screenshots or credentials to a search provider.
