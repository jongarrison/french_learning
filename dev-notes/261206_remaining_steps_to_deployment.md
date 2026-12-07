# Remaining steps to deployment

Date: 2026-12-06

Implementation update: chapter exports, lazy loading, retry/race handling,
Back/Forward navigation, complete-coverage copy, and a standalone Hugo layout
are implemented. `scripts/sync_hugo.py` generates versioned public assets and
the layout in the sibling blog repository. Local tests and a Hugo build pass;
browser checks cover saved context/resume, mobile layout, failed-load retry,
and stale navigation responses. Published and verified on 2026-12-06 at
<https://jongarrison.github.io/blogs/les-trois-mousquetaires/>.
All 45 automated tests pass. Production checks confirmed gzip JSON delivery,
JavaScript module MIME types, first/middle/last chapter loading, HTTPS cookie
persistence, resume after reload, and no full-book fetch. The checklist below
records the design and release verification requirements for future updates.

## Proposed destination and theme

Publish in the Hugo repository at `/Users/jon/work/jongarrison.github.io`, as a
blog/project page with a dedicated layout, following the custom-layout precedent
of `content/blogs/earthwandering.md`.

- Keep the reader's paper background, green accents, serif prose, and inline
  bilingual cards. It may intentionally depart from the normal blog theme.
- Use a dedicated full-document Hugo layout rather than an iframe or pasting
  the reader into the normal article layout. Current global CSS rules would
  conflict with the blog's theme/Bootstrap styles.
- Include blog metadata, attribution, a brief learning/draft disclaimer, and
  a simple link back to the blog. Avoid loading unnecessary theme scripts.
- Confirm the final slug before integration; `/blogs/les-trois-mousquetaires/`
  is a proposal, not an existing route.

## 1. Export chapter-sized data

Keep one reading interface; separate chapter HTML pages are not required.

1. Extend [the exporter](../scripts/translations.py) to produce a small manifest
   and 69 compact chapter JSON files, including preface and epilogue.
2. Put format/source version, publication policy, ordered chapter labels/titles,
   coverage counts, and chapter URLs in the manifest. Keep existing paragraph
   and unit IDs and `{id, fr, en}` content unchanged inside chapter files.
3. Use source-versioned output directories or content-addressed URLs. Write all
   chapter files before atomically publishing the manifest, preventing cached
   manifests from referring to overwritten files from a different export.
4. Verify exact parity with the current full export: every chapter, paragraph,
   unit ID, French string, and English string, with no omissions or duplicates.
   Keep the full export for preparation/parity checks, not as an initial fetch.

Measured on 2026-11-30: the current book is **4.75 MB raw / 1.18 MB gzip**.
Compact chapter files average approximately **17 KB gzip**; Chapter I is **29 KB**
and the largest is **33 KB**. A proposed manifest is approximately **2 KB gzip**.
Chapter I plus manifest would reduce initial book data by about 97%.

## 2. Load chapters without losing reader features

1. Fetch and validate the manifest, then only the requested initial chapter.
   Retain loaded chapters in memory; deduplicate concurrent fetches.
2. Make chapter changes asynchronous, with explicit loading/error/retry UI.
   Prevent a slow earlier request from replacing a newer chapter selection.
3. Resolve bookmarks and vocabulary unit IDs through chapter metadata. Fetch the
   relevant chapter when resuming or displaying saved context, rather than
   downloading the whole book at startup. Preserve cookie schema and IDs.
4. Derive global coverage from manifest counts, not from only loaded chapters.
   Validate chapter content and its expected version/identity before rendering.
5. Support hash changes and normal Back/Forward navigation; retain chapter
   deep links and prevent navigation alone from moving the saved bookmark.

## 3. Prepare the public interface

- Replace outdated "translation in progress" text with complete draft coverage;
  continue to distinguish drafts from independent linguistic review.
- Preserve keyboard operation, focus, mobile layout, translation dismissal,
  cookie-capacity notices, and cross-chapter vocabulary returns.
- Retain French source attribution and a JavaScript-free source link.
- Separate rendered chapter pages are optional future work for search indexing
  or JavaScript-free bilingual reading, not a launch prerequisite.

## 4. Integrate with Hugo

1. Add the blog content entry and dedicated layout in the blog repository.
2. Copy only public reader assets and exported data into a dedicated Hugo
   `static/` namespace. Do not copy the standalone index over Hugo's generated
   blog page, or deploy SQLite, model output, requests, logs, or preparation tools.
3. Point layout CSS/module URLs to that namespace. Preserve module-relative data
   loading and correct cookie scope under the nested blog route.
4. Build and preview Hugo locally; check generated nested routes, module MIME
   types, chapter/source URLs, and that theme CSS/scripts do not leak in.

## 5. Verify and publish

- Run existing reader/workflow tests and focused new tests for export parity,
  lazy loading, failed requests, navigation races, bookmarks, and vocabulary.
- Measure cold first-chapter readiness on desktop and simulated mobile, then
  chapter transitions. Prior local mobile simulation took 5.5 seconds with the
  uncompressed full book; chapter splitting should substantially reduce this.
- Deploy through the blog's existing GitHub Pages workflow. Verify gzip delivery
  for JSON, caching/version consistency, HTTPS cookies, nested links, and mobile
  behavior on the actual hosted page. Compression is host behavior, not something
  assumed from local file size.
- Smoke-test first/middle/last chapters, refresh/deep links, Back/Forward,
  translation opening, saved words, and resume after reload.
- Back up the private ledger and retain a reproducible export path for later
  wording corrections. Launch does not require full linguistic review, but the
  page must honestly identify the English as learning-focused drafts.
