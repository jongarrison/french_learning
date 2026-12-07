import { COOKIE_NAME, addWord, emptyState, encodeState, fitsCookie, normalizeWord, parseState, restoreEdition } from './reader-state.mjs';
import { chapterForPosition, createChapterStore, findPosition, validateManifest } from './reader-book.mjs';

const reader = document.querySelector('#reader');
const notice = document.querySelector('#notice');
const vocabulary = document.querySelector('#vocabulary');
const vocabularyToggle = document.querySelector('#vocabulary-toggle');
let state = emptyState();
let chapters = [];
let currentChapter;
let activeId = null;
let cookiePath;
let noticeTimer;
let scrollTimer;
let readingInteraction = false;
let scrollWarningShown = false;
let bookStore;
let navigationRequest = 0;
let requestedChapter;
let vocabularyRequest = 0;

function announce(message) {
  clearTimeout(noticeTimer);
  notice.textContent = message;
  notice.hidden = false;
  noticeTimer = setTimeout(() => { notice.hidden = true; }, 8000);
}

function readCookie() {
  return document.cookie.split('; ').find(part => part.startsWith(`${COOKIE_NAME}=`))?.slice(COOKIE_NAME.length + 1);
}

function persist(next, quiet = false) {
  try {
    if (!fitsCookie(next)) throw new Error('The reading cookie is full. Your previous saved state has been kept.');
    const encoded = encodeState(next);
    const secure = location.protocol === 'https:' ? '; Secure' : '';
    document.cookie = `${COOKIE_NAME}=${encoded}; Path=${cookiePath}; Max-Age=31536000; SameSite=Lax${secure}`;
    if (readCookie() !== encoded) throw new Error('Cookies could not be saved. Check your browser’s cookie settings.');
    state = next;
    scrollWarningShown = false;
    return true;
  } catch (error) {
    if (!quiet || !scrollWarningShown) {
      console.error('Could not save reading state:', error);
      announce(error.message);
    }
    scrollWarningShown = true;
    return false;
  }
}

