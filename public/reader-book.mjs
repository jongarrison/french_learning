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
  return book;
}

export function findPosition(chapters, position) {
  for (const chapter of chapters) {
    const paragraph = chapter.paragraphs.find(p =>
      p.id === position || `${p.id}-text` === position || p.sentences.some(s => s.id === position));
    if (paragraph) return { chapter, paragraph };
  }
  return null;
}
