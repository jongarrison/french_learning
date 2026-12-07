export function validatePreparedBook(book) {
  if (
    book?.format_version !== 1 || !/^[a-f0-9]{64}$/u.test(book.source_version) ||
    typeof book.legacy_bookmarks_compatible !== 'boolean' ||
    !['drafts-included', 'reviewed-only'].includes(book.translation_policy) ||
    !Array.isArray(book.chapters) || book.chapters.length !== 69
  ) {
    throw new Error('The prepared book is missing or has an unsupported format. Run the translation workflow export.');
  }
  const ids = new Set();
  for (const chapter of book.chapters) {
    validateChapter(chapter, ids);
  }
  return book;
}

function validateChapter(chapter, ids = new Set()) {
    if (
      typeof chapter.id !== 'string' || ids.has(chapter.id) ||
      typeof chapter.label !== 'string' || typeof chapter.title !== 'string' ||
      !Array.isArray(chapter.paragraphs) || !chapter.paragraphs.length
    ) throw new Error('The prepared book contains an invalid chapter.');
    ids.add(chapter.id);
    for (const paragraph of chapter.paragraphs) {
      if (typeof paragraph.id !== 'string' || ids.has(paragraph.id) || !Array.isArray(paragraph.sentences) || !paragraph.sentences.length) {
        throw new Error('The prepared book contains an invalid paragraph.');
      }
      ids.add(paragraph.id);
      for (const sentence of paragraph.sentences) {
        if (
          typeof sentence.id !== 'string' || ids.has(sentence.id) ||
          typeof sentence.fr !== 'string' || !sentence.fr.trim() ||
          (sentence.en !== null && (typeof sentence.en !== 'string' || !sentence.en.trim()))
        ) throw new Error('The prepared book contains a missing or invalid translation unit.');
        ids.add(sentence.id);
      }
    }
}

export function findPosition(chapters, position) {
  for (const chapter of chapters) {
    const paragraph = chapter.paragraphs?.find(p =>
      p.id === position || `${p.id}-text` === position || p.sentences.some(s => s.id === position));
    if (paragraph) return { chapter, paragraph };
  }
  return null;
}

export function validateManifest(manifest) {
  if (manifest?.format_version !== 1 || !/^[a-f0-9]{64}$/u.test(manifest.source_version) ||
      !/^[a-f0-9]{64}$/u.test(manifest.release) ||
      typeof manifest.legacy_bookmarks_compatible !== 'boolean' ||
      !['drafts-included', 'reviewed-only'].includes(manifest.translation_policy) ||
      !Array.isArray(manifest.chapters) || manifest.chapters.length !== 69) {
    throw new Error('The chapter manifest has an unsupported format.');
  }
  const ids = new Set();
  for (const chapter of manifest.chapters) {
    if (!/^(?:ch\d{2}|preface|epilogue)$/u.test(chapter.id) || ids.has(chapter.id) ||
        typeof chapter.label !== 'string' || typeof chapter.title !== 'string' ||
        chapter.url !== `chapters/${manifest.release}/${chapter.id}.json` ||
        !Number.isInteger(chapter.paragraph_count) || chapter.paragraph_count < 1 ||
        !Number.isInteger(chapter.unit_count) || chapter.unit_count < 1 ||
        !Number.isInteger(chapter.translated_count) || chapter.translated_count < 0 ||
        chapter.translated_count > chapter.unit_count) {
      throw new Error('The chapter manifest contains invalid metadata.');
    }
    ids.add(chapter.id);
  }
  return manifest;
}

export function chapterForPosition(chapters, position) {
  return typeof position === 'string'
    ? chapters.find(chapter => position.startsWith(`${chapter.id}-p`))
    : undefined;
}

export function createChapterStore(manifest, manifestUrl, fetcher = fetch) {
  const pending = new Map();
  const chapters = manifest.chapters.map(chapter => ({ ...chapter }));
  async function load(id) {
    const metadata = chapters.find(chapter => chapter.id === id);
    if (!metadata) throw new Error('The selected chapter does not exist.');
    if (metadata.paragraphs) return metadata;
    if (pending.has(id)) return pending.get(id);
    const request = (async () => {
      const response = await fetcher(new URL(metadata.url, manifestUrl));
      if (!response.ok) throw new Error(`Could not load ${metadata.label} (HTTP ${response.status}).`);
      const payload = await response.json();
      const chapter = payload.chapter;
      if (payload.format_version !== 1 || payload.source_version !== manifest.source_version ||
          payload.release !== manifest.release || chapter?.id !== id ||
          chapter.label !== metadata.label || chapter.title !== metadata.title ||
          chapter.paragraphs?.length !== metadata.paragraph_count) {
        throw new Error('Chapter content does not match the manifest.');
      }
      validateChapter(chapter);
      const units = chapter.paragraphs.flatMap(paragraph => paragraph.sentences);
      if (units.length !== metadata.unit_count ||
          units.filter(unit => unit.en !== null).length !== metadata.translated_count ||
          chapter.paragraphs.some(paragraph => !paragraph.id.startsWith(`${id}-p`) ||
            paragraph.sentences.some(unit => !unit.id.startsWith(`${paragraph.id}-s`)))) {
        throw new Error('Chapter units do not match the manifest.');
      }
      metadata.paragraphs = chapter.paragraphs;
      return metadata;
    })();
    pending.set(id, request);
    try {
      return await request;
    } finally {
      pending.delete(id);
    }
  }
  return { chapters, load };
}