function wordParts(text) {
  return [...text.matchAll(/\p{L}+(?:[’'-]\p{L}+)*/gu)];
}

function updateBookmark() {
  const saved = findPosition(chapters, state.position);
  const chapter = saved?.chapter ?? chapterForPosition(chapters, state.position);
  document.querySelector('#resume').hidden = !chapter;
  if (chapter) {
    document.querySelector('#resume-label').textContent = chapter.label;
    document.querySelector('#resume-preview').textContent = saved
      ? `${saved.paragraph.sentences.map(s => s.fr).join(' ').slice(0, 130)}…`
      : 'Open your saved chapter to return to this passage.';
  }
  for (const section of reader.children) {
    section.classList.toggle('bookmark-target', section.id === saved?.paragraph.id);
  }
}

function savePosition(id, quiet = false) {
  if (state.position === id) return;
  if (persist({ ...state, position: id }, quiet)) updateBookmark();
}

function saveWord(word, button) {
  const result = addWord(state, word, activeId);
  if (result.kind === 'duplicate') {
    announce(`“${normalizeWord(word)}” is already in your words.`);
    return;
  }
  if (result.kind === 'full') {
    announce('This word will not fit in the cookie, even after replacing the oldest word. Nothing was removed.');
    return;
  }
  if (result.kind === 'replace' && !confirm(`Your word cookie is full. Replace your oldest word, “${result.oldest}”, with “${normalizeWord(word)}”?`)) return;
  if (!persist(result.state)) return;
  updateSavedWords();
  announce(result.kind === 'updated'
    ? `Original context added for “${normalizeWord(word)}”.`
    : `“${normalizeWord(word)}” and its context saved to Mes mots.`);
  button.focus({ preventScroll: true });
}

function updateSavedWords() {
  document.querySelector('#word-count').textContent = state.words.length;
  document.querySelector('#empty-vocabulary').hidden = state.words.length > 0;
  const list = document.querySelector('#word-list');
  list.replaceChildren();
  for (const entry of state.words) {
    const { word, unitId } = entry;
    const item = document.createElement('li');
    const location = unitId ? findPosition(chapters, unitId) : null;
    const occurrence = location?.paragraph.sentences.find(sentence => sentence.id === unitId);
    const heading = document.createElement('div');
    heading.className = 'saved-word-heading';
    const label = document.createElement('span');
    label.className = 'saved-word-label';
    label.textContent = word;
    label.lang = 'fr';
    heading.append(label);
    if (occurrence) {
      const returnButton = document.createElement('button');
      returnButton.type = 'button';
      returnButton.className = 'text-button';
      returnButton.textContent = `${location.chapter.label} · Revoir dans le livre →`;
      returnButton.addEventListener('click', async () => {
        toggleVocabulary(false);
        if (!await showChapter(location.chapter.id)) return;
        if (occurrence.en) openSentence(unitId, true, true);
        else {
          savePosition(location.paragraph.id);
          focusPassage(location.paragraph.id);
        }
      });
      heading.append(returnButton);
    }
    item.append(heading);
    if (occurrence) {
      const french = document.createElement('p');
      french.className = 'saved-context-french';
      french.lang = 'fr';
      let end = 0;
      for (const match of wordParts(occurrence.fr)) {
        french.append(occurrence.fr.slice(end, match.index));
        if (normalizeWord(match[0]) === word) {
          const highlighted = document.createElement('mark');
          highlighted.textContent = match[0];
          french.append(highlighted);
        } else french.append(match[0]);
        end = match.index + match[0].length;
      }
      french.append(occurrence.fr.slice(end));
      const english = document.createElement('p');
      english.className = 'saved-context-english';
      english.lang = 'en';
      english.textContent = occurrence.en ?? 'English help is not currently published for this saved context.';
      item.append(french, english);
    } else {
      const missing = document.createElement('p');
      missing.className = 'muted';
      missing.lang = 'en';
      missing.textContent = unitId
        ? 'Open Mes mots to load this saved context. If unavailable, your word is still saved.'
        : 'This word was saved without context, or belongs to an older edition. Save it from a highlighted sentence to attach context.';
      item.append(missing);
    }
    list.append(item);
  }
  for (const button of reader.querySelectorAll('[data-word]')) {
    const saved = state.words.some(entry => entry.word === normalizeWord(button.dataset.word));
    button.classList.toggle('saved', saved);
    button.setAttribute('aria-pressed', String(saved));
    button.setAttribute('aria-label', `${button.dataset.word}${saved ? ', saved' : ', save word'}`);
  }
}

function renderReader() {
  reader.replaceChildren();
  for (const paragraph of currentChapter.paragraphs) {
    const section = document.createElement('section');
    section.className = 'passage';
    section.id = paragraph.id;
    section.tabIndex = -1;
    let p = document.createElement('p');
    for (const [index, sentence] of paragraph.sentences.entries()) {
      if (index && p.hasChildNodes()) p.append(' ');
      if (!sentence.en) {
        p.append(sentence.fr);
        continue;
      }
      if (sentence.id !== activeId) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'sentence';
        button.id = sentence.id;
        button.textContent = sentence.fr;
        button.setAttribute('aria-expanded', 'false');
        button.setAttribute('aria-label', `${sentence.fr} — Show English translation`);
        button.addEventListener('click', event => openSentence(sentence.id, event.detail === 0));
        p.append(button);
        continue;
      }
      if (p.hasChildNodes()) {
        section.append(p);
        p = document.createElement('p');
      }
      p.className = 'selected-passage';
      const selected = document.createElement('span');
      selected.className = 'selected-sentence';
      selected.id = sentence.id;
      selected.tabIndex = -1;
      selected.setAttribute('role', 'group');
      selected.setAttribute('aria-label', 'Selected French sentence. Tap a word to save it.');
      let end = 0;
      for (const match of wordParts(sentence.fr)) {
        selected.append(sentence.fr.slice(end, match.index));
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'word';
        button.dataset.word = match[0];
        button.textContent = match[0];
        button.addEventListener('click', () => saveWord(match[0], button));
        selected.append(button);
        end = match.index + match[0].length;
      }
      selected.append(sentence.fr.slice(end));
      p.append(selected);
      const pair = document.createElement('div');
      pair.className = 'translation-pair';
      const divider = document.createElement('hr');
      const translation = document.createElement('aside');
      translation.className = 'translation';
      translation.lang = 'en';
      translation.setAttribute('aria-label', 'English translation of the selected sentence');
      const header = document.createElement('div');
      header.className = 'translation-heading';
      const label = document.createElement('span');
      label.className = 'eyebrow';
      label.textContent = 'ENGLISH';
      const close = document.createElement('button');
      close.type = 'button';
      close.className = 'text-button';
      close.textContent = 'Close translation';
      close.addEventListener('click', closeSentence);
      header.append(label, close);
      const english = document.createElement('p');
      english.textContent = sentence.en;
      const hint = document.createElement('p');
      hint.className = 'translation-hint';
      hint.textContent = 'Tap to save French words above';
      translation.append(header, english, hint);
      pair.append(p, divider, translation);
      section.append(pair);
      p = document.createElement('p');
    }
    if (p.hasChildNodes()) section.append(p);
    reader.append(section);
  }
  updateSavedWords();
  updateBookmark();
}

function openSentence(id, focus = false, scroll = false) {
  activeId = id;
  readingInteraction = false;
  savePosition(id);
  renderReader();
  const selected = document.getElementById(id);
  if (focus) selected.focus({ preventScroll: true });
  if (scroll) selected.scrollIntoView({ block: 'center', behavior: 'instant' });
}

function closeSentence() {
  const id = activeId;
  activeId = null;
  readingInteraction = false;
  renderReader();
  document.getElementById(id)?.focus({ preventScroll: true });
}

function focusPassage(id) {
  const target = document.getElementById(id);
  target.focus({ preventScroll: true });
  target.scrollIntoView({ block: 'center', behavior: 'instant' });
}

async function showChapter(id, scroll = false, historyMode = 'push') {
  const request = ++navigationRequest;
  requestedChapter = id;
  const status = document.querySelector('#load-status');
  const retry = document.querySelector('#retry-load');
  readingInteraction = false;
  clearTimeout(scrollTimer);
  reader.inert = true;
  status.hidden = false;
  status.textContent = 'Chargement du chapitre…';
  retry.hidden = true;
  if (historyMode === 'replace') history.replaceState(null, '', `#${id}`);
  else if (historyMode === 'push' && location.hash !== `#${id}`) history.pushState(null, '', `#${id}`);
  let loaded;
  try {
    loaded = await bookStore.load(id);
  } catch (error) {
    console.error('Could not load chapter:', error);
    if (request === navigationRequest) {
      status.textContent = `${error.message} Retry or choose another chapter.`;
      retry.hidden = false;
      document.querySelector('#chapter-select').value = currentChapter?.id ?? id;
    }
    return false;
  }
  if (request !== navigationRequest) return false;
  currentChapter = loaded;
  reader.inert = false;
  status.hidden = true;
  activeId = null;
  readingInteraction = false;
  clearTimeout(scrollTimer);
  const index = chapters.indexOf(currentChapter);
  document.querySelector('#chapter-select').value = id;
  document.querySelector('#chapter').textContent = currentChapter.label;
  document.querySelector('#excerpt-title').textContent = currentChapter.title;
  document.querySelector('#chapter-progress').textContent = `${index + 1} / ${chapters.length}`;
  const translatedCount = currentChapter.paragraphs.flatMap(p => p.sentences).filter(s => s.en).length;
  document.querySelector('#translation-badge').textContent = translatedCount ? `${translatedCount} aides en anglais` : 'Texte français';
  document.querySelector('#context').textContent = translatedCount
    ? 'Tap an underlined sentence for learning-focused English help.'
    : 'This chapter is available in full French. English help has not been prepared yet.';
  document.querySelector('#sample-button').hidden = !translatedCount;
  for (const selector of ['#previous-chapter', '#previous-bottom']) document.querySelector(selector).disabled = index === 0;
  for (const selector of ['#next-chapter', '#next-bottom']) document.querySelector(selector).disabled = index === chapters.length - 1;
  renderReader();
  if (scroll) {
    const heading = document.querySelector('#excerpt-title');
    heading.focus({ preventScroll: true });
    document.querySelector('.chapter-navigation').scrollIntoView({ block: 'start', behavior: 'instant' });
  }
  return true;
}

async function resumeReading() {
  const chapter = chapterForPosition(chapters, state.position);
  if (!chapter || !await showChapter(chapter.id)) return;
  const saved = findPosition(chapters, state.position);
  if (!saved) {
    announce('Your saved passage could not be found in this chapter.');
    return;
  }
  const position = state.position;
  focusPassage(document.getElementById(position) ? position : saved.paragraph.id);
}

function saveVisiblePosition() {
  if (!readingInteraction || !currentChapter) return;
  const sections = [...reader.children];
  const referenceLine = Math.min(140, innerHeight * 0.25);
  const visible = sections.find(section => {
    const rect = section.getBoundingClientRect();
    return rect.bottom > referenceLine && rect.top < innerHeight * 0.8;
  });
  if (visible) savePosition(visible.id, true);
}

async function toggleVocabulary(open) {
  const request = ++vocabularyRequest;
  vocabulary.hidden = !open;
  vocabularyToggle.setAttribute('aria-expanded', String(open));
  if (open) {
    document.querySelector('#vocabulary-close').focus({ preventScroll: true });
    const ids = [...new Set(state.words.map(entry => chapterForPosition(chapters, entry.unitId)?.id).filter(Boolean))];
    try {
      await Promise.all(ids.map(id => bookStore.load(id)));
    } catch (error) {
      console.error('Could not load saved vocabulary context:', error);
      announce(`${error.message} Close and reopen Mes mots to retry.`);
    }
    if (request === vocabularyRequest) updateSavedWords();
  }
  else vocabularyToggle.focus({ preventScroll: true });
}

async function loadText(path) {
  const response = await fetch(new URL(path, import.meta.url));
  if (!response.ok) throw new Error(`Could not load the book (HTTP ${response.status}). Please reload to try again.`);
  return response.text();
}

async function initialize() {
  try {
    cookiePath = new URL('./', location.href).pathname;
    const manifestUrl = new URL('./data/manifest.json', import.meta.url);
    const prepared = validateManifest(JSON.parse(await loadText('./data/manifest.json')));
    bookStore = createChapterStore(prepared, manifestUrl);
    chapters = bookStore.chapters;
    const saved = readCookie();
    let restoredFromCookie = false;
    if (saved) {
      try {
        state = parseState(saved);
        restoredFromCookie = true;
      } catch (error) {
        console.error('Could not restore reading state:', error);
        announce('The saved reading cookie could not be read. This session starts fresh; the cookie will be replaced when you next save.');
      }
    }
    const restored = restoreEdition(state, prepared.source_version, prepared.legacy_bookmarks_compatible);
    state = restored.state;
    if (restoredFromCookie) persist(state);
    if (restored.bookmarkReset) announce('The book edition or segmentation changed. Your words are kept, but the old bookmark was cleared rather than moved to different text.');
    if (restored.contextsReset) announce('The book edition changed. Your saved words are kept, but their old context links were cleared rather than showing different passages.');
    const select = document.querySelector('#chapter-select');
    select.replaceChildren(...chapters.map(chapter => {
      const option = document.createElement('option');
      option.value = chapter.id;
      option.textContent = `${chapter.label}${chapter.title !== chapter.label ? ` — ${chapter.title}` : ''}`;
      return option;
    }));
    select.disabled = false;
    select.addEventListener('change', () => showChapter(select.value, true));
    for (const selector of ['#previous-chapter', '#previous-bottom']) {
      document.querySelector(selector).addEventListener('click', () => showChapter(chapters[chapters.indexOf(currentChapter) - 1].id, true));
    }
    for (const selector of ['#next-chapter', '#next-bottom']) {
      document.querySelector(selector).addEventListener('click', () => showChapter(chapters[chapters.indexOf(currentChapter) + 1].id, true));
    }
    document.querySelector('#sample-button').addEventListener('click', () => {
      const sentence = currentChapter.paragraphs.flatMap(p => p.sentences).find(s => s.en);
      openSentence(sentence.id, true, true);
    });
    document.querySelector('#resume-button').addEventListener('click', resumeReading);
    const translatedCount = chapters.reduce((sum, chapter) => sum + chapter.translated_count, 0);
    const unitCount = chapters.reduce((sum, chapter) => sum + chapter.unit_count, 0);
    document.querySelector('#translation-coverage').textContent = `The complete French novel is here. English help: ${translatedCount} of ${unitCount} units published.`;
    document.querySelector('#translation-note').textContent = prepared.translation_policy === 'drafts-included'
      ? 'Learning-focused English drafts, not an independently reviewed English edition.'
      : 'Only translations marked reviewed in the local preparation workflow are published.';
    const initialChapter = chapters.find(chapter => chapter.id === location.hash.slice(1))?.id ?? 'ch01';
    document.querySelector('#retry-load').addEventListener('click', () => showChapter(requestedChapter, true, 'none'));
    window.addEventListener('hashchange', () => {
      const id = chapters.find(chapter => chapter.id === location.hash.slice(1))?.id ?? 'ch01';
      showChapter(id, true, 'none');
    });
    await showChapter(initialChapter, false, 'replace');
    document.querySelector('#excerpt-footer').hidden = false;
    document.querySelector('.chapter-bottom').hidden = false;
    if (state.position && !chapterForPosition(chapters, state.position)) announce('Your previous place could not be found in this edition. Your saved words are still available.');
    vocabularyToggle.addEventListener('click', () => toggleVocabulary(vocabulary.hidden));
    document.querySelector('#vocabulary-close').addEventListener('click', () => toggleVocabulary(false));
    document.addEventListener('keydown', event => {
      if (event.key === 'Escape' && activeId) closeSentence();
      else if (event.key === 'Escape' && !vocabulary.hidden) toggleVocabulary(false);
      if (['PageDown', 'PageUp', 'ArrowDown', 'ArrowUp', ' ', 'End', 'Home'].includes(event.key) &&
          !event.target.closest('button, select, input, textarea, #vocabulary')) readingInteraction = true;
    });
    for (const name of ['wheel', 'touchmove']) {
      document.addEventListener(name, event => {
        if (!event.target.closest('#vocabulary, select')) readingInteraction = true;
      }, { passive: true });
    }
    document.addEventListener('scroll', () => {
      clearTimeout(scrollTimer);
      scrollTimer = setTimeout(saveVisiblePosition, 250);
    }, { passive: true });
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'hidden') saveVisiblePosition();
    });
    window.addEventListener('pagehide', saveVisiblePosition);
  } catch (error) {
    console.error('Could not initialize reader:', error);
    document.querySelector('#load-status').textContent = `${error.message} The complete French source is available using the link below.`;
    const source = document.createElement('a');
    source.href = new URL('./les_trois_mousquetaires.html', import.meta.url).href;
    source.textContent = 'Read the complete French source';
    reader.replaceChildren(source);
  }
}

initialize();
