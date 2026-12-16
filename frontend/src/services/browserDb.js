import { openDB } from 'idb'

const DB_NAME = 'aivora_browser_db'
const DB_VERSION = 1

let dbPromise = null

export function getBrowserDb() {
  if (!dbPromise) {
    dbPromise = openDB(DB_NAME, DB_VERSION, {
      upgrade(db) {
        if (!db.objectStoreNames.contains('conversations')) {
          const convStore = db.createObjectStore('conversations', {
            keyPath: 'id',
            autoIncrement: true,
          })
          convStore.createIndex('updated_at', 'updated_at')
        }
        if (!db.objectStoreNames.contains('messages')) {
          const msgStore = db.createObjectStore('messages', {
            keyPath: 'id',
            autoIncrement: true,
          })
          msgStore.createIndex('conversation_id', 'conversation_id')
        }
        if (!db.objectStoreNames.contains('documents')) {
          const docStore = db.createObjectStore('documents', {
            keyPath: 'id',
            autoIncrement: true,
          })
          docStore.createIndex('created_at', 'created_at')
        }
        if (!db.objectStoreNames.contains('document_chunks')) {
          const chunkStore = db.createObjectStore('document_chunks', {
            keyPath: 'id',
            autoIncrement: true,
          })
          chunkStore.createIndex('document_id', 'document_id')
        }
        if (!db.objectStoreNames.contains('memories')) {
          const memStore = db.createObjectStore('memories', {
            keyPath: 'id',
            autoIncrement: true,
          })
          memStore.createIndex('updated_at', 'updated_at')
        }
        if (!db.objectStoreNames.contains('kv')) {
          db.createObjectStore('kv', { keyPath: 'key' })
        }
      },
    })
  }
  return dbPromise
}

// Test helper to reset singleton DB handle if indexedDB is replaced in tests
export function resetBrowserDbHandle() {
  dbPromise = null
}

const PII_PATTERNS = [
  /\b\d{3}-\d{2}-\d{4}\b/,
  /\b(?:\d[ -]*?){13,16}\b/,
  /(?:api[_-]?key|secret[_-]?key|password|passwd|private[_-]?key|bearer)\s*[:=]\s*\S+/i,
  /sk-[a-zA-Z0-9]{16,}/,
]

export function containsSensitivePii(text) {
  return PII_PATTERNS.some((re) => re.test(text || ''))
}

