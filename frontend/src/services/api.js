const API_BASE = import.meta.env.VITE_API_BASE || '/api'

export function getToken() {
  return localStorage.getItem('aivora_token') || ''
}

export function setToken(token) {
  if (token) {
    localStorage.setItem('aivora_token', token)
  } else {
    localStorage.removeItem('aivora_token')
  }
}

async function request(path, options = {}) {
  const token = getToken()
  const headers = {
    ...(options.headers || {}),
  }
  if (!(options.body instanceof FormData) && !headers['Content-Type']) {
    headers['Content-Type'] = 'application/json'
  }
  if (token) {
    headers['Authorization'] = `Bearer ${token}`
  }

  let res
  try {
    res = await fetch(`${API_BASE}${path}`, {
      ...options,
      headers,
    })
  } catch (err) {
    if (err?.name === 'AbortError') throw err
    throw new Error(
      'Cannot reach AIVORA backend server. Ensure the backend service is running on http://127.0.0.1:8000.'
    )
  }

  if (res.status === 401) {
    setToken('')
  }

  const contentType = res.headers.get('content-type') || ''
  const data = contentType.includes('application/json')
    ? await res.json().catch(() => ({}))
    : await res.text().catch(() => '')

  if (!res.ok) {
    const detail =
      typeof data === 'object' && data !== null
        ? data.detail || data.message || JSON.stringify(data)
        : data || `HTTP ${res.status}`
    const error = new Error(detail)
    error.status = res.status
    error.payload = data
    throw error
  }

  return data
}

