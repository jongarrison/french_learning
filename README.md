# Les Trois Mousquetaires: lire en francais

A French-centric, static reader for Alexandre Dumas's novel, with on-demand
English help and vocabulary saved in the browser. The goal is to help English
speakers learn French, not produce a polished English reading edition.

The reader is developed here before integration into `jongarrison.github.io`.
Other books are a future direction, not implemented multi-book support.

## Current status

- Complete French source verified: preface, 67 chapters, and epilogue.
- Working responsive reader with chapter navigation, reading bookmarks,
  inline bilingual cards, and vocabulary with original passage context.
- Versioned SQLite preparation ledger and resumable, multi-batch Copilot CLI
  translation launcher.
- English draft preparation completed on **2026-11-28**: all 12,090 units
  published, with no queued or failed batches remaining at completion.
- Drafts are available for casual spot-checking; they have not received
  independent linguistic review. Automated tests verify structure and workflow,
  not translation quality.
- Refine wording from reading feedback; deploy using a dedicated Hugo layout.

Coverage changes as batches finish. Use `python3 scripts/translations.py status`
for live ledger totals; the reader displays published coverage.

## Run and read locally

The reader needs Node.js 20+ for its local server, with no dependency installation:

```sh
./run-dev.sh
```

Open <http://127.0.0.1:3000/>. For another port:

```sh
PORT=3187 ./run-dev.sh
```

Only [public/](public/) is deployed. The hosted reader needs no server database,
login, application framework, or translation API.

### Reading interaction

- Tap an underlined French sentence to reveal English. Both languages share
  one tinted card, separated by a horizontal rule; surrounding French stays
  outside the card. Escape or the close control dismisses it.
- Tap French words in that card to save them to **Mes mots**. Saved entries show
  the word, its original French unit, current English, and a return link.
- Cookies store reading position and `{word, unitId}` vocabulary entries, not
  passage text. Saving a word again keeps its first context.
- Scroll and sentence interactions update the bookmark; chapter-menu browsing
  alone does not replace it. The reader offers a cross-chapter return control.

Cookie storage is browser-local, not synchronized, and limited to a conservative
3,500-byte budget. When full, replacing the oldest word requires confirmation.
Words are surface forms, not dictionary lemmas. Incompatible edition changes
clear bookmark/context IDs with a notice while retaining saved words.

## Our preparation approach

```text
Frozen source -> versioned SQLite ledger -> translation requests/responses
             -> validated drafts -> static manifest + chapter JSON -> browser reader
```

1. **Preserve the source.** Retain the original edition and attribution. Extract
   clean chapters and paragraphs without dropping prose; artwork and reference
   apparatus are omitted from the reading view, not deleted from the original.
2. **Freeze alignment.** Assign stable chapter, paragraph, and translation-unit
   IDs. Conservatively segment sentences, preserving abbreviations and dialogue
   attribution. Keep paragraph and nearby context in each translation request.
3. **Translate for learning.** Prefer English close to French wording and
   grammar, but translate idioms meaningfully rather than misleadingly literally.
   A French unit's English counterpart may contain more than one sentence.
4. **Track work locally.** SQLite records source versions, reservations, attempts,
   drafts, failures, and explicit reviews. Completed work survives interruptions;
   requests can be regenerated.
5. **Validate deterministically.** Require exact batch/edition identity, unit
   coverage, order, source hashes, and nonempty English. Reject duplicate keys
   and invalid alignment. Accept a response completely or not at all.
6. **Publish separately.** Export a static JSON book atomically. Draft publishing
   is explicit; pending work remains readable in French. Spot-check as we read
   and revise individual paragraphs without restarting the project.

The ledger/export tooling uses Python's standard library. JSON requests and
responses are provider-independent; the convenience launcher currently invokes
GitHub Copilot CLI with an explicitly selected model. Translation happens locally
as a preparation workflow, never on a reader's tap.

