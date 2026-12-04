/**
 * @fileoverview IndexedDB (`lr_study_db`) persistence layer for PDFs, cached transcripts,
 * user notes, bookmarks, flashcard progress, and Markdown study export.
 * Automatically falls back to an isolated in-memory store when `indexedDB` is unavailable
 * or fails (e.g., Node.js tests or restricted browser contexts). Zero DOM creation.
 */

const DB_NAME = 'lr_study_db';
const DB_VERSION = 1;
const STORES = ['pdfs', 'transcripts', 'notes', 'bookmarks', 'flashcards'];

/**
 * Generate a unique identifier with a readable prefix.
 *
 * @param {string} prefix - Prefix for the generated ID.
 * @returns {string} Unique ID string.
 */
function generateId(prefix) {
  const rand = Math.random().toString(36).slice(2, 8);
  return `${prefix}_${Date.now()}_${rand}`;
}

/**
 * Open the IndexedDB database and create required object stores/indexes on upgrade.
 *
 * @param {IDBFactory} idbFactory - Browser `indexedDB` factory.
 * @returns {Promise<IDBDatabase>} Opened database instance.
 */
function openIndexedDb(idbFactory) {
  return new Promise((resolve, reject) => {
    try {
      const req = idbFactory.open(DB_NAME, DB_VERSION);
      req.onupgradeneeded = () => {
        const db = req.result;
        if (!db.objectStoreNames.contains('pdfs')) {
          db.createObjectStore('pdfs', { keyPath: 'id' });
        }
        if (!db.objectStoreNames.contains('transcripts')) {
          db.createObjectStore('transcripts', { keyPath: 'path' });
        }
        if (!db.objectStoreNames.contains('notes')) {
          const notes = db.createObjectStore('notes', { keyPath: 'id' });
          notes.createIndex('lectureId', 'lectureId', { unique: false });
        }
        if (!db.objectStoreNames.contains('bookmarks')) {
          const bms = db.createObjectStore('bookmarks', { keyPath: 'id' });
          bms.createIndex('lectureId', 'lectureId', { unique: false });
        }
        if (!db.objectStoreNames.contains('flashcards')) {
          db.createObjectStore('flashcards', { keyPath: 'lectureId' });
        }
      };
      req.onblocked = () => reject(new Error('IndexedDB open blocked'));
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error || new Error('IndexedDB open failed'));
    } catch (err) {
      reject(err);
    }
  });
}

/**
 * Wrap an IDBRequest in a Promise.
 *
 * @template T
 * @param {IDBRequest<T>} req - IndexedDB request.
 * @returns {Promise<T>} Request result.
 */
function reqToPromise(req) {
  return new Promise((resolve, reject) => {
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error || new Error('IndexedDB request failed'));
  });
}

/**
 * Create an isolated study store instance backed by IndexedDB with automatic
 * graceful fallback to in-memory Maps.
 *
 * @param {object} [options] - Store options.
 * @param {IDBFactory | null} [options.indexedDB] - Optional IndexedDB factory override.
 * @returns {object} Study store API object.
 */
