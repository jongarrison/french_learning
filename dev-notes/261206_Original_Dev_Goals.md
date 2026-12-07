# Original development goals and implemented features

Date: 2026-12-06

## Goal

Help English speakers read the complete *Les Trois Mousquetaires* in French,
with readily available, learning-focused English help. Publish a self-contained
static reader as a Hugo blog/project page, without accounts or runtime translation
services. Other books are a later generalization, not current scope.

## Implemented reader

- Complete verified French source: preface, 67 chapters, and epilogue.
- Responsive single-page interface; chapter menu and previous/next controls.
  Only the selected chapter is rendered.
- Tap an underlined sentence to display French and English in one inline card;
  surrounding prose remains visible. Close control and Escape dismiss it.
- Scroll-aware bookmark, last-read preview, and cross-chapter resume.
- Save French words with their original sentence ID. Vocabulary shows French,
  English, highlighted matching words, and a return-to-passage control.
- Cookie-only persistence: bookmark and `{word, unitId}` entries, not passage
  text. Approximately 3,500 encoded bytes; explicit oldest-word replacement when
  full. Source-version changes clear incompatible locations without losing words.
- Static HTML, CSS, and ES modules; no browser access to SQLite or Copilot.
  JavaScript-free readers can follow the original French source link.
- Dependency-free local server: `./run-dev.sh`, or `PORT=3187 ./run-dev.sh`.

## Translation preparation

```text
Frozen French source -> stable units -> SQLite progress ledger
  -> context-rich JSON batches -> Copilot CLI -> validated English drafts
  -> static JSON export -> reader
```

- Stable chapter, paragraph, and sentence-unit IDs preserve French/English
  alignment. Segmentation keeps dialogue attribution and abbreviations intact.
- Request JSON includes French units, source hashes, paragraph/nearby context,
  batch identity, source edition, and a response template. Response JSON supplies
  matching unit IDs/hashes, English, and the translation method.
- SQLite is the authoritative preparation ledger: it tracks editions, reserved
  batches, pending/queued/completed work, attempts, drafts, failures, and explicit
  reviews. It prevents duplicate work and supports resuming/revising without
  retranslating the whole book. It is private and is not deployed.
- `./translate-batch.sh` runs bounded sequential Copilot CLI calls with an
  explicitly selected model; Haiku 5.5 was used for bulk preparation. Defaults
  are three batches, each up to 30 whole paragraphs / 15,000 French characters.
  Batches stop at chapter boundaries; subsequent batches advance in book order.
- Strict, atomic acceptance checks batch/edition identity, exact unit count and
  order, source hashes, nonempty English, and duplicate JSON keys. Accepted work
  is saved immediately; `--publish` exports drafts after each accepted batch.
- Overnight mode (`--continue-on-invalid-response`) leaves malformed or
  alignment-rejected responses queued, saves recovery details, and continues.
  Execution/service, timeout, and storage failures still stop. No automatic
  paid retries or speculative repairs; saved output can be recovered separately.
- Logs report heartbeat, chapter/paragraph locations, reader links, coverage,
  elapsed time, recorded usage, and recovery work. macOS uses `caffeinate -i`
  during the run to prevent idle system sleep.

## Completion and boundaries

On 2026-11-28, all **12,090 units** had English drafts, with no remaining queued
or failed batches; recovered output was verified in the published export.
Structural validation is not linguistic review. Refinements can be made as we
read, without claiming a polished or independently reviewed English edition.

The current [book export](../public/data/book.json) contains the entire bilingual
novel. Deployment and chapter-sized delivery remain to be implemented; see
[remaining steps](261206_remaining_steps_to_deployment.md).