## Prepare more translations

Requires Python 3 and an installed, authenticated Copilot CLI (`copilot login`).
Choose an available model ID from Copilot's `/model` picker. Haiku 5.5 has been
used for the initial CLI batches; continue checking its wording as coverage grows.

```sh
# First-time ledger setup; repeating this preserves existing work:
python3 scripts/translations.py init

# Three batches, published for spot-checking:
./translate-batch.sh --model claude-haiku-5.5 --publish

# Longer run, with links matching a reader on port 3187:
./translate-batch.sh --model claude-haiku-5.5 --batches 10 --publish \
  --reader-url http://127.0.0.1:3187/
```

Defaults: **3 batches per launch**, each capped at **30 whole paragraphs /
15,000 French characters**, excluding nearby context and instructions.
`--batches`, `--paragraphs`, and `--max-chars` adjust those limits.
`--chapter ch02` is an optional filter; otherwise unfinished work is selected
in book order, including the preface and epilogue. Each batch stops at a chapter
boundary, and the next batch advances automatically.

Completed, reserved, and failed paragraphs are skipped. Accepted batches are
saved immediately; a failure stops the run without losing earlier work.
There are no automatic retries or automatic linguistic reviews.
For unattended runs, add `--continue-on-invalid-response` (enabled in
`run-translate-batch.sh`). Malformed response JSON and alignment/metadata
rejections stay queued while the next pending batch proceeds. Each rejected
run gets a private `recovery.json` with its batch ID, paragraph range, error,
saved-output path, and import command; the final log lists the recovery work.
Inspect and repair the saved response before importing it. No automatic repair
or paid retry is performed. The batch limit includes rejected batches, and the
run exits nonzero if any need recovery. CLI/service errors, missing final output,
timeouts, and storage/publication failures still stop the run. Recovery commands
remain single-batch and cannot use this flag.
The launcher runs independently of the browser; keep its terminal/process
running. On macOS it uses `caffeinate -i` to prevent idle system sleep for the
duration of the run, without keeping the display awake. This does not prevent
manual sleep or guarantee operation with the laptop lid closed.

### Progress and viewing results

Logs include a 15-second heartbeat, completed chapter/paragraph locations,
accepted unit counts, cumulative recorded credits, elapsed time, and book
coverage. Output bytes are not a translation-completion percentage. Missing
usage reports are marked as partial totals.

With `--publish`, the reader export updates after every accepted batch.
Reload the running reader or open a summary link. Links open chapters; logged
paragraph IDs identify the newly completed passages. `--reader-url` changes
logged links only: it neither starts a server nor changes its port.

Without `--publish`, export saved drafts yourself:

```sh
python3 scripts/translations.py export --include-drafts --chapters-dir public/data
```

The browser fetches a small manifest and the selected chapter, not the full-book
export. Chapters load on demand and stay cached in memory. Saved vocabulary
contexts load when Mes mots opens; resume fetches the saved chapter. Immutable
release directories preserve cached-manifest consistency, including after wording
revisions. Automatic `--publish` updates both exports.

Copilot calls consume your allowance/credits. Logs show recorded credits and
their USD equivalent, not a claim about additional account charges. Each model
call has a default **soft** 30-credit cap (`--max-ai-credits` can raise it), not
a whole-run spending ceiling; one response can exceed that cap.

### Recovery, revisions, and review

```sh
python3 scripts/translations.py status

# Retry an existing queued batch with a new model call:
./translate-batch.sh --model claude-haiku-5.5 --resume BATCH_ID --publish

# Import saved output without another model call:
./translate-batch.sh --receive-output translation-work/runs/RUN_DIR/events.jsonl --publish

# Requeue a paragraph for improved wording:
python3 scripts/translations.py revise ch02-p007 --reason "Clarify the English wording."
```

