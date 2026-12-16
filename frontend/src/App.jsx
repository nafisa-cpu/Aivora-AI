import React, { useCallback, useEffect, useRef, useState } from 'react'
import { Loader2, X } from 'lucide-react'
import { detectDocumentGenerationIntent } from './ai/documentIntent'
import { detectImageGenerationIntent } from './ai/imageIntent'
import { ChatArea } from './components/ChatArea'
import { DocumentsModal } from './components/DocumentsModal'
import { MemoryModal } from './components/MemoryModal'
import { SettingsModal } from './components/SettingsModal'
import { Sidebar } from './components/Sidebar'
import { useVoice } from './hooks/useVoice'
import { AuthPage } from './pages/AuthPage'
import { api, getToken, setToken } from './services/api'
import { browserDb, containsSensitivePii } from './services/browserDb'
import {
  chunkExtractedPages,
  extractPagesFromBuffer,
  retrieveRelevantChunks,
} from './services/browserDocuments'

const DEFAULT_SETTINGS = {
  theme: 'dark',
  language: 'auto',
  preferred_gemini_model: 'gemini-3.1-flash-lite',
  model_default_v: 3,
  preferred_cloudflare_image_model: '@cf/black-forest-labs/flux-1-schnell',
  response_style: 'balanced',
  memory_enabled: true,
  voice_auto_speak: false,
  voice_rate: 1.0,
  voice_uri: '',
}