export const api = {
  // System & Models
  getSystemStatus: (model, options = {}) => {
    const params = new URLSearchParams()
    if (model) params.set('model', model)
    const qs = params.toString()
    return request(`/system/status${qs ? `?${qs}` : ''}`, options)
  },
  getModels: (model, options = {}) => {
    const params = new URLSearchParams()
    if (model) params.set('model', model)
    const qs = params.toString()
    return request(`/system/models${qs ? `?${qs}` : ''}`, options)
  },
  retryGeminiConnection: (model, options = {}) => {
    const params = new URLSearchParams()
    if (model) params.set('model', model)
    const qs = params.toString()
    return request(`/system/gemini/retry${qs ? `?${qs}` : ''}`, {
      method: 'POST',
      ...options,
    })
  },

  // Auth
  guestSession: () => request('/auth/guest', { method: 'POST' }),
  register: (payload) =>
    request('/auth/register', { method: 'POST', body: JSON.stringify(payload) }),
  login: (payload) =>
    request('/auth/login', { method: 'POST', body: JSON.stringify(payload) }),
  logout: () => request('/auth/logout', { method: 'POST' }),
  me: () => request('/auth/me'),
  updateProfile: (payload) =>
    request('/auth/profile', { method: 'PATCH', body: JSON.stringify(payload) }),
  deleteAccount: (password) =>
    request('/auth/account', { method: 'DELETE', body: JSON.stringify({ password }) }),

  // Conversations
  listConversations: ({ page = 1, pageSize = 25, search = '', savedOnly = false } = {}) => {
    const params = new URLSearchParams({
      page: String(page),
      page_size: String(pageSize),
      saved_only: String(savedOnly),
    })
    if (search.trim()) params.set('search', search.trim())
    return request(`/conversations?${params.toString()}`)
  },
  createConversation: (payload = {}) =>
    request('/conversations', { method: 'POST', body: JSON.stringify(payload) }),
  getConversation: (id) => request(`/conversations/${id}`),
  updateConversation: (id, payload) =>
    request(`/conversations/${id}`, { method: 'PATCH', body: JSON.stringify(payload) }),
  deleteConversation: (id) =>
    request(`/conversations/${id}`, { method: 'DELETE' }),
  clearAllConversations: () =>
    request('/conversations', { method: 'DELETE' }),

  // Messages
  deleteMessage: (conversationId, messageId) =>
    request(`/conversations/${conversationId}/messages/${messageId}`, {
      method: 'DELETE',
    }),

  // Streaming Chat
  streamChat: async ({ payload, signal, onEvent }) => {
    const token = getToken()
    const res = await fetch(`${API_BASE}/chat/stream`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      body: JSON.stringify(payload),
      signal,
    })

    if (!res.ok) {
      const errData = await res.json().catch(() => ({}))
      const err = new Error(errData.detail || `Chat request failed (${res.status})`)
      err.status = res.status
      err.payload = errData
      throw err
    }

    const reader = res.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''

    while (true) {
      const { value, done } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      const lines = buffer.split('\n')
      buffer = lines.pop() || ''

      for (const line of lines) {
        const trimmed = line.trim()
        if (!trimmed) continue
        const jsonLine = trimmed.startsWith('data:') ? trimmed.slice(5).trim() : trimmed
        if (!jsonLine || jsonLine === '[DONE]') continue
        try {
          const parsed = JSON.parse(jsonLine)
          onEvent(parsed)
        } catch {
          // Ignore partial or malformed lines
        }
      }
    }

    if (buffer.trim()) {
      const trimmed = buffer.trim()
      const jsonLine = trimmed.startsWith('data:') ? trimmed.slice(5).trim() : trimmed
      if (jsonLine && jsonLine !== '[DONE]') {
        try {
          onEvent(JSON.parse(jsonLine))
        } catch {
          // Ignore
        }
      }
    }
  },

  // Documents
  listDocuments: () => request('/documents'),
  uploadDocument: (file) => {
    const form = new FormData()
    form.append('file', file)
    return request('/documents/upload', { method: 'POST', body: form })
  },
  deleteDocument: (id) => request(`/documents/${id}`, { method: 'DELETE' }),
  analyzeDocument: (payload) =>
    request('/documents/analyze', { method: 'POST', body: JSON.stringify(payload) }),
  compareDocuments: (payload) =>
    request('/documents/compare', { method: 'POST', body: JSON.stringify(payload) }),

  // Generated PDF / PPTX Files
  generatePdfFile: (payload, options = {}) =>
    request('/files/generate-pdf', {
      method: 'POST',
      body: JSON.stringify(payload),
      ...(options.signal ? { signal: options.signal } : {}),
    }),
  generatePptxFile: (payload, options = {}) =>
    request('/files/generate-pptx', {
      method: 'POST',
      body: JSON.stringify(payload),
      ...(options.signal ? { signal: options.signal } : {}),
    }),
  downloadGeneratedFileBlob: async (fileId, { inline = false } = {}) => {
    const token = getToken()
    const headers = {}
    if (token) headers.Authorization = `Bearer ${token}`
    const res = await fetch(
      `${API_BASE}/files/generated/${fileId}/download${inline ? '?inline=1' : ''}`,
      { headers }
    )
    if (!res.ok) {
      const errData = await res.json().catch(() => ({}))
      throw new Error(errData.detail || `Download failed (${res.status})`)
    }
    return res.blob()
  },

  // Images
  uploadImage: (file) => {
    const form = new FormData()
    form.append('file', file)
    return request('/images/upload', { method: 'POST', body: form })
  },
  generateImage: (payload, options = {}) =>
    request('/images/generate', {
      method: 'POST',
      body: JSON.stringify(payload),
      ...(options.signal ? { signal: options.signal } : {}),
    }),
  editImage: ({ prompt, imageFile = null, sourceImageId = null, model = null }, options = {}) => {
    const form = new FormData()
    form.append('prompt', prompt)
    if (imageFile) form.append('image', imageFile)
    if (sourceImageId !== null && sourceImageId !== undefined) {
      form.append('source_image_id', String(sourceImageId))
    }
    if (model) form.append('model', model)
    return request('/images/edit', {
      method: 'POST',
      body: form,
      ...(options.signal ? { signal: options.signal } : {}),
    })
  },

  // Voice transcription
  transcribeAudio: (audioBlob, { language = 'auto', filename = 'recording.webm' } = {}) => {
    const form = new FormData()
    form.append('audio', audioBlob, filename)
    form.append('language', language)
    return request('/voice/transcribe', { method: 'POST', body: form })
  },

  // Memories
  listMemories: () => request('/memories'),
  createMemory: (payload) =>
    request('/memories', { method: 'POST', body: JSON.stringify(payload) }),
  updateMemory: (id, payload) =>
    request(`/memories/${id}`, { method: 'PATCH', body: JSON.stringify(payload) }),
  deleteMemory: (id) => request(`/memories/${id}`, { method: 'DELETE' }),

  // Web Research
  webSearch: (query) =>
    request(`/research/search?q=${encodeURIComponent(query)}`),

  // Settings
  getSettings: () => request('/settings'),
  updateSettings: (payload) =>
    request('/settings', { method: 'PUT', body: JSON.stringify(payload) }),
}
