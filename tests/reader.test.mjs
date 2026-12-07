import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { addWord, emptyState, encodeState, fitsCookie, parseState, restoreEdition, validateBook } from '../public/reader-state.mjs';
import { chapterForPosition, createChapterStore, findPosition, validateManifest, validatePreparedBook } from '../public/reader-book.mjs';

test('reading position and accented vocabulary survive cookie encoding', () => {
  const state = {
    version: 2, position: 'ch01-p049-s02',
    words: [{ word: 'évanoui', unitId: 'ch01-p049-s02' }, { word: 'l’hôte', unitId: null }],
  };
  assert.deepEqual(parseState(encodeState(state)), state);
  assert.throws(() => parseState(encodeURIComponent('{"version":3}')));
  assert.throws(() => parseState('%broken'));
});

test('saved vocabulary normalizes accents, case, and apostrophes without duplicates', () => {
  const first = addWord(emptyState(), "L'HO\u0302TE");
  assert.equal(first.kind, 'added');
  assert.deepEqual(first.state.words, [{ word: 'l’hôte', unitId: null }]);
  const second = addWord(first.state, 'L’HÔTE');
  assert.equal(second.kind, 'duplicate');
  assert.strictEqual(second.state, first.state);
});

test('cookie capacity uses encoded bytes and proposes replacement without mutating state', () => {
  const original = {
    ...emptyState(), position: 'ch01-p045-s01',
    words: [{ word: 'bonjour', unitId: null }, { word: 'merci', unitId: null }],
  };
  const budget = 'french_reader_demo_v1='.length + encodeState({ ...original, position: 'x'.repeat(32) }).length;
  const result = addWord(original, 'salut', null, budget);
  assert.equal(result.kind, 'replace');
  assert.equal(result.oldest, 'bonjour');
  assert.deepEqual(result.state.words, [{ word: 'merci', unitId: null }, { word: 'salut', unitId: null }]);
  assert.deepEqual(original.words.map(entry => entry.word), ['bonjour', 'merci']);
  assert.ok(fitsCookie(result.state, budget));
  assert.equal(addWord(original, 'é'.repeat(100), null, budget).kind, 'full');
  assert.equal(addWord(emptyState(), 'é'.repeat(100), null, budget).kind, 'full');
  assert.ok(fitsCookie({ ...result.state, position: 'epilogue-p001-text' }, budget));
});

test('bookmarks restore older sentence IDs and newer paragraph IDs across chapters', async () => {
  const sample = JSON.parse(await readFile(new URL('../public/data/demo.json', import.meta.url), 'utf8'));
  const chapters = [
    { id: 'ch01', paragraphs: sample.paragraphs },
    { id: 'epilogue', paragraphs: [{ id: 'epilogue-p001', sentences: [{ id: 'epilogue-p001-text', fr: 'Fin.', en: null }] }] },
  ];
  const oldCookie = parseState(encodeState({ ...emptyState(), position: 'ch01-p049-s03' }));
  assert.equal(findPosition(chapters, oldCookie.position).paragraph.id, 'ch01-p049');
  const newCookie = parseState(encodeState({ ...oldCookie, position: 'epilogue-p001' }));
  assert.equal(findPosition(chapters, newCookie.position).chapter.id, 'epilogue');
  assert.equal(findPosition(chapters, 'epilogue-p001-text').chapter.id, 'epilogue');
  assert.equal(findPosition(chapters, 'removed-paragraph'), null);
});

test('edition changes clear only incompatible bookmarks and preserve vocabulary', () => {
  const previous = { ...emptyState(), words: [{ word: 'bonjour', unitId: 'ch01-p045-s01' }], position: 'ch01-p045-s01' };
  const edition = 'a'.repeat(64);
  const legacy = restoreEdition(previous, edition, true);
  assert.equal(legacy.state.position, previous.position);
  assert.equal(legacy.bookmarkReset, false);
  assert.deepEqual(parseState(encodeState(legacy.state)), legacy.state);
  const incompatible = restoreEdition(legacy.state, 'b'.repeat(64), true);
  assert.equal(incompatible.state.position, null);
  assert.deepEqual(incompatible.state.words, [{ word: 'bonjour', unitId: null }]);
  assert.equal(incompatible.contextsReset, true);
  assert.equal(incompatible.bookmarkReset, true);
  assert.equal(restoreEdition(previous, edition, false).state.position, null);
});

test('legacy vocabulary migrates without fabricated context; resaving attaches the first unit', () => {
  const legacy = parseState(encodeState({ version: 1, position: null, words: ['L’HÔTE'] }));
  assert.deepEqual(legacy.words, [{ word: 'l’hôte', unitId: null }]);
  const attached = addWord(legacy, 'l’hôte', 'ch01-p045-s01');
  assert.equal(attached.kind, 'updated');
  assert.equal(attached.state.words.length, 1);
  assert.equal(attached.state.words[0].unitId, 'ch01-p045-s01');
  const again = addWord(attached.state, 'L’HÔTE', 'ch02-p001-s01');
  assert.equal(again.kind, 'duplicate');
  assert.strictEqual(again.state, attached.state);
  assert.deepEqual(parseState(encodeState(attached.state)), attached.state);
  assert.throws(() => parseState(encodeState({ ...attached.state, words: [{ word: 'mot', unitId: '../../wrong' }] })));
});