export const browserDb = {
  // Conversations
  async listConversations({ page = 1, pageSize = 25, search = '', savedOnly = false } = {}) {
    const db = await getBrowserDb()
    let all = await db.getAll('conversations')
    all.sort((a, b) => new Date(b.updated_at) - new Date(a.updated_at))
    if (savedOnly) {
      all = all.filter((c) => Boolean(c.is_saved))
    }
    const q = search.trim().toLowerCase()
    if (q) {
      all = all.filter((c) => (c.title || '').toLowerCase().includes(q))
    }
    const total = all.length
    const start = (page - 1) * pageSize
    return {
      total,
      page,
      page_size: pageSize,
      items: all.slice(start, start + pageSize),
    }
  },

  async createConversation({ title = 'New Conversation' } = {}) {
    const db = await getBrowserDb()
    const now = new Date().toISOString()
    const record = {
      title: (title || 'New Conversation').trim().slice(0, 200) || 'New Conversation',
      is_saved: false,
      summary: '',
      created_at: now,
      updated_at: now,
    }
    const id = await db.add('conversations', record)
    return { ...record, id }
  },

  async getConversation(id) {
    const db = await getBrowserDb()
    const conv = await db.get('conversations', Number(id))
    if (!conv) return null
    const messages = await db.getAllFromIndex('messages', 'conversation_id', Number(id))
    messages.sort((a, b) => a.id - b.id)
    return { conversation: conv, messages }
  },

  async updateConversation(id, patch) {
    const db = await getBrowserDb()
    const conv = await db.get('conversations', Number(id))
    if (!conv) return null
    const updated = {
      ...conv,
      ...(patch.title !== undefined ? { title: patch.title.trim().slice(0, 200) || conv.title } : {}),
      ...(patch.is_saved !== undefined ? { is_saved: Boolean(patch.is_saved) } : {}),
      ...(patch.summary !== undefined ? { summary: patch.summary } : {}),
      ...(patch.backend_conversation_id !== undefined
        ? { backend_conversation_id: patch.backend_conversation_id }
        : {}),
      updated_at: new Date().toISOString(),
    }
    await db.put('conversations', updated)
    return updated
  },

  async deleteConversation(id) {
    const db = await getBrowserDb()
    const numId = Number(id)
    const tx = db.transaction(['conversations', 'messages'], 'readwrite')
    await tx.objectStore('conversations').delete(numId)
    const idx = tx.objectStore('messages').index('conversation_id')
    let cursor = await idx.openCursor(numId)
    while (cursor) {
      await cursor.delete()
      cursor = await cursor.continue()
    }
    await tx.done
  },

  async clearAllConversations() {
    const db = await getBrowserDb()
    const tx = db.transaction(['conversations', 'messages'], 'readwrite')
    await tx.objectStore('messages').clear()
    await tx.objectStore('conversations').clear()
    await tx.done
  },

  // Messages
  async addMessage({ conversation_id, role, content, metadata = {} }) {
    const db = await getBrowserDb()
    const now = new Date().toISOString()
    const record = {
      conversation_id: Number(conversation_id),
      role,
      content,
      metadata,
      created_at: now,
    }
    const id = await db.add('messages', record)
    const conv = await db.get('conversations', Number(conversation_id))
    if (conv) {
      await db.put('conversations', { ...conv, updated_at: now })
    }
    return { ...record, id }
  },

  async updateMessage(id, patch) {
    const db = await getBrowserDb()
    const msg = await db.get('messages', Number(id))
    if (!msg) return null
    const updated = { ...msg, ...patch }
    await db.put('messages', updated)
    return updated
  },

  async deleteMessage(id) {
    const db = await getBrowserDb()
    await db.delete('messages', Number(id))
  },

  async deleteMessagesAfter(conversationId, messageId) {
    const db = await getBrowserDb()
    const tx = db.transaction('messages', 'readwrite')
    const idx = tx.objectStore('messages').index('conversation_id')
    let cursor = await idx.openCursor(Number(conversationId))
    while (cursor) {
      if (cursor.value.id > Number(messageId)) {
        await cursor.delete()
      }
      cursor = await cursor.continue()
    }
    await tx.done
  },

  // Documents & Chunks
  async listDocuments() {
    const db = await getBrowserDb()
    const docs = await db.getAll('documents')
    docs.sort((a, b) => new Date(b.created_at) - new Date(a.created_at))
    return docs
  },

  async saveDocumentWithChunks(docMeta, chunks) {
    const db = await getBrowserDb()
    const now = new Date().toISOString()
    const docRecord = {
      ...docMeta,
      chunk_count: chunks.length,
      processing_state: chunks.length > 0 ? 'indexed' : 'no_extractable_text',
      created_at: now,
    }
    const docId = await db.add('documents', docRecord)

    const tx = db.transaction('document_chunks', 'readwrite')
    const store = tx.objectStore('document_chunks')
    for (const chunk of chunks) {
      await store.add({
        document_id: docId,
        chunk_index: chunk.chunk_index,
        page_number: chunk.page_number ?? null,
        content: chunk.content,
        created_at: now,
      })
    }
    await tx.done
    return { ...docRecord, id: docId }
  },

  async getChunksForDocuments(docIds = []) {
    const db = await getBrowserDb()
    const allChunks = []
    for (const docId of docIds) {
      const list = await db.getAllFromIndex('document_chunks', 'document_id', Number(docId))
      allChunks.push(...list)
    }
    return allChunks
  },

  async deleteDocument(docId) {
    const db = await getBrowserDb()
    const numId = Number(docId)
    const tx = db.transaction(['documents', 'document_chunks'], 'readwrite')
    await tx.objectStore('documents').delete(numId)
    const idx = tx.objectStore('document_chunks').index('document_id')
    let cursor = await idx.openCursor(numId)
    while (cursor) {
      await cursor.delete()
      cursor = await cursor.continue()
    }
    await tx.done
  },

  async clearAllDocuments() {
    const db = await getBrowserDb()
    const tx = db.transaction(['documents', 'document_chunks'], 'readwrite')
    await tx.objectStore('document_chunks').clear()
    await tx.objectStore('documents').clear()
    await tx.done
  },

  // Memories
  async listMemories() {
    const db = await getBrowserDb()
    const list = await db.getAll('memories')
    list.sort((a, b) => new Date(b.updated_at) - new Date(a.updated_at))
    return list
  },

  async createMemory({ category = 'preference', content, source = 'user' }) {
    const cleaned = (content || '').trim()
    if (cleaned.length < 2) {
      throw new Error('Memory content must be at least 2 characters.')
    }
    if (source === 'auto' && containsSensitivePii(cleaned)) {
      throw new Error('Sensitive personal information is never stored automatically.')
    }
    const db = await getBrowserDb()
    const now = new Date().toISOString()
    const record = {
      category: (category || 'preference').trim().slice(0, 40),
      content: cleaned,
      source,
      created_at: now,
      updated_at: now,
    }
    const id = await db.add('memories', record)
    return { ...record, id }
  },

  async updateMemory(id, patch) {
    const db = await getBrowserDb()
    const mem = await db.get('memories', Number(id))
    if (!mem) return null
    const nextContent =
      patch.content !== undefined ? patch.content.trim() : mem.content
    if (nextContent.length < 2) {
      throw new Error('Memory content must be at least 2 characters.')
    }
    const updated = {
      ...mem,
      ...(patch.category !== undefined ? { category: patch.category.trim() } : {}),
      content: nextContent,
      updated_at: new Date().toISOString(),
    }
    await db.put('memories', updated)
    return updated
  },

  async deleteMemory(id) {
    const db = await getBrowserDb()
    await db.delete('memories', Number(id))
  },

  // Settings & Local Profile
  async getSettings(defaults) {
    const db = await getBrowserDb()
    const row = await db.get('kv', 'settings')
    return { ...defaults, ...(row?.value || {}) }
  },

  async saveSettings(settings) {
    const db = await getBrowserDb()
    await db.put('kv', { key: 'settings', value: settings })
    return settings
  },

  async getProfile() {
    const db = await getBrowserDb()
    const row = await db.get('kv', 'profile')
    return (
      row?.value || {
        username: 'browser_user',
        full_name: 'AIVORA Explorer',
        email: 'Local Browser Workspace (IndexedDB)',
      }
    )
  },

  async saveProfile(profile) {
    const db = await getBrowserDb()
    const existing = await this.getProfile()
    const next = { ...existing, ...profile }
    await db.put('kv', { key: 'profile', value: next })
    return next
  },
}