export function createStudyStore(options = {}) {
  const idbFactory = options.indexedDB !== undefined ? options.indexedDB : globalThis.indexedDB;

  /** @type {Record<string, Map<string, any>>} */
  const mem = Object.fromEntries(STORES.map((name) => [name, new Map()]));

  /** @type {Promise<IDBDatabase | null> | null} */
  let dbPromise = null;

  async function getDb() {
    if (!idbFactory || typeof idbFactory.open !== 'function') {
      return null;
    }
    if (!dbPromise) {
      dbPromise = openIndexedDb(idbFactory)
        .then((db) => {
          if (db) {
            db.onclose = () => {
              dbPromise = null;
            };
            db.onversionchange = () => {
              dbPromise = null;
              try {
                db.close();
              } catch {
                // ignore close errors
              }
            };
          }
          return db;
        })
        .catch(() => {
          dbPromise = null;
          return null;
        });
    }
    return dbPromise;
  }

  async function withStore(storeName, mode, idbOp, memOp) {
    const db = await getDb();
    if (!db) {
      return memOp(mem[storeName]);
    }
    const tx = db.transaction(storeName, mode);
    const store = tx.objectStore(storeName);
    const txDone = new Promise((resolve, reject) => {
      tx.oncomplete = () => resolve();
      tx.onabort = () => reject(tx.error || new Error('IndexedDB transaction aborted'));
      tx.onerror = () => reject(tx.error || new Error('IndexedDB transaction failed'));
    });
    txDone.catch(() => {});
    const [result] = await Promise.all([idbOp(store), txDone]);
    return result;
  }

  /**
   * Save or update a PDF record in `pdfs`.
   *
   * @param {object} record - PDF metadata/blob record.
   * @returns {Promise<object>} Saved record with guaranteed `id` and `updatedAt`.
   */
  async function savePdf(record) {
    const now = new Date().toISOString();
    const item = {
      ...record,
      id: record?.id || generateId('pdf'),
      createdAt: record?.createdAt || now,
      updatedAt: now,
    };
    await withStore(
      'pdfs',
      'readwrite',
      (s) => reqToPromise(s.put(item)),
      (m) => m.set(item.id, item)
    );
    return item;
  }

  /**
   * Retrieve a PDF record by ID.
   *
   * @param {string} id - PDF record ID.
   * @returns {Promise<object | null>} Stored PDF record, or null if not found.
   */
  async function getPdf(id) {
    if (!id) return null;
    const res = await withStore(
      'pdfs',
      'readonly',
      (s) => reqToPromise(s.get(id)),
      (m) => m.get(id)
    );
    return res || null;
  }

  /**
   * List all saved PDF records, ordered most-recently-updated first.
   *
   * @returns {Promise<Array<object>>} Array of PDF records.
   */
  async function listPdfs() {
    const items = await withStore(
      'pdfs',
      'readonly',
      (s) => reqToPromise(s.getAll()),
      (m) => Array.from(m.values())
    );
    return (items || []).slice().sort((a, b) => String(b.updatedAt || '').localeCompare(String(a.updatedAt || '')));
  }

  /**
   * Delete a PDF record by ID.
   *
   * @param {string} id - PDF record ID.
   * @returns {Promise<void>}
   */
  async function deletePdf(id) {
    if (!id) return;
    await withStore(
      'pdfs',
      'readwrite',
      (s) => reqToPromise(s.delete(id)),
      (m) => m.delete(id)
    );
  }

  /**
   * Cache transcript or note text by repository path.
   *
   * @param {string} path - Repository-relative path or cache key.
   * @param {string} text - Raw text content.
   * @returns {Promise<void>}
   */
  async function cacheTranscript(path, text) {
    if (!path || typeof text !== 'string') return;
    const entry = { path, text, cachedAt: new Date().toISOString() };
    await withStore(
      'transcripts',
      'readwrite',
      (s) => reqToPromise(s.put(entry)),
      (m) => m.set(path, entry)
    );
  }

  /**
   * Retrieve cached transcript or note text by repository path.
   *
   * @param {string} path - Repository-relative path or cache key.
   * @returns {Promise<string | null>} Cached text or null.
   */
  async function getCachedTranscript(path) {
    if (!path) return null;
    const entry = await withStore(
      'transcripts',
      'readonly',
      (s) => reqToPromise(s.get(path)),
      (m) => m.get(path)
    );
    return entry && typeof entry.text === 'string' ? entry.text : null;
  }

  /**
   * Save or update a study note linked to a lecture.
   *
   * @param {object} note - Note object (`lectureId`, `content`, optional `pageNumber`, `timestamp`, `id`).
   * @returns {Promise<object>} Saved note with guaranteed `id`.
   */
  async function saveNote(note) {
    const now = new Date().toISOString();
    const item = {
      ...note,
      id: note?.id || generateId('note'),
      lectureId: note?.lectureId || '',
      createdAt: note?.createdAt || now,
      updatedAt: now,
    };
    await withStore(
      'notes',
      'readwrite',
      (s) => reqToPromise(s.put(item)),
      (m) => m.set(item.id, item)
    );
    return item;
  }

  /**
   * Get all notes for a given lecture ID.
   *
   * @param {string} lectureId - Lecture identifier.
   * @returns {Promise<Array<object>>} Notes for the lecture.
   */
  async function getNotesForLecture(lectureId) {
    if (!lectureId) return [];
    const items = await withStore(
      'notes',
      'readonly',
      (s) => reqToPromise(s.index('lectureId').getAll(lectureId)),
      (m) => Array.from(m.values()).filter((n) => n.lectureId === lectureId)
    );
    return (items || []).slice().sort((a, b) => String(a.createdAt || '').localeCompare(String(b.createdAt || '')));
  }

  /**
   * Delete a study note by ID.
   *
   * @param {string} noteId - Note ID.
   * @returns {Promise<void>}
   */
  async function deleteNote(noteId) {
    if (!noteId) return;
    await withStore(
      'notes',
      'readwrite',
      (s) => reqToPromise(s.delete(noteId)),
      (m) => m.delete(noteId)
    );
  }

  /**
   * Save or update a bookmark linked to a lecture.
   *
   * @param {object} bm - Bookmark object (`lectureId`, optional `pageNumber`, `timestamp`, `label`, `id`).
   * @returns {Promise<object>} Saved bookmark with guaranteed `id`.
   */
  async function saveBookmark(bm) {
    const now = new Date().toISOString();
    const item = {
      ...bm,
      id: bm?.id || generateId('bm'),
      lectureId: bm?.lectureId || '',
      createdAt: bm?.createdAt || now,
    };
    await withStore(
      'bookmarks',
      'readwrite',
      (s) => reqToPromise(s.put(item)),
      (m) => m.set(item.id, item)
    );
    return item;
  }

  /**
   * Get all bookmarks for a given lecture ID.
   *
   * @param {string} lectureId - Lecture identifier.
   * @returns {Promise<Array<object>>} Bookmarks for the lecture.
   */
  async function getBookmarksForLecture(lectureId) {
    if (!lectureId) return [];
    const items = await withStore(
      'bookmarks',
      'readonly',
      (s) => reqToPromise(s.index('lectureId').getAll(lectureId)),
      (m) => Array.from(m.values()).filter((b) => b.lectureId === lectureId)
    );
    return (items || []).slice().sort((a, b) => String(a.createdAt || '').localeCompare(String(b.createdAt || '')));
  }

  /**
   * Delete a bookmark by ID.
   *
   * @param {string} bmId - Bookmark ID.
   * @returns {Promise<void>}
   */
  async function deleteBookmark(bmId) {
    if (!bmId) return;
    await withStore(
      'bookmarks',
      'readwrite',
      (s) => reqToPromise(s.delete(bmId)),
      (m) => m.delete(bmId)
    );
  }

  /**
   * Get saved flashcard review progress map for a lecture.
   *
   * @param {string} lectureId - Lecture identifier.
   * @returns {Promise<Record<string, object>>} Progress map keyed by card ID.
   */
  async function getFlashcardProgress(lectureId) {
    if (!lectureId) return {};
    const entry = await withStore(
      'flashcards',
      'readonly',
      (s) => reqToPromise(s.get(lectureId)),
      (m) => m.get(lectureId)
    );
    return entry && entry.progressMap && typeof entry.progressMap === 'object' ? entry.progressMap : {};
  }

  /**
   * Save flashcard review progress map for a lecture.
   *
   * @param {string} lectureId - Lecture identifier.
   * @param {Record<string, object>} progressMap - Progress map keyed by card ID.
   * @returns {Promise<Record<string, object>>} Saved progress map.
   */
  async function saveFlashcardProgress(lectureId, progressMap) {
    const safeMap = progressMap && typeof progressMap === 'object' ? progressMap : {};
    if (!lectureId) return safeMap;
    const entry = { lectureId, progressMap: safeMap, updatedAt: new Date().toISOString() };
    await withStore(
      'flashcards',
      'readwrite',
      (s) => reqToPromise(s.put(entry)),
      (m) => m.set(lectureId, entry)
    );
    return safeMap;
  }

  return {
    savePdf,
    getPdf,
    listPdfs,
    deletePdf,
    cacheTranscript,
    getCachedTranscript,
    saveNote,
    getNotesForLecture,
    deleteNote,
    saveBookmark,
    getBookmarksForLecture,
    deleteBookmark,
    getFlashcardProgress,
    saveFlashcardProgress,
    exportStudyMarkdown,
  };
}