test('context IDs count toward the cookie budget and replacement preserves their pairing', () => {
  const original = addWord(emptyState(), 'bonjour', 'ch01-p001-s01').state;
  const candidate = addWord(emptyState(), 'merci', 'ch01-p002-s01').state;
  const budget = 'french_reader_demo_v1='.length + encodeState({ ...candidate, position: 'x'.repeat(32) }).length;
  const result = addWord(original, 'merci', 'ch01-p002-s01', budget);
  assert.equal(result.kind, 'replace');
  assert.equal(result.oldest, 'bonjour');
  assert.deepEqual(result.state.words, [{ word: 'merci', unitId: 'ch01-p002-s01' }]);
  assert.ok(fitsCookie({ ...result.state, position: 'x'.repeat(32) }, budget));
});

test('the prepared export is usable and preserves the published sample IDs', async () => {
  const prepared = validatePreparedBook(JSON.parse(await readFile(new URL('../public/data/book.json', import.meta.url), 'utf8')));
  const sample = JSON.parse(await readFile(new URL('../public/data/demo.json', import.meta.url), 'utf8'));
  const units = prepared.chapters.flatMap(c => c.paragraphs).flatMap(p => p.sentences);
  for (const sentence of sample.paragraphs.flatMap(p => p.sentences)) {
    const preparedSentence = units.find(u => u.id === sentence.id);
    assert.ok(preparedSentence);
    assert.equal(preparedSentence.fr, sentence.fr);
  }
  const invalid = structuredClone(prepared);
  invalid.chapters[1].paragraphs[0].sentences[0].id = units[0].id;
  assert.throws(() => validatePreparedBook(invalid), /invalid translation unit/);
});

test('sample covers exact source paragraphs, without splitting French abbreviations', async () => {
  const book = validateBook(JSON.parse(await readFile(new URL('../public/data/demo.json', import.meta.url), 'utf8')));
  const source = await readFile(new URL('../public/les_trois_mousquetaires.html', import.meta.url), 'utf8');
  const start = source.indexOf('<h3 id="CHAPITRE_PREMIER.');
  const chapter = source.slice(start, source.indexOf('<h3 ', start + 5));
  const paragraphs = [...chapter.matchAll(/<p\b[^>]*>([\s\S]*?)<\/p>/g)].map(match =>
    match[1].replace(/<[^>]*>/g, '').replace(/&nbsp;/g, ' ').replace(/\s+/g, ' ').trim());
  for (const paragraph of book.paragraphs) {
    const originalIndex = Number(paragraph.id.match(/p(\d+)$/)[1]) - 1;
    assert.equal(paragraph.sentences.map(s => s.fr).join(' '), paragraphs[originalIndex]);
  }
  assert.ok(book.paragraphs.flatMap(p => p.sentences).some(s => s.fr.includes('M. de Tréville')));
  const broken = structuredClone(book);
  broken.paragraphs[0].sentences[0].en = '';
  assert.throws(() => validateBook(broken), /English translation/);
  const repeated = structuredClone(book);
  repeated.paragraphs[1].sentences[0].id = repeated.paragraphs[0].sentences[0].id;
  assert.throws(() => validateBook(repeated), /unique ID/);
});

test('chapter export preserves all bilingual content and loads only requested chapters', async () => {
  const base = new URL('../public/data/manifest.json', import.meta.url);
  const manifest = validateManifest(JSON.parse(await readFile(base, 'utf8')));
  const whole = JSON.parse(await readFile(new URL('book.json', base), 'utf8'));
  const calls = [];
  const store = createChapterStore(manifest, base, async url => {
    calls.push(url.href);
    return { ok: true, json: async () => JSON.parse(await readFile(url, 'utf8')) };
  });
  assert.equal(calls.length, 0);
  const [first, same] = await Promise.all([store.load('ch01'), store.load('ch01')]);
  assert.strictEqual(first, same);
  assert.equal(calls.length, 1);
  assert.equal(chapterForPosition(store.chapters, 'epilogue-p001-s01').id, 'epilogue');
  assert.equal(findPosition(store.chapters, 'epilogue-p001'), null);
  await store.load('ch01');
  assert.equal(calls.length, 1);
  for (const chapter of whole.chapters) {
    const loaded = await store.load(chapter.id);
    assert.deepEqual(loaded.paragraphs, chapter.paragraphs);
  }
  assert.equal(calls.length, 69);
});

test('failed or mismatched chapter fetches are rejected and retryable', async () => {
  const base = new URL('../public/data/manifest.json', import.meta.url);
  const manifest = validateManifest(JSON.parse(await readFile(base, 'utf8')));
  let mode = 'http';
  const store = createChapterStore(manifest, base, async url => ({
    ok: mode !== 'http', status: 503,
    json: async () => {
      const payload = JSON.parse(await readFile(url, 'utf8'));
      if (mode === 'release') payload.release = 'a'.repeat(64);
      if (mode === 'duplicate') payload.chapter.paragraphs[0].sentences.push(payload.chapter.paragraphs[0].sentences[0]);
      return payload;
    },
  }));
  await assert.rejects(store.load('ch01'), /HTTP 503/);
  mode = 'release';
  await assert.rejects(store.load('ch01'), /manifest/);
  mode = 'duplicate';
  await assert.rejects(store.load('ch01'), /invalid translation unit/);
  mode = 'valid';
  assert.equal((await store.load('ch01')).id, 'ch01');
  const invalid = structuredClone(manifest);
  invalid.chapters[0].url = '../elsewhere.json';
  assert.throws(() => validateManifest(invalid), /invalid metadata/);
});