export default function App() {
  const [bootLoading, setBootLoading] = useState(true)
  const [user, setUser] = useState(null)
  const [settings, setSettings] = useState(DEFAULT_SETTINGS)

  const [sidebarCollapsed, setSidebarCollapsed] = useState(false)
  const [mobileSidebarOpen, setMobileSidebarOpen] = useState(false)
  const [activePanel, setActivePanel] = useState(null) // 'documents' | 'memory' | 'settings' | 'profile'

  const [conversations, setConversations] = useState([])
  const [totalConversations, setTotalConversations] = useState(0)
  const [convPage, setConvPage] = useState(1)
  const [searchQuery, setSearchQuery] = useState('')
  const [filterSaved, setFilterSaved] = useState(false)
  const [activeConversation, setActiveConversation] = useState(null)
  const [messages, setMessages] = useState([])

  const [documents, setDocuments] = useState([])
  const [selectedDocIds, setSelectedDocIds] = useState([])
  const [memories, setMemories] = useState([])

  const [selectedGeminiModel, setSelectedGeminiModel] = useState(
    DEFAULT_SETTINGS.preferred_gemini_model
  )
  const [geminiStatus, setGeminiStatus] = useState({
    state: 'checking', // 'checking' | 'connected' | 'not_configured' | 'auth_error' | 'rate_limited' | 'model_missing' | 'stopped'
    message: '',
    models: [],
    imageModel: DEFAULT_SETTINGS.preferred_cloudflare_image_model,
    editImageModel: '@cf/black-forest-labs/flux-2-klein-4b',
    imageModelAvailable: false,
  })
  const [backendUser, setBackendUser] = useState(null)
  const [showAuthModal, setShowAuthModal] = useState(false)

  const [isOnline, setIsOnline] = useState(
    typeof navigator !== 'undefined' ? navigator.onLine : true
  )
  const [webResearchEnabled, setWebResearchEnabled] = useState(false)
  const [codingMode, setCodingMode] = useState(false)
  const [imageGenMode, setImageGenMode] = useState(false)
  const [attachedImage, setAttachedImage] = useState(null)

  const [streaming, setStreaming] = useState(false)
  const abortRef = useRef(null)
  const inFlightRequestRef = useRef(false)
  const lastSubmissionRef = useRef({ key: '', ts: 0 })
  const streamCancelledByNavRef = useRef(false)
  const didInitRef = useRef(false)
  const geminiCheckInFlightRef = useRef(null)
  const authInFlightRef = useRef(null)
  const transcribeAudioRef = useRef(null)

  const voice = useVoice({
    language:
      settings.language === 'hi'
        ? 'hi-IN'
        : settings.language === 'kn'
        ? 'kn-IN'
        : 'en-US',
    rate: settings.voice_rate || 1.0,
    voiceURI: settings.voice_uri || '',
    onTranscribeAudio: async (audioBlob, mimeType, filename) => {
      if (typeof transcribeAudioRef.current !== 'function') {
        throw new Error('Voice transcription handler is unavailable.')
      }
      return transcribeAudioRef.current(audioBlob, mimeType, filename)
    },
  })

  useEffect(() => {
    const root = document.documentElement
    if (settings.theme === 'light') {
      root.classList.remove('dark')
    } else {
      root.classList.add('dark')
    }
  }, [settings.theme])

  useEffect(() => {
    const onOnline = () => setIsOnline(true)
    const onOffline = () => setIsOnline(false)
    window.addEventListener('online', onOnline)
    window.addEventListener('offline', onOffline)
    return () => {
      window.removeEventListener('online', onOnline)
      window.removeEventListener('offline', onOffline)
    }
  }, [])

  const loadConversations = useCallback(
    async ({ page = 1, append = false } = {}) => {
      const res = await browserDb.listConversations({
        page,
        pageSize: 25,
        search: searchQuery,
        savedOnly: filterSaved,
      })
      setTotalConversations(res.total || 0)
      setConvPage(page)
      setConversations((prev) => (append ? [...prev, ...res.items] : res.items))
    },
    [filterSaved, searchQuery]
  )

  const refreshDocuments = useCallback(async () => {
    const docs = await browserDb.listDocuments()
    setDocuments(docs)
  }, [])

  const refreshMemories = useCallback(async () => {
    const mems = await browserDb.listMemories()
    setMemories(mems)
  }, [])

  const checkGeminiConnection = useCallback(
    async (modelOverride, forceRefresh = false) => {
      if (geminiCheckInFlightRef.current && !forceRefresh) {
        return geminiCheckInFlightRef.current
      }
      const targetModel = modelOverride || selectedGeminiModel
      setGeminiStatus((prev) => ({ ...prev, state: 'checking' }))
      const promise = (async () => {
        try {
          const res = forceRefresh
            ? await api.retryGeminiConnection(targetModel)
            : await api.getSystemStatus(targetModel)
          const info = res.gemini || {}
          setGeminiStatus({
            state: info.state || (res.gemini_available ? 'connected' : 'not_configured'),
            message: info.message || '',
            models: res.installed_models || info.installed_models || [],
            imageModel:
              res.default_image_model ||
              DEFAULT_SETTINGS.preferred_cloudflare_image_model,
            editImageModel:
              res.default_image_edit_model ||
              '@cf/black-forest-labs/flux-2-klein-4b',
            imageModelAvailable: Boolean(res.image_configured),
          })
        } catch (err) {
          setGeminiStatus((prev) => ({
            ...prev,
            state: 'stopped',
            message:
              err?.message ||
              'Cannot reach AIVORA backend on http://127.0.0.1:8000.',
          }))
        } finally {
          geminiCheckInFlightRef.current = null
        }
      })()
      geminiCheckInFlightRef.current = promise
      return promise
    },
    [selectedGeminiModel]
  )

  const ensureBackendAuth = useCallback(async () => {
    const existingToken = getToken()
    if (existingToken && backendUser) {
      return backendUser
    }
    if (authInFlightRef.current) {
      return authInFlightRef.current
    }
    const authPromise = (async () => {
      try {
        const currentToken = getToken()
        if (currentToken) {
          try {
            const me = await api.me()
            setBackendUser(me)
            return me
          } catch (err) {
            if (err?.status === 401 || err?.status === 403) {
              setToken('')
              setBackendUser(null)
            } else {
              throw err
            }
          }
        }
        const guest = await api.guestSession()
        setToken(guest.access_token)
        setBackendUser(guest.user)
        return guest.user
      } finally {
        authInFlightRef.current = null
      }
    })()
    authInFlightRef.current = authPromise
    return authPromise
  }, [backendUser])

  transcribeAudioRef.current = async (audioBlob, _mimeType, filename) => {
    await ensureBackendAuth()
    const res = await api.transcribeAudio(audioBlob, {
      language: settings.language || 'auto',
      filename: filename || 'recording.webm',
    })
    return res?.transcript || ''
  }

  const handleSelectGeminiModel = async (modelName) => {
    setSelectedGeminiModel(modelName)
    const nextSettings = { ...settings, preferred_gemini_model: modelName }
    setSettings(nextSettings)
    await browserDb.saveSettings(nextSettings)
  }

  const handleBackendLogout = async () => {
    try {
      await api.logout()
    } catch {
      // Ignore logout failure
    }
    setToken('')
    setBackendUser(null)
  }

  useEffect(() => {
    if (didInitRef.current) return
    didInitRef.current = true
    const boot = async () => {
      try {
        const [savedRaw, profile] = await Promise.all([
          browserDb.getSettings(DEFAULT_SETTINGS),
          browserDb.getProfile(),
        ])

        const savedSettings =
          !savedRaw.model_default_v || savedRaw.model_default_v < 3
            ? {
                ...DEFAULT_SETTINGS,
                ...savedRaw,
                preferred_gemini_model: 'gemini-3.1-flash-lite',
                model_default_v: 3,
              }
            : { ...DEFAULT_SETTINGS, ...savedRaw }

        if (!savedRaw.model_default_v || savedRaw.model_default_v < 3) {
          browserDb.saveSettings(savedSettings).catch(() => {})
        }
        setSettings(savedSettings)
        setSelectedGeminiModel(
          savedSettings.preferred_gemini_model || DEFAULT_SETTINGS.preferred_gemini_model
        )
        setUser(profile)

        const token = getToken()
        if (token) {
          api
            .me()
            .then((u) => setBackendUser(u))
            .catch((err) => {
              if (err?.status === 401 || err?.status === 403) {
                setToken('')
                setBackendUser(null)
              }
            })
        }

        await Promise.all([
          refreshDocuments(),
          refreshMemories(),
          loadConversations({ page: 1, append: false }),
        ])

        checkGeminiConnection(savedSettings.preferred_gemini_model).catch(() => {})
      } finally {
        setBootLoading(false)
      }
    }
    boot()
    return () => {
      abortRef.current?.abort()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => {
    if (bootLoading) return
    const timer = setTimeout(() => {
      loadConversations({ page: 1, append: false }).catch(() => {})
    }, 150)
    return () => clearTimeout(timer)
  }, [bootLoading, searchQuery, filterSaved, loadConversations])

  const handleSelectConversation = async (id) => {
    if (abortRef.current) {
      streamCancelledByNavRef.current = true
      abortRef.current.abort()
    }
    const data = await browserDb.getConversation(id)
    if (data) {
      setActiveConversation(data.conversation)
      setMessages(data.messages || [])
    }
  }

  const handleNewChat = () => {
    if (abortRef.current) {
      streamCancelledByNavRef.current = true
      abortRef.current.abort()
    }
    setActiveConversation(null)
    setMessages([])
    setAttachedImage(null)
  }

  const handleDeleteConversation = async (id) => {
    if (activeConversation?.id === id && abortRef.current) {
      streamCancelledByNavRef.current = true
      abortRef.current.abort()
    }
    await browserDb.deleteConversation(id)
    if (activeConversation?.id === id) {
      handleNewChat()
    }
    await loadConversations({ page: 1, append: false })
  }

  const handleToggleSaveConversation = async (conv) => {
    await browserDb.updateConversation(conv.id, { is_saved: !conv.is_saved })
    await loadConversations({ page: 1, append: false })
  }

  const updateConvSummaryIfLong = async (conv, allMessages) => {
    const keepRecent = 12
    if (allMessages.length <= keepRecent) return
    const older = allMessages.slice(0, -keepRecent).slice(-8)
    const snippets = older
      .map((m) => {
        const cleaned = (m.content || '').replace(/\s+/g, ' ').trim().slice(0, 140)
        if (!cleaned || containsSensitivePii(cleaned)) return ''
        return `${m.role === 'user' ? 'User' : 'Aivora'}: ${cleaned}`
      })
      .filter(Boolean)
    if (snippets.length > 0) {
      await browserDb.updateConversation(conv.id, {
        summary: snippets.join(' | ').slice(0, 1200),
      })
    }
  }

  const executeGeminiRequest = async ({
    prompt,
    conversationObj,
    editMessageId = null,
    regenerateFromMessageId = null,
    imageAttachment = null,
  }) => {
    if (inFlightRequestRef.current || streaming) return
    const cleanedPrompt = (prompt || '').trim()
    let effectiveEditId = editMessageId

    // If user re-sends the exact same prompt immediately after an errored turn,
    // convert to an in-place retry rather than stacking identical duplicate messages.
    if (
      typeof effectiveEditId !== 'number' &&
      typeof regenerateFromMessageId !== 'number' &&
      messages.length >= 2
    ) {
      const lastVisible = messages[messages.length - 1]
      const prevVisible = messages[messages.length - 2]
      if (
        lastVisible?.error &&
        prevVisible?.role === 'user' &&
        typeof prevVisible?.id === 'number' &&
        (prevVisible.content || '').trim() === cleanedPrompt
      ) {
        effectiveEditId = prevVisible.id
      }
    }

    const isFreshSend =
      typeof effectiveEditId !== 'number' && typeof regenerateFromMessageId !== 'number'
    const submissionKey = `${conversationObj?.id || 'new'}::${cleanedPrompt}`
    const now = Date.now()
    if (
      isFreshSend &&
      lastSubmissionRef.current.key === submissionKey &&
      now - lastSubmissionRef.current.ts < 1200
    ) {
      return
    }
    inFlightRequestRef.current = true
    if (isFreshSend) {
      lastSubmissionRef.current = { key: submissionKey, ts: now }
    }
    const requestAttemptId = `req-${Date.now()}-${Math.random().toString(36).slice(2, 9)}`
    streamCancelledByNavRef.current = false
    setStreaming(true)

    const controller = new AbortController()
    abortRef.current = controller

    const tempAssistantId = `temp-assistant-${Date.now()}`
    let conv = conversationObj
    let userMsg = null

    try {
      if (!conv) {
        const title = cleanedPrompt.split('\n')[0].slice(0, 65) || 'New Conversation'
        conv = await browserDb.createConversation({ title })
        setActiveConversation(conv)
      }

      if (typeof effectiveEditId === 'number') {
        await browserDb.updateMessage(effectiveEditId, { content: cleanedPrompt })
        await browserDb.deleteMessagesAfter(conv.id, effectiveEditId)
        userMsg = { id: effectiveEditId, content: cleanedPrompt }
      } else if (typeof regenerateFromMessageId === 'number') {
        await browserDb.deleteMessage(regenerateFromMessageId)
      } else {
        userMsg = await browserDb.addMessage({
          conversation_id: conv.id,
          role: 'user',
          content: cleanedPrompt,
          metadata: imageAttachment
            ? { image_preview_url: imageAttachment.previewUrl }
            : {},
        })
      }

      const convState = await browserDb.getConversation(conv.id)
      const persistedMessages = convState?.messages || []
      setMessages([
        ...persistedMessages,
        { id: tempAssistantId, role: 'assistant', content: '', metadata: {} },
      ])

      const authUser = await ensureBackendAuth()

      // Resolve latest generated PDF/PPTX context from active conversation history for follow-up expansions
      const firstDocUserPrompt = persistedMessages.find(
        (m) => m.role === 'user' && /\b(pdf|pptx|ppt|slides?|presentation|notes)\b/i.test(m.content || '')
      )?.content
      const latestGeneratedDocument = [...persistedMessages]
        .reverse()
        .map((m) => {
          const gf = m?.metadata?.generated_file
          const dc = m?.metadata?.document_context || gf?.document_context
          if (!gf && !dc) return null
          return {
            ...(dc || {}),
            file_id: dc?.file_id || gf?.file_id || null,
            conversation_id: dc?.conversation_id || gf?.conversation_id || conv.backend_conversation_id || null,
            owner_user_id: dc?.owner_user_id || gf?.owner_user_id || null,
            file_format: dc?.file_format || gf?.file_format || 'pdf',
            title: dc?.title || gf?.title || gf?.filename || '',
            topic: dc?.topic || dc?.original_request || firstDocUserPrompt || gf?.title || conv?.title || '',
            page_count: dc?.page_count || gf?.page_count || null,
            slide_count: dc?.slide_count || gf?.slide_count || null,
          }
        })
        .find(Boolean)

      // Gather all selected source document chunks when user requests PDF/PPT conversion/expansion
      const docGenIntent = detectDocumentGenerationIntent(prompt, {
        hasSourceDocuments: selectedDocIds.length > 0,
        previousDocument: latestGeneratedDocument,
      })

      if (docGenIntent.isDocumentRequest) {
        const formatLabel = docGenIntent.format === 'pptx' ? 'PowerPoint presentation (.pptx)' : 'PDF document (.pdf)'
        setMessages((prev) =>
          prev.map((m) =>
            m.id === tempAssistantId
              ? {
                  ...m,
                  content: `${docGenIntent.isRevision ? 'Expanding and updating' : 'Creating'} your ${
                    docGenIntent.count
                      ? `${docGenIntent.count}-${docGenIntent.format === 'pptx' ? 'slide' : 'page'} `
                      : ''
                  }${formatLabel} with **AIVORA**...`,
                }
              : m
          )
        )

        let inlineSources = []
        if (selectedDocIds.length > 0) {
          const docChunks = await browserDb.getChunksForDocuments(selectedDocIds)
          const docMap = {}
          for (const d of documents) docMap[d.id] = d.filename
          inlineSources = docChunks.slice(0, 45).map((ch) => ({
            filename: docMap[ch.document_id] || 'Uploaded Document',
            page_number: ch.page_number,
            content: ch.content,
          }))
        }

        const genPayload = {
          topic: docGenIntent.topic,
          ...(docGenIntent.format === 'pptx'
            ? { slide_count: docGenIntent.count || 10 }
            : { page_count: docGenIntent.count || 8 }),
          language: settings.language || 'auto',
          detail_level: docGenIntent.detailLevel || 'balanced',
          inline_sources: inlineSources,
          include_diagrams: docGenIntent.includeDiagrams,
          include_tables: docGenIntent.includeTables,
          conversation_id: conv.backend_conversation_id || docGenIntent.previousContext?.conversation_id || null,
          request_id: requestAttemptId,
          ...(docGenIntent.isRevision
            ? {
                previous_file_id: docGenIntent.previousFileId,
                follow_up_instructions: docGenIntent.followUpInstructions,
                previous_context: docGenIntent.previousContext,
              }
            : {}),
          model: selectedGeminiModel,
        }

        const runFileGenerate = (payloadObj) =>
          docGenIntent.format === 'pptx'
            ? api.generatePptxFile(payloadObj, { signal: controller.signal })
            : api.generatePdfFile(payloadObj, { signal: controller.signal })

        let fileRes
        try {
          fileRes = await runFileGenerate(genPayload)
        } catch (fileErr) {
          const isMissingDocErr =
            fileErr?.status === 404 &&
            /previous generated document was not found/i.test(fileErr?.message || '')
          const isGuestBrowserRecovery =
            Boolean(authUser?.username?.startsWith('guest_')) &&
            (!docGenIntent.previousContext?.owner_user_id ||
              docGenIntent.previousContext.owner_user_id !== authUser?.id)
          const hasInlineConvContext = Boolean(
            docGenIntent.previousContext?.topic || docGenIntent.previousContext?.title
          )

          // Seamless recovery for pre-fix browser IndexedDB conversations after guest session rotation:
          // reconstruct strictly from the user's own browser conversation without accessing any other user's DB row.
          if (isMissingDocErr && isGuestBrowserRecovery && hasInlineConvContext) {
            fileRes = await runFileGenerate({
              ...genPayload,
              previous_file_id: null,
              conversation_id: conv.backend_conversation_id || null,
              request_id: `${requestAttemptId}-recover`,
              previous_context: {
                ...docGenIntent.previousContext,
                file_id: null,
                owner_user_id: authUser.id,
              },
            })
          } else if (isMissingDocErr) {
            throw new Error(
              'The previous generated document could not be located under this account. Please upload a source document or mention the topic (e.g., "Create a 20-page PDF on SEPM") to generate a fresh version.'
            )
          } else {
            throw fileErr
          }
        }

        if (fileRes.conversation_id && conv.backend_conversation_id !== fileRes.conversation_id) {
          const updatedConv = await browserDb.updateConversation(conv.id, {
            backend_conversation_id: fileRes.conversation_id,
          })
          if (updatedConv) {
            conv = updatedConv
            setActiveConversation((prev) => (prev?.id === conv.id ? updatedConv : prev))
          }
        }

        const savedAssistant = await browserDb.addMessage({
          conversation_id: conv.id,
          role: 'assistant',
          content: fileRes.caption || `Generated **${fileRes.filename}**.`,
          metadata: {
            provider: 'gemini',
            model: fileRes.model || selectedGeminiModel,
            generated_file: fileRes,
            document_context: fileRes.document_context || null,
          },
        })
        setMessages((prev) =>
          prev.map((m) => (m.id === tempAssistantId ? savedAssistant : m))
        )
        await loadConversations({ page: 1, append: false })
        return
      }

      // Resolve latest editable image from active conversation history (for follow-up edits)
      const latestEditableImage = [...persistedMessages]
        .reverse()
        .map((m) => {
          const imgId = m?.metadata?.image_id || m?.metadata?.uploaded_image_id
          const preview = m?.metadata?.generated_image_url || m?.metadata?.image_preview_url
          return imgId ? { imageId: imgId, previewUrl: preview || '' } : null
        })
        .find(Boolean)

      // Route image edits & image generations BEFORE ordinary Gemini text chat
      const intent = detectImageGenerationIntent(prompt, imageGenMode, {
        hasAttachedImage: Boolean(imageAttachment),
        hasEditableHistoryImage: Boolean(latestEditableImage),
        isExplicitEditRef: Boolean(imageAttachment?.isEditReference),
      })

      if (intent.isImageEdit) {
        const targetEditModel =
          geminiStatus?.editImageModel || '@cf/black-forest-labs/flux-2-klein-4b'
        const resolvedSourceId = imageAttachment?.rawFile
          ? null
          : imageAttachment?.sourceImageId || latestEditableImage?.imageId || null

        if (!imageAttachment?.rawFile && !resolvedSourceId) {
          throw new Error('Attach or select an image before requesting an image edit.')
        }

        setMessages((prev) =>
          prev.map((m) =>
            m.id === tempAssistantId
              ? {
                  ...m,
                  content: `Editing image with **Cloudflare Workers AI (${targetEditModel})**...`,
                }
              : m
          )
        )

        const editRes = await api.editImage(
          {
            prompt: intent.prompt,
            imageFile: imageAttachment?.rawFile || null,
            sourceImageId: resolvedSourceId,
          },
          { signal: controller.signal }
        )

        if (userMsg?.id && editRes.source_image_id) {
          await browserDb.updateMessage(userMsg.id, {
            metadata: {
              ...(userMsg.metadata || {}),
              uploaded_image_id: editRes.source_image_id,
            },
          })
        }

        const savedAssistant = await browserDb.addMessage({
          conversation_id: conv.id,
          role: 'assistant',
          content: editRes.caption || `Edited with **${editRes.model}**.`,
          metadata: {
            provider: 'cloudflare',
            image_id: editRes.image_id,
            source_image_id: editRes.source_image_id || resolvedSourceId,
            generated_image_url: editRes.image_data_url || editRes.image_url,
            image_model: editRes.model,
            image_mime_type: editRes.mime_type || 'image/jpeg',
            image_prompt: intent.prompt,
            is_edited_image: true,
            generation_time_ms: editRes.generation_time_ms || 0,
          },
        })
        setMessages((prev) =>
          prev.map((m) => (m.id === tempAssistantId ? savedAssistant : m))
        )
        await loadConversations({ page: 1, append: false })
        return
      }

      if (intent.isImageRequest) {
        const targetImageModel =
          geminiStatus?.imageModel || '@cf/black-forest-labs/flux-1-schnell'

        setMessages((prev) =>
          prev.map((m) =>
            m.id === tempAssistantId
              ? {
                  ...m,
                  content: `Generating image with **Cloudflare Workers AI (${targetImageModel})**...`,
                }
              : m
          )
        )

        const imgRes = await api.generateImage(
          {
            prompt: intent.prompt,
          },
          { signal: controller.signal }
        )

        const savedAssistant = await browserDb.addMessage({
          conversation_id: conv.id,
          role: 'assistant',
          content: imgRes.caption || `Generated with **${imgRes.model}**.`,
          metadata: {
            provider: 'cloudflare',
            image_id: imgRes.image_id,
            generated_image_url: imgRes.image_data_url || imgRes.image_url,
            image_model: imgRes.model,
            image_mime_type: imgRes.mime_type || 'image/jpeg',
            image_prompt: intent.prompt,
            generation_time_ms: imgRes.generation_time_ms || 0,
          },
        })
        setMessages((prev) =>
          prev.map((m) => (m.id === tempAssistantId ? savedAssistant : m))
        )
        await loadConversations({ page: 1, append: false })
        return
      }

      // Local RAG chunks from IndexedDB documents
      let ragChunks = []
      if (selectedDocIds.length > 0) {
        const docChunks = await browserDb.getChunksForDocuments(selectedDocIds)
        const docMap = {}
        for (const d of documents) docMap[d.id] = d.filename
        ragChunks = retrieveRelevantChunks(prompt, docChunks, docMap, 5)
      }

      const citations = ragChunks.map((c) => ({
        document_id: c.document_id,
        filename: c.filename,
        page_number: c.page_number,
        excerpt: c.content.slice(0, 220),
      }))

      let uploadedImageId = null
      if (imageAttachment?.rawFile) {
        const uploadedImg = await api.uploadImage(imageAttachment.rawFile)
        uploadedImageId = uploadedImg.id
        if (userMsg?.id && uploadedImageId) {
          await browserDb.updateMessage(userMsg.id, {
            metadata: {
              ...(userMsg.metadata || {}),
              uploaded_image_id: uploadedImageId,
            },
          })
        }
      }

      const inlineMemories = settings.memory_enabled
        ? memories.slice(0, 8).map((m) => ({
            category: m.category || 'preference',
            content: m.content,
          }))
        : []

      const inlineHistory = persistedMessages
        .filter((m) => m.id !== userMsg?.id && !m.error && (m.content || '').trim())
        .slice(-14)
        .map((m) => {
          const gf = m?.metadata?.generated_file
          const ctx = m?.metadata?.document_context || gf?.document_context
          if (gf && m.role === 'assistant') {
            return {
              role: 'assistant',
              content: `${m.content} (Topic: ${ctx?.topic || gf.title || gf.filename})`,
            }
          }
          return { role: m.role, content: String(m.content).slice(0, 6000) }
        })

      let streamedGeminiText = ''
      let streamError = ''
      let backendConv = null
      let actualModelUsed = selectedGeminiModel
      let fallbackUsed = false
      let streamedImageData = null
      let streamedFileData = null
      let rafId = null

      const flushStreamFrame = () => {
        rafId = null
        const snapshot = streamedGeminiText
        setMessages((prev) =>
          prev.map((m) =>
            m.id === tempAssistantId
              ? { ...m, content: snapshot, metadata: { citations } }
              : m
          )
        )
      }

      const invokeStream = async (targetBackendConvId) => {
        await api.streamChat({
          payload: {
            conversation_id: targetBackendConvId || null,
            message: prompt.trim(),
            provider: 'gemini',
            model: selectedGeminiModel,
            inline_rag_chunks: ragChunks,
            inline_memories: inlineMemories,
            inline_history: inlineHistory,
            use_web_research: webResearchEnabled,
            coding_mode: codingMode,
            language: settings.language,
            response_style: settings.response_style,
            image_id: uploadedImageId,
          },
          signal: controller.signal,
          onEvent: (evt) => {
            if (evt.type === 'meta' && evt.conversation) {
              backendConv = evt.conversation
            } else if (evt.type === 'image') {
              streamedImageData = evt
            } else if (evt.type === 'file' && evt.file) {
              streamedFileData = evt.file
            } else if (evt.type === 'token') {
              streamedGeminiText += evt.content || ''
              if (rafId === null) {
                rafId = requestAnimationFrame(flushStreamFrame)
              }
            } else if (evt.type === 'done') {
              if (evt.full_content) {
                streamedGeminiText = evt.full_content
              }
              if (evt.model) {
                actualModelUsed = evt.model
              }
              fallbackUsed = Boolean(evt.fallback_used)
            } else if (evt.type === 'error') {
              streamError = evt.message || 'Gemini request failed.'
            }
          },
        })
      }

      try {
        try {
          await invokeStream(conv.backend_conversation_id || null)
        } catch (err) {
          // Recover automatically if local IndexedDB holds a stale backend_conversation_id
          // from a prior session/user, re-seeding context seamlessly from inlineHistory.
          if (err?.status === 404 && conv.backend_conversation_id) {
            conv =
              (await browserDb.updateConversation(conv.id, {
                backend_conversation_id: null,
              })) || { ...conv, backend_conversation_id: null }
            setActiveConversation(conv)
            await invokeStream(null)
          } else {
            throw err
          }
        }
      } finally {
        if (rafId !== null) {
          cancelAnimationFrame(rafId)
          rafId = null
        }
      }

      if (streamError) {
        if (streamedGeminiText.trim()) {
          throw new Error(`${streamedGeminiText.trim()}\n\n> **Stream interrupted:** ${streamError}`)
        }
        throw new Error(streamError)
      }

      if (backendConv?.id && backendConv.id !== conv.backend_conversation_id) {
        conv =
          (await browserDb.updateConversation(conv.id, {
            backend_conversation_id: backendConv.id,
          })) || conv
        setActiveConversation(conv)
      }

      const savedAssistant = await browserDb.addMessage({
        conversation_id: conv.id,
        role: 'assistant',
        content: streamedGeminiText.trim(),
        metadata: {
          provider: streamedImageData ? 'cloudflare' : 'gemini',
          model: actualModelUsed,
          fallback_used: fallbackUsed,
          citations,
          ...(streamedFileData
            ? {
                generated_file: streamedFileData,
                document_context: streamedFileData.document_context || null,
              }
            : {}),
          ...(streamedImageData
            ? {
                image_id: streamedImageData.image_id,
                source_image_id: streamedImageData.source_image_id,
                generated_image_url:
                  streamedImageData.image_data_url || streamedImageData.image_url,
                image_model: streamedImageData.model,
                image_mime_type: streamedImageData.mime_type || 'image/jpeg',
                image_prompt: streamedImageData.prompt || prompt.trim(),
                generation_time_ms: streamedImageData.generation_time_ms || 0,
              }
            : {}),
        },
      })
      setMessages((prev) =>
        prev.map((m) => (m.id === tempAssistantId ? savedAssistant : m))
      )

      if (settings.voice_auto_speak && streamedGeminiText.trim()) {
        voice.speak(streamedGeminiText.trim(), savedAssistant.id)
      }

      const latestState = await browserDb.getConversation(conv.id)
      if (latestState?.messages) {
        await updateConvSummaryIfLong(conv, latestState.messages)
      }
      await loadConversations({ page: 1, append: false })
    } catch (err) {
      if (err.name === 'AbortError') {
        if (!streamCancelledByNavRef.current) {
          const stoppedText = err.partialText
            ? `${err.partialText}\n\n*[Generation stopped]*`
            : '*[Generation stopped]*'
          if (conv) {
            const savedPartial = await browserDb.addMessage({
              conversation_id: conv.id,
              role: 'assistant',
              content: stoppedText,
              metadata: {},
            })
            setMessages((prev) =>
              prev.map((m) => (m.id === tempAssistantId ? savedPartial : m))
            )
          }
        }
      } else {
        setMessages((prev) =>
          prev.map((m) =>
            m.id === tempAssistantId
              ? {
                  ...m,
                  content: err?.message || 'Gemini request failed.',
                  error: true,
                  retryPrompt: prompt,
                  retryUserMessageId: userMsg?.id || null,
                  retryConversationObj: conv,
                }
              : m
          )
        )
      }
      await loadConversations({ page: 1, append: false })
    } finally {
      inFlightRequestRef.current = false
      setStreaming(false)
      abortRef.current = null
      streamCancelledByNavRef.current = false
    }
  }

  const handleSendMessage = async (text) => {
    if (inFlightRequestRef.current || streaming) return
    const imageToSend = attachedImage
    setAttachedImage(null)
    await executeGeminiRequest({
      prompt: text,
      conversationObj: activeConversation,
      imageAttachment: imageToSend,
    })
  }

  const handleStopGeneration = () => {
    abortRef.current?.abort()
  }

  const handleRegenerateMessage = async (assistantMessageId) => {
    const idx = messages.findIndex((m) => m.id === assistantMessageId)
    if (idx === -1) return
    const prevUser = [...messages.slice(0, idx)].reverse().find((m) => m.role === 'user')
    if (!prevUser) return
    await executeGeminiRequest({
      prompt: prevUser.content,
      conversationObj: activeConversation,
      regenerateFromMessageId: assistantMessageId,
    })
  }

  const handleEditMessage = async (userMessageId, newContent) => {
    await executeGeminiRequest({
      prompt: newContent,
      conversationObj: activeConversation,
      editMessageId: userMessageId,
    })
  }

  const handleDeleteMessage = async (messageId) => {
    if (typeof messageId === 'number') {
      await browserDb.deleteMessage(messageId)
    }
    setMessages((prev) => prev.filter((m) => m.id !== messageId))
  }

  const handleRetryMessage = async (failedMsgId) => {
    const failed = messages.find((m) => m.id === failedMsgId)
    const idx = messages.findIndex((m) => m.id === failedMsgId)
    const fallbackUser = [...messages.slice(0, idx)].reverse().find((m) => m.role === 'user')
    const prompt = failed?.retryPrompt || fallbackUser?.content
    if (!prompt) return
    const targetUserId =
      typeof failed?.retryUserMessageId === 'number'
        ? failed.retryUserMessageId
        : typeof fallbackUser?.id === 'number'
        ? fallbackUser.id
        : null
    setMessages((prev) => prev.filter((m) => m.id !== failedMsgId))
    await executeGeminiRequest({
      prompt,
      conversationObj: failed?.retryConversationObj || activeConversation,
      editMessageId: targetUserId,
    })
  }

  const handleUploadDocumentInline = async (file) => {
    const arrayBuffer = await file.arrayBuffer()
    const extracted = await extractPagesFromBuffer(file.name, arrayBuffer)
    const chunks = chunkExtractedPages(extracted.pages)
    const doc = await browserDb.saveDocumentWithChunks(
      {
        filename: file.name,
        file_type: extracted.file_type,
        file_size: file.size,
        page_count: extracted.page_count,
      },
      chunks
    )
    await refreshDocuments()
    if (doc?.id && !selectedDocIds.includes(doc.id)) {
      setSelectedDocIds((prev) => [...prev, doc.id])
    }
  }

  const handleUploadImageInline = async (file) => {
    const allowed = ['image/png', 'image/jpeg', 'image/webp']
    if (!allowed.includes(file.type)) {
      throw new Error('Unsupported image format. Allowed: PNG, JPG, WEBP.')
    }
    if (file.size > 10 * 1024 * 1024) {
      throw new Error('Image exceeds 10 MB limit.')
    }
    const previewUrl = await new Promise((resolve, reject) => {
      const reader = new FileReader()
      reader.onload = () => resolve(String(reader.result))
      reader.onerror = () => reject(new Error('Failed to read image file.'))
      reader.readAsDataURL(file)
    })
    setAttachedImage({
      filename: file.name,
      previewUrl,
      rawFile: file,
    })
  }

  const handleSelectImageForEdit = (msg) => {
    const previewUrl =
      msg?.metadata?.generated_image_url || msg?.metadata?.image_preview_url
    const sourceImageId =
      msg?.metadata?.image_id || msg?.metadata?.uploaded_image_id
    if (!previewUrl || !sourceImageId) return
    setAttachedImage({
      filename: msg?.metadata?.is_edited_image ? 'edited-image.jpg' : 'reference-image.jpg',
      previewUrl,
      sourceImageId,
      isEditReference: true,
    })
  }

  const handleInsertAssistantResult = async ({ promptLabel, answer, citations }) => {
    let conv = activeConversation
    if (!conv) {
      conv = await browserDb.createConversation({ title: promptLabel.slice(0, 65) })
      setActiveConversation(conv)
    }
    const u = await browserDb.addMessage({
      conversation_id: conv.id,
      role: 'user',
      content: promptLabel,
    })
    const a = await browserDb.addMessage({
      conversation_id: conv.id,
      role: 'assistant',
      content: answer,
      metadata: { citations },
    })
    const convState = await browserDb.getConversation(conv.id)
    setMessages(convState?.messages || [u, a])
    await loadConversations({ page: 1, append: false })
  }

  const handleSaveSettings = async (nextSettings) => {
    const saved = await browserDb.saveSettings(nextSettings)
    setSettings(saved)
  }

  if (bootLoading) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-[#060913] text-cyan-400">
        <Loader2 className="w-8 h-8 animate-spin" />
      </div>
    )
  }

  return (
    <div className="h-screen w-screen flex overflow-hidden bg-slate-50 dark:bg-[#060913] text-slate-900 dark:text-slate-100">
      <Sidebar
        collapsed={sidebarCollapsed}
        onToggleCollapse={() => setSidebarCollapsed((c) => !c)}
        mobileOpen={mobileSidebarOpen}
        onCloseMobile={() => setMobileSidebarOpen(false)}
        conversations={conversations}
        totalConversations={totalConversations}
        activeConversationId={activeConversation?.id}
        onSelectConversation={handleSelectConversation}
        onNewChat={handleNewChat}
        onDeleteConversation={handleDeleteConversation}
        onToggleSaveConversation={handleToggleSaveConversation}
        searchQuery={searchQuery}
        onSearchChange={setSearchQuery}
        filterSaved={filterSaved}
        onFilterSavedChange={setFilterSaved}
        hasMoreConversations={conversations.length < totalConversations}
        onLoadMoreConversations={() =>
          loadConversations({ page: convPage + 1, append: true })
        }
        onOpenPanel={(panel) => setActivePanel(panel)}
        user={user}
      />

      <main className="flex-1 flex flex-col min-w-0 h-full">
        <ChatArea
          conversation={activeConversation}
          messages={messages}
          streaming={streaming}
          geminiStatus={geminiStatus}
          selectedGeminiModel={selectedGeminiModel}
          onSelectGeminiModel={handleSelectGeminiModel}
          onCheckGemini={() => checkGeminiConnection(selectedGeminiModel, true)}
          isOnline={isOnline}
          selectedDocIds={selectedDocIds}
          documents={documents}
          onOpenDocuments={() => setActivePanel('documents')}
          onUploadDocumentInline={handleUploadDocumentInline}
          onUploadImageInline={handleUploadImageInline}
          attachedImage={attachedImage}
          onClearAttachedImage={() => setAttachedImage(null)}
          onSelectImageForEdit={handleSelectImageForEdit}
          webResearchEnabled={webResearchEnabled}
          onToggleWebResearch={() => setWebResearchEnabled((v) => !v)}
          codingMode={codingMode}
          onToggleCodingMode={() => setCodingMode((v) => !v)}
          imageGenMode={imageGenMode}
          onToggleImageGenMode={() => setImageGenMode((v) => !v)}
          language={settings.language}
          onLanguageChange={(lang) => {
            const next = { ...settings, language: lang }
            setSettings(next)
            browserDb.saveSettings(next).catch(() => {})
          }}
          onSendMessage={handleSendMessage}
          onStopGeneration={handleStopGeneration}
          onRegenerateMessage={handleRegenerateMessage}
          onEditMessage={handleEditMessage}
          onDeleteMessage={handleDeleteMessage}
          onRetryMessage={handleRetryMessage}
          onOpenMobileSidebar={() => setMobileSidebarOpen(true)}
          voice={voice}
        />
      </main>

      <DocumentsModal
        open={activePanel === 'documents'}
        onClose={() => setActivePanel(null)}
        documents={documents}
        selectedDocIds={selectedDocIds}
        onToggleSelectDoc={(id) =>
          setSelectedDocIds((prev) =>
            prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]
          )
        }
        onRefreshDocuments={refreshDocuments}
        onInsertAssistantResult={handleInsertAssistantResult}
        geminiModel={selectedGeminiModel}
        backendUser={backendUser}
        onEnsureBackendAuth={ensureBackendAuth}
        onOpenAuthModal={() => setShowAuthModal(true)}
      />

      <MemoryModal
        open={activePanel === 'memory'}
        onClose={() => setActivePanel(null)}
        memories={memories}
        onRefreshMemories={refreshMemories}
      />

      <SettingsModal
        open={activePanel === 'settings' || activePanel === 'profile'}
        initialTab={activePanel === 'profile' ? 'profile' : 'settings'}
        onClose={() => setActivePanel(null)}
        settings={settings}
        onSaveSettings={handleSaveSettings}
        geminiStatus={geminiStatus}
        selectedGeminiModel={selectedGeminiModel}
        onSelectGeminiModel={handleSelectGeminiModel}
        onCheckGemini={() => checkGeminiConnection(selectedGeminiModel, true)}
        backendUser={backendUser}
        onOpenAuthModal={() => setShowAuthModal(true)}
        onBackendLogout={handleBackendLogout}
        voices={voice.voices}
        user={user}
        onUpdateProfile={async (patch) => {
          const updated = await browserDb.saveProfile(patch)
          setUser(updated)
        }}
        onClearHistory={async () => {
          await browserDb.clearAllConversations()
          handleNewChat()
          await loadConversations({ page: 1, append: false })
        }}
        onClearAllDocuments={async () => {
          await browserDb.clearAllDocuments()
          setSelectedDocIds([])
          await refreshDocuments()
        }}
      />

      {showAuthModal && (
        <div className="fixed inset-0 z-50 bg-black/75 backdrop-blur-sm overflow-y-auto">
          <button
            type="button"
            onClick={() => setShowAuthModal(false)}
            aria-label="Close Sign In Modal"
            className="fixed top-4 right-4 z-50 p-2 rounded-xl bg-slate-800/90 text-slate-200 hover:bg-slate-700"
          >
            <X className="w-5 h-5" />
          </button>
          <AuthPage
            onAuthenticated={(loggedInUser) => {
              setBackendUser(loggedInUser)
              setShowAuthModal(false)
              checkGeminiConnection(selectedGeminiModel).catch(() => {})
            }}
          />
        </div>
      )}
    </div>
  )
}