/**
 * Format a lecture's bookmarks and study notes into a portable Markdown document.
 *
 * @param {object | null | undefined} lecture - Lecture metadata object.
 * @param {Array<object>} [notes=[]] - User notes for the lecture.
 * @param {Array<object>} [bookmarks=[]] - User bookmarks for the lecture.
 * @returns {string} Formatted Markdown string.
 */
export function exportStudyMarkdown(lecture, notes = [], bookmarks = []) {
  const title = lecture?.title || lecture?.id || '강의 학습 노트';
  const course = lecture?.course ? `[${lecture.course}] ` : '';
  const date = lecture?.date ? `${lecture.date} | ` : '';
  const lines = [`# ${date}${course}${title}`, ''];

  const safeBookmarks = Array.isArray(bookmarks) ? bookmarks : [];
  const safeNotes = Array.isArray(notes) ? notes : [];

  lines.push('## 북마크');
  if (safeBookmarks.length === 0) {
    lines.push('- (등록된 북마크 없음)');
  } else {
    for (const bm of safeBookmarks) {
      const refs = [];
      if (bm.pageNumber) refs.push(`p.${bm.pageNumber}`);
      if (bm.timestamp) refs.push(`[${bm.timestamp}]`);
      const prefix = refs.length ? `${refs.join(' ')} ` : '';
      lines.push(`- ${prefix}${bm.label || '북마크'}`);
    }
  }
  lines.push('');

  lines.push('## 내 필기');
  if (safeNotes.length === 0) {
    lines.push('- (작성된 필기 없음)');
  } else {
    for (const note of safeNotes) {
      const refs = [];
      if (note.pageNumber) refs.push(`p.${note.pageNumber}`);
      if (note.timestamp) refs.push(`[${note.timestamp}]`);
      const header = refs.length ? `### ${refs.join(' ')}` : '### 메모';
      lines.push(header);
      lines.push(String(note.content || '').trim());
      lines.push('');
    }
  }

  return lines.join('\n').trimEnd() + '\n';
}

const defaultStore = createStudyStore();

export const savePdf = (...args) => defaultStore.savePdf(...args);
export const getPdf = (...args) => defaultStore.getPdf(...args);
export const listPdfs = (...args) => defaultStore.listPdfs(...args);
export const deletePdf = (...args) => defaultStore.deletePdf(...args);
export const cacheTranscript = (...args) => defaultStore.cacheTranscript(...args);
export const getCachedTranscript = (...args) => defaultStore.getCachedTranscript(...args);
export const saveNote = (...args) => defaultStore.saveNote(...args);
export const getNotesForLecture = (...args) => defaultStore.getNotesForLecture(...args);
export const deleteNote = (...args) => defaultStore.deleteNote(...args);
export const saveBookmark = (...args) => defaultStore.saveBookmark(...args);
export const getBookmarksForLecture = (...args) => defaultStore.getBookmarksForLecture(...args);
export const deleteBookmark = (...args) => defaultStore.deleteBookmark(...args);
export const getFlashcardProgress = (...args) => defaultStore.getFlashcardProgress(...args);
export const saveFlashcardProgress = (...args) => defaultStore.saveFlashcardProgress(...args);
