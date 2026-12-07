export const COOKIE_NAME = 'french_reader_demo_v1';
export const COOKIE_BUDGET = 3500;

export function normalizeWord(word) {
  return word.normalize('NFC').replaceAll("'", '’').toLocaleLowerCase('fr');
}

export function emptyState() {
  return { version: 2, position: null, words: [] };
}

export function parseState(value) {
  const state = JSON.parse(decodeURIComponent(value));
  if (
    ![1, 2].includes(state?.version) ||
    (state.edition !== undefined && (typeof state.edition !== 'string' || !/^[a-f0-9]{64}$/u.test(state.edition))) ||
    (state.position !== null && typeof state.position !== 'string') ||
    !Array.isArray(state.words)
  ) {
    throw new Error('The saved reading cookie has an unsupported format.');
  }
  const words = state.words.map(entry => state.version === 1 ? { word: entry, unitId: null } : entry);
  if (
    words.some(entry => !entry || typeof entry.word !== 'string' ||
      !/^\p{L}+(?:[’'-]\p{L}+)*$/u.test(entry.word) ||
      (entry.unitId !== null && (typeof entry.unitId !== 'string' || !/^(?:ch\d{2}|preface|epilogue)-p\d{3,}-s\d{2,}$/u.test(entry.unitId)))) ||
    new Set(words.map(entry => normalizeWord(entry.word))).size !== words.length
  ) throw new Error('The saved vocabulary cookie has an unsupported format.');
  return {
    version: 2, position: state.position, words: words.map(entry => ({ word: normalizeWord(entry.word), unitId: entry.unitId })),
    ...(state.edition !== undefined ? { edition: state.edition } : {}),
  };
}

export function restoreEdition(state, edition, legacyCompatible) {
  const changed = state.edition ? state.edition !== edition : !legacyCompatible;
  return {
    state: {
      ...state, edition, position: changed ? null : state.position,
      words: changed ? state.words.map(entry => ({ ...entry, unitId: null })) : state.words,
    },
    bookmarkReset: changed && Boolean(state.position),
    contextsReset: changed && state.words.some(entry => entry.unitId),
  };
}

export function encodeState(state) {
  return encodeURIComponent(JSON.stringify(state));
}

export function fitsCookie(state, budget = COOKIE_BUDGET) {
  return COOKIE_NAME.length + 1 + encodeState(state).length <= budget;
}

export function addWord(state, word, unitId = null, budget = COOKIE_BUDGET) {
  const normalized = normalizeWord(word);
  const existing = state.words.find(entry => entry.word === normalized);
  if (existing?.unitId || (existing && !unitId)) return { kind: 'duplicate', state };
  // Leave room for a later bookmark whose identifier is longer than today's.
  const canStore = candidate => fitsCookie({ ...candidate, position: 'x'.repeat(32) }, budget);
  const entry = { word: normalized, unitId };
  const next = {
    ...state,
    words: existing ? state.words.map(saved => saved === existing ? entry : saved) : [...state.words, entry],
  };
  if (canStore(next)) return { kind: existing ? 'updated' : 'added', state: next };
  if (existing) return { kind: 'full', state };
  const replacement = { ...state, words: [...state.words.slice(1), entry] };
  if (state.words.length && canStore(replacement)) {
    return { kind: 'replace', state: replacement, oldest: state.words[0].word };
  }
  return { kind: 'full', state };
}

export function validateBook(book) {
  if (
    typeof book?.id !== 'string' || !book.id ||
    ['title', 'chapter', 'context', 'translationStyle'].some(key => typeof book[key] !== 'string' || !book[key].trim()) ||
    !Array.isArray(book.paragraphs) || !book.paragraphs.length
  ) {
    throw new Error('The reading excerpt is incomplete.');
  }
  const ids = new Set();
  for (const paragraph of book.paragraphs) {
    if (typeof paragraph.id !== 'string' || !paragraph.id || ids.has(paragraph.id) || !Array.isArray(paragraph.sentences) || !paragraph.sentences.length) {
      throw new Error('The excerpt has an invalid or repeated paragraph.');
    }
    ids.add(paragraph.id);
    for (const sentence of paragraph.sentences) {
      if (
        typeof sentence.id !== 'string' || !sentence.id || ids.has(sentence.id) ||
        typeof sentence.fr !== 'string' || !sentence.fr.trim() ||
        typeof sentence.en !== 'string' || !sentence.en.trim()
      ) {
        throw new Error('Every French sentence must have a unique ID and an English translation.');
      }
      ids.add(sentence.id);
    }
  }
  return book;
}