Recovery processes one batch. Old wrapped text output can be imported with
`--receive-output PATH --legacy-text`; the original is retained and English
display line wraps are removed. JSONL responses may contain plain JSON or one
surrounding Markdown code fence, which is removed automatically. All JSON and
alignment checks still apply; extra commentary is not silently discarded.

If import succeeded but publishing failed, rerun only the export command.
Do not run two workers on the same queued batch. Explicitly failed work requires
`translations.py batch --retry-failed`; use `batch --resume BATCH_ID` to recover
a request, and `receive RESPONSE.json` to import a normalized provider response.
See `python3 scripts/translations.py --help` and subcommand help for manual tools.

`review BATCH_ID --note "..."` explicitly marks drafts reviewed; `review seed`
addresses the original sample. Revising reviewed work requires `--allow-reviewed`.
Default `export` publishes reviewed translations only; `--include-drafts` enables
our prototype's pragmatic spot-checking workflow.

### Private data and versioning

Back up `translation-work/ledger.sqlite3` while the CLI is idle. The Git-ignored
`translation-work/` directory also holds requests, normalized responses, and
per-invocation JSONL output, diagnostics, and usage reports. None is deployed.

Source/extraction/segmentation changes require an explicit
`translations.py init --new-version`. Historical work is retained; only completed
work with unchanged IDs, segmentation, and nearby context is carried forward.
Bad splits must be corrected in source preparation, not by renumbering model
responses. Segmentation overrides use the seed format in
[demo.json](public/data/demo.json), retaining published sample IDs; extractor
and segmentation rule changes must bump their version constants.

## Generalizing to other books later

Keep the same separation: **book-specific source preparation**, a **resumable
translation ledger**, and a **static reader consuming aligned content**.
The reusable pieces are stable IDs and hashes, context-rich batches, validated
responses, explicit draft/review states, and publication independent of providers.

A future book should have a legally usable source, documented edition and
attribution, a verified importer, and an explicit source/target language policy.
Supporting multiple books will also require book identity in exports and browser
state, plus generalized labels/importers. The current importer, branding, and
workflow are still tailored to Les Trois Mousquetaires; we are not building that
multi-book infrastructure yet.

## Hugo deployment

```sh
python3 scripts/translations.py export --include-drafts --chapters-dir public/data
python3 scripts/sync_hugo.py
```

The sync command targets the sibling `jongarrison.github.io` repository (override
with `--blog PATH`). It generates a standalone `french-reader` layout from our
HTML and copies only runtime assets, source attribution, manifest, and chapter
files into an immutable build directory under Hugo `static/french-reader/`.
It does not copy the full-book export, demo data, ledger, or model logs.
Commit that generated layout, static directory, and the blog content entry,
then use the blog's existing Pages workflow. Keep previous build directories
available so cached pages can still fetch their modules and data.

## Code and checks

- [public/reader.mjs](public/reader.mjs), [reader.css](public/reader.css), and
  [index.html](public/index.html): reading interface.
- [reader-book.mjs](public/reader-book.mjs) and
  [reader-state.mjs](public/reader-state.mjs): content validation and cookie state.
- [scripts/translations.py](scripts/translations.py): extraction, ledger, and export.
- [scripts/translate_batch.py](scripts/translate_batch.py) and
  [translate-batch.sh](translate-batch.sh): automated CLI batches and summaries.
- [public/data/book.json](public/data/book.json): deployable content.

```sh
npm test
npm run test:translations
```

Tests cover source preservation, alignment, ledger recovery, batch automation,
publication, and reader state. CLI tests use fake model output and incur no
paid model calls. Manual reading remains the translation-quality check.

## Source

[Wikisource: Les Trois Mousquetaires, texte entier](https://fr.wikisource.org/wiki/Les_Trois_Mousquetaires/Texte_entier),
MM. Dufour et Mulat, 1849. The verified
[original French HTML](public/les_trois_mousquetaires.html) remains unchanged.
