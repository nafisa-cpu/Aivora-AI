import React, { useEffect, useRef, useState } from 'react'
import {
  AlertCircle,
  Check,
  Code2,
  Copy,
  Download,
  Edit3,
  ExternalLink,
  Eye,
  FileText,
  Globe,
  Image as ImageIcon,
  Languages,
  Loader2,
  Menu,
  Mic,
  MicOff,
  Paperclip,
  RefreshCw,
  RotateCcw,
  Send,
  Sparkles,
  Square,
  Trash2,
  Volume2,
  VolumeX,
  Wand2,
  X,
} from 'lucide-react'
import { AivoraLogo } from './AivoraLogo'
import { MarkdownRenderer } from './MarkdownRenderer'
import { api, getToken } from '../services/api'

function formatFileBytes(bytes) {
  if (!bytes || bytes < 1024) return `${bytes || 0} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

function formatDuration(totalSeconds) {
  const mins = Math.floor((totalSeconds || 0) / 60)
  const secs = Math.floor((totalSeconds || 0) % 60)
  return `${mins}:${secs.toString().padStart(2, '0')}`
}

const SUGGESTED_PROMPTS = [
  {
    title: 'Visual Flowchart',
    prompt: 'Create a flowchart for login authentication.',
    mode: 'chat',
  },
  {
    title: 'AI Image Generation',
    prompt: 'Create an image of a futuristic city at night with glowing neon reflections.',
    mode: 'image',
  },
  {
    title: 'Coding Assistant',
    prompt: 'Write a clean, well-tested Python binary search implementation and explain edge cases.',
    mode: 'coding',
  },
  {
    title: 'Document Intelligence',
    prompt: 'Summarize the key findings from my uploaded documents and list page citations.',
    mode: 'chat',
  },
]

export function ChatArea({
  conversation,
  messages,
  streaming,
  geminiStatus,
  selectedGeminiModel,
  onSelectGeminiModel,
  onCheckGemini,
  isOnline = true,
  selectedDocIds,
  documents,
  onOpenDocuments,
  onUploadDocumentInline,
  onUploadImageInline,
  attachedImage,
  onClearAttachedImage,
  onSelectImageForEdit,
  webResearchEnabled,
  onToggleWebResearch,
  codingMode,
  onToggleCodingMode,
  imageGenMode,
  onToggleImageGenMode,
  language,
  onLanguageChange,
  onSendMessage,
  onStopGeneration,
  onRegenerateMessage,
  onEditMessage,
  onDeleteMessage,
  onRetryMessage,
  onOpenMobileSidebar,
  voice,
}) {
  const [input, setInput] = useState('')
  const [copiedId, setCopiedId] = useState(null)
  const [editingId, setEditingId] = useState(null)
  const [editText, setEditText] = useState('')
  const [uploadingFile, setUploadingFile] = useState(false)
  const [uploadError, setUploadError] = useState('')
  const messagesEndRef = useRef(null)
  const docInputRef = useRef(null)
  const imageInputRef = useRef(null)
  const submittingRef = useRef(false)

  const [downloadedId, setDownloadedId] = useState(null)
  const [downloadedFileId, setDownloadedFileId] = useState(null)
  const [previewPdfModal, setPreviewPdfModal] = useState(null)

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages, streaming])

  useEffect(() => {
    return () => {
      if (previewPdfModal?.url) {
        URL.revokeObjectURL(previewPdfModal.url)
      }
    }
  }, [previewPdfModal])

  const handleSubmit = (e) => {
    e?.preventDefault()
    if (streaming || submittingRef.current) return
    const trimmed = input.trim()
    if (!trimmed && !attachedImage) return
    submittingRef.current = true
    setInput('')
    Promise.resolve(
      onSendMessage(trimmed || 'Describe and analyze this attached image.')
    ).finally(() => {
      submittingRef.current = false
    })
  }

  const handleKeyDown = (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      if (e.repeat || streaming || submittingRef.current) return
      handleSubmit()
    }
  }

  const handleCopy = async (id, text) => {
    try {
      await navigator.clipboard.writeText(text)
      setCopiedId(id)
      setTimeout(() => setCopiedId(null), 1800)
    } catch {
      // Clipboard blocked
    }
  }

  const handleMicToggle = () => {
    if (voice.isTranscribing) return
    if (voice.isListening) {
      voice.stopListening()
    } else {
      voice.startListening((transcript) => {
        setInput((prev) => {
          const existing = (prev || '').trim()
          return existing ? `${existing} ${transcript}` : transcript
        })
      })
    }
  }

  const handleDownloadGeneratedImage = async (msg) => {
    const url = msg?.metadata?.generated_image_url
    if (!url) return
    const mime = msg?.metadata?.image_mime_type || 'image/jpeg'
    const ext = mime === 'image/jpeg' ? 'jpg' : mime === 'image/webp' ? 'webp' : 'png'
    const filename = `aivora-image-${msg.id}.${ext}`
    try {
      const headers = {}
      if (url.startsWith('/api/')) {
        const token = getToken()
        if (token) headers.Authorization = `Bearer ${token}`
      }
      const res = await fetch(url, { headers })
      const blob = await res.blob()
      const objectUrl = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = objectUrl
      a.download = filename
      document.body.appendChild(a)
      a.click()
      document.body.removeChild(a)
      URL.revokeObjectURL(objectUrl)
      setDownloadedId(msg.id)
      setTimeout(() => setDownloadedId(null), 1800)
    } catch {
      const a = document.createElement('a')
      a.href = url
      a.download = filename
      document.body.appendChild(a)
      a.click()
      document.body.removeChild(a)
    }
  }

  const handleDownloadGeneratedFile = async (fileMeta, msgId) => {
    if (!fileMeta?.file_id) return
    try {
      const blob = await api.downloadGeneratedFileBlob(fileMeta.file_id)
      const objectUrl = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = objectUrl
      a.download = fileMeta.filename || `aivora-file.${fileMeta.file_format || 'pdf'}`
      document.body.appendChild(a)
      a.click()
      document.body.removeChild(a)
      URL.revokeObjectURL(objectUrl)
      setDownloadedFileId(msgId)
      setTimeout(() => setDownloadedFileId(null), 1800)
    } catch (err) {
      const msg = err?.message || ''
      if (/not found/i.test(msg)) {
        setUploadError(
          'This earlier file is no longer stored under your active session. Ask AIVORA in this chat (e.g., "Make a new PDF version") to regenerate a downloadable copy.'
        )
      } else {
        setUploadError(msg || 'Failed to download generated file.')
      }
    }
  }

  const handlePreviewGeneratedPdf = async (fileMeta) => {
    if (!fileMeta?.file_id) return
    try {
      const blob = await api.downloadGeneratedFileBlob(fileMeta.file_id, { inline: true })
      const objectUrl = URL.createObjectURL(blob)
      setPreviewPdfModal((prev) => {
        if (prev?.url) URL.revokeObjectURL(prev.url)
        return { url: objectUrl, filename: fileMeta.filename || 'document.pdf' }
      })
    } catch (err) {
      setUploadError(err?.message || 'Unable to preview PDF document.')
    }
  }

  const handleDocPick = async (e) => {
    const file = e.target.files?.[0]
    if (!file) return
    setUploadError('')
    setUploadingFile(true)
    try {
      await onUploadDocumentInline(file)
    } catch (err) {
      setUploadError(err.message || 'Failed to upload document.')
    } finally {
      setUploadingFile(false)
      e.target.value = ''
    }
  }

  const handleImagePick = async (e) => {
    const file = e.target.files?.[0]
    if (!file) return
    setUploadError('')
    setUploadingFile(true)
    try {
      await onUploadImageInline(file)
    } catch (err) {
      setUploadError(err.message || 'Failed to upload image.')
    } finally {
      setUploadingFile(false)
      e.target.value = ''
    }
  }

  const selectedDocs = documents.filter((d) => selectedDocIds.includes(d.id))
  const isEmpty = messages.length === 0

  const renderComposer = (isCentered) => (
    <form
      onSubmit={handleSubmit}
      className={`w-full ${isCentered ? 'max-w-3xl mx-auto' : 'max-w-4xl mx-auto'}`}
    >
      {/* Active Context Badges */}
      {(selectedDocs.length > 0 ||
        attachedImage ||
        uploadError ||
        voice.voiceError ||
        voice.isListening ||
        voice.isTranscribing) && (
        <div className="flex flex-wrap items-center gap-2 mb-2 px-1">
          {selectedDocs.map((doc) => (
            <span
              key={doc.id}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs bg-cyan-500/15 border border-cyan-500/30 text-cyan-600 dark:text-cyan-300"
            >
              <FileText className="w-3 h-3" />
              <span className="max-w-[160px] truncate">{doc.filename}</span>
            </span>
          ))}

          {attachedImage && (
            <div className="inline-flex items-center gap-2 px-2.5 py-1 rounded-xl bg-violet-500/15 border border-violet-500/30 text-xs text-violet-300">
              <img
                src={attachedImage.previewUrl}
                alt="Attached"
                className="w-6 h-6 rounded object-cover"
              />
              <span className="max-w-[140px] truncate">{attachedImage.filename}</span>
              {attachedImage.isEditReference && (
                <span className="px-1.5 py-0.5 rounded bg-violet-500/25 text-[10px] font-medium text-violet-200">
                  Edit Ref
                </span>
              )}
              <button
                type="button"
                onClick={onClearAttachedImage}
                aria-label="Remove attached image"
                className="hover:text-white"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            </div>
          )}

          {(uploadError || voice.voiceError) && (
            <div
              role="alert"
              className="inline-flex items-center gap-1.5 px-3 py-1 rounded-lg bg-rose-500/15 border border-rose-500/30 text-xs text-rose-400"
            >
              <AlertCircle className="w-3.5 h-3.5 shrink-0" />
              <span>{uploadError || voice.voiceError}</span>
              <button
                type="button"
                onClick={() => {
                  setUploadError('')
                  voice.setVoiceError?.('')
                }}
                aria-label="Dismiss error"
                className="ml-1 hover:text-rose-200"
              >
                <X className="w-3 h-3" />
              </button>
            </div>
          )}

          {voice.isListening && (
            <div className="inline-flex items-center gap-2 px-3 py-1 rounded-lg bg-rose-500/15 border border-rose-500/35 text-xs text-rose-300">
              <span className="w-2 h-2 rounded-full bg-rose-500 animate-ping" />
              <span>Recording {formatDuration(voice.recordingSeconds)}</span>
              <button
                type="button"
                onClick={() => voice.stopListening()}
                aria-label="Stop recording"
                className="ml-1 px-2 py-0.5 rounded bg-rose-600 hover:bg-rose-500 text-white text-[11px] font-medium"
              >
                Stop Recording
              </button>
            </div>
          )}

          {voice.isTranscribing && (
            <div className="inline-flex items-center gap-1.5 px-3 py-1 rounded-lg bg-cyan-500/15 border border-cyan-500/30 text-xs text-cyan-300">
              <Loader2 className="w-3.5 h-3.5 animate-spin shrink-0" />
              <span>Transcribing audio...</span>
            </div>
          )}
        </div>
      )}

      <div className="rounded-2xl border border-slate-300 dark:border-[#1e2943] bg-white/95 dark:bg-[#0d1426]/95 shadow-lg shadow-cyan-950/10 focus-within:border-cyan-500/70 transition-colors">
        <textarea
          rows={isCentered ? 3 : 2}
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={handleKeyDown}
          placeholder="Message AIVORA... (or ask to create an image; Shift+Enter for new line)"
          className="w-full px-4 pt-3.5 pb-2 bg-transparent text-sm sm:text-[15px] text-slate-900 dark:text-slate-100 placeholder-slate-400 resize-none focus:outline-none"
        />

        {/* Composer Action Toolbar */}
        <div className="flex flex-wrap items-center justify-between gap-2 px-3 pb-2.5 pt-1 border-t border-slate-100 dark:border-[#1a233b]">
          <div className="flex flex-wrap items-center gap-1.5">
            <input
              ref={docInputRef}
              type="file"
              accept=".pdf,.docx,.txt,.pptx"
              className="hidden"
              onChange={handleDocPick}
            />
            <input
              ref={imageInputRef}
              type="file"
              accept="image/png,image/jpeg,image/webp"
              className="hidden"
              onChange={handleImagePick}
            />

            <button
              type="button"
              onClick={() => docInputRef.current?.click()}
              disabled={uploadingFile}
              title="Upload Document (PDF, DOCX, TXT, PPTX)"
              className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
            >
              {uploadingFile ? (
                <Loader2 className="w-4 h-4 animate-spin text-cyan-400" />
              ) : (
                <Paperclip className="w-4 h-4 text-cyan-400" />
              )}
              <span className="hidden sm:inline">Doc</span>
            </button>

            <button
              type="button"
              onClick={() => imageInputRef.current?.click()}
              disabled={uploadingFile}
              title="Upload Image for Gemini Vision Analysis"
              className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
            >
              <ImageIcon className="w-4 h-4 text-violet-400" />
              <span className="hidden sm:inline">Image</span>
            </button>

            <button
              type="button"
              onClick={onOpenDocuments}
              title="Select Uploaded Documents for RAG"
              className={`inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs transition-colors ${
                selectedDocs.length > 0
                  ? 'bg-cyan-500/15 text-cyan-500 border border-cyan-500/30'
                  : 'text-slate-500 dark:text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800'
              }`}
            >
              <FileText className="w-3.5 h-3.5" />
              <span>RAG ({selectedDocs.length})</span>
            </button>

            <button
              type="button"
              onClick={onToggleWebResearch}
              title={
                !isOnline
                  ? 'Web Research requires internet (currently offline)'
                  : 'Toggle Web Research'
              }
              className={`inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs transition-colors ${
                webResearchEnabled
                  ? 'bg-blue-500/15 text-blue-400 border border-blue-500/30'
                  : 'text-slate-500 dark:text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800'
              }`}
            >
              <Globe className="w-3.5 h-3.5" />
              <span className="hidden sm:inline">
                {!isOnline && webResearchEnabled ? 'Web (Offline)' : 'Web'}
              </span>
            </button>

            <button
              type="button"
              onClick={onToggleCodingMode}
              title="Toggle Coding Assistant Mode"
              className={`inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs transition-colors ${
                codingMode
                  ? 'bg-violet-500/15 text-violet-400 border border-violet-500/30'
                  : 'text-slate-500 dark:text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800'
              }`}
            >
              <Code2 className="w-3.5 h-3.5" />
              <span className="hidden sm:inline">Code</span>
            </button>

            <button
              type="button"
              onClick={onToggleImageGenMode}
              title="Toggle Cloudflare FLUX Schnell Image Generation Mode (@cf/black-forest-labs/flux-1-schnell)"
              className={`inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs transition-colors ${
                imageGenMode
                  ? 'bg-emerald-500/15 text-emerald-400 border border-emerald-500/30'
                  : 'text-slate-500 dark:text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800'
              }`}
            >
              <Wand2 className="w-3.5 h-3.5" />
              <span className="hidden sm:inline">Image Gen</span>
            </button>

            <div className="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-slate-100 dark:bg-[#11182c] text-xs text-slate-600 dark:text-slate-300">
              <Languages className="w-3.5 h-3.5 text-cyan-400" />
              <select
                value={language}
                onChange={(e) => onLanguageChange(e.target.value)}
                aria-label="Response Language"
                className="bg-transparent focus:outline-none text-xs cursor-pointer"
              >
                <option value="auto" className="dark:bg-[#0b1120]">Auto</option>
                <option value="en" className="dark:bg-[#0b1120]">English</option>
                <option value="hi" className="dark:bg-[#0b1120]">Hindi</option>
                <option value="kn" className="dark:bg-[#0b1120]">Kannada</option>
                <option value="es" className="dark:bg-[#0b1120]">Spanish</option>
                <option value="fr" className="dark:bg-[#0b1120]">French</option>
              </select>
            </div>
          </div>

          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={handleMicToggle}
              disabled={Boolean(voice.isTranscribing)}
              title={
                voice.isTranscribing
                  ? 'Transcribing audio...'
                  : voice.isListening
                  ? 'Stop voice recording'
                  : 'Start voice recording'
              }
              aria-label={voice.isListening ? 'Stop voice recording' : 'Start voice recording'}
              className={`p-2 rounded-xl transition-all disabled:opacity-50 ${
                voice.isListening
                  ? 'bg-rose-500/20 text-rose-400 ring-2 ring-rose-500/40 animate-pulse'
                  : 'text-slate-500 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800'
              }`}
            >
              {voice.isTranscribing ? (
                <Loader2 aria-hidden="true" className="w-4 h-4 animate-spin text-cyan-400" />
              ) : voice.isListening ? (
                <MicOff aria-hidden="true" className="w-4 h-4" />
              ) : (
                <Mic aria-hidden="true" className="w-4 h-4" />
              )}
            </button>

            {streaming ? (
              <button
                type="button"
                onClick={onStopGeneration}
                title="Stop generation"
                className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-rose-600 hover:bg-rose-500 text-white text-xs font-medium shadow-sm"
              >
                <Square className="w-3.5 h-3.5 fill-current" />
                <span>Stop</span>
              </button>
            ) : (
              <button
                type="submit"
                disabled={!input.trim() && !attachedImage}
                title="Send message"
                className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-gradient-to-r from-cyan-500 via-blue-600 to-violet-600 hover:from-cyan-400 hover:via-blue-500 hover:to-violet-500 text-white text-xs font-medium disabled:opacity-40 shadow-md shadow-cyan-500/20 transition-all"
              >
                <Send className="w-3.5 h-3.5" />
                <span className="hidden sm:inline">Send</span>
              </button>
            )}
          </div>
        </div>
      </div>
    </form>
  )

  const geminiState = geminiStatus?.state || 'checking'
  const statusMeta =
    geminiState === 'connected'
      ? {
          dot: 'bg-emerald-400',
          label: 'Gemini Ready',
          badgeClass:
            'border-emerald-500/30 bg-emerald-500/10 text-emerald-500 dark:text-emerald-300',
        }
      : geminiState === 'checking' || geminiState === 'rate_limited'
      ? {
          dot: 'bg-amber-400 animate-pulse',
          label: geminiState === 'checking' ? 'Connecting Gemini...' : 'Rate Limited',
          badgeClass:
            'border-amber-500/35 bg-amber-500/10 text-amber-600 dark:text-amber-300',
        }
      : {
          dot: 'bg-rose-500',
          label:
            geminiState === 'not_configured'
              ? 'API Key Not Set'
              : geminiState === 'auth_error'
              ? 'Invalid Key'
              : geminiState === 'model_missing'
              ? 'Model Unsupported'
              : 'Gemini Offline',
          badgeClass:
            'border-rose-500/35 bg-rose-500/10 text-rose-500 dark:text-rose-300',
        }

  const showStatusBanner = geminiState !== 'connected' && geminiState !== 'checking'

  return (
    <div className="flex-1 flex flex-col min-w-0 h-full relative">
      {/* Top Header Bar */}
      <header className="flex items-center justify-between px-4 py-3 border-b border-slate-200 dark:border-[#1e2943] bg-white/80 dark:bg-[#080d1a]/80 backdrop-blur-md">
        <div className="flex items-center gap-3 min-w-0">
          <button
            type="button"
            onClick={onOpenMobileSidebar}
            className="lg:hidden p-1.5 rounded-lg text-slate-500 hover:text-cyan-400 hover:bg-slate-100 dark:hover:bg-slate-800"
          >
            <Menu className="w-5 h-5" />
          </button>
          <div className="min-w-0">
            <h1 className="text-sm font-semibold text-slate-900 dark:text-slate-100 truncate">
              {conversation?.title || 'New Conversation'}
            </h1>
            <p className="text-[11px] text-slate-400">Think Beyond. Ask Aivora.</p>
          </div>
        </div>

        {/* Gemini Status, Model Selector & Retry */}
        <div className="flex items-center gap-2 flex-wrap justify-end">
          {!isOnline && (
            <div
              className="flex items-center gap-1 px-2 py-1 rounded-xl border border-slate-300 dark:border-slate-700 bg-slate-100 dark:bg-[#11182c] text-[11px] text-slate-500 dark:text-slate-300"
              title="Offline: saved history and documents remain readable; Gemini API requires internet."
            >
              <Globe className="w-3 h-3 text-amber-400" />
              <span className="hidden md:inline">Offline Mode</span>
            </div>
          )}

          <div
            className={`flex items-center gap-1.5 px-2.5 py-1 rounded-xl border text-xs ${statusMeta.badgeClass}`}
            title={geminiStatus?.message || statusMeta.label}
          >
            <span className={`w-2 h-2 rounded-full ${statusMeta.dot}`} />
            <span className="hidden sm:inline font-medium">{statusMeta.label}</span>
          </div>

          <div className="flex items-center gap-1.5 px-2.5 py-1 rounded-xl border border-slate-200 dark:border-[#1e2943] bg-slate-50 dark:bg-[#11182c] text-xs">
            <select
              value={selectedGeminiModel}
              onChange={(e) => onSelectGeminiModel?.(e.target.value)}
              aria-label="Gemini Model"
              className="bg-transparent text-xs font-medium text-slate-700 dark:text-slate-200 focus:outline-none max-w-[180px]"
            >
              {(geminiStatus?.models?.length > 0
                ? geminiStatus.models
                : [
                    { name: 'gemini-3.1-flash-lite', display_name: 'Gemini 3.1 Flash-Lite' },
                    { name: 'gemini-3.5-flash-lite', display_name: 'Gemini 3.5 Flash-Lite' },
                    { name: 'gemini-3.8-flash', display_name: 'Gemini 3.8 Flash' },
                  ]
              ).map((m) => (
                <option key={m.name} value={m.name} className="dark:bg-[#0b1120]">
                  {m.name}
                </option>
              ))}
            </select>
          </div>

          <button
            type="button"
            onClick={onCheckGemini}
            title="Verify Gemini API connection"
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-xl border border-slate-200 dark:border-[#1e2943] bg-slate-50 dark:bg-[#11182c] text-xs text-slate-600 dark:text-slate-300 hover:border-cyan-500/50 hover:text-cyan-400 transition-colors"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${geminiState === 'checking' ? 'animate-spin' : ''}`} />
            <span className="hidden md:inline">Check</span>
          </button>
        </div>
      </header>

      {/* Gemini Error Banner (only when disconnected or misconfigured) */}
      {showStatusBanner && (
        <div
          className={`mx-4 mt-3 p-3.5 rounded-xl border text-xs flex flex-col sm:flex-row sm:items-start justify-between gap-3 ${
            geminiState === 'rate_limited'
              ? 'border-amber-500/35 bg-amber-500/10 text-amber-800 dark:text-amber-200'
              : 'border-rose-500/35 bg-rose-500/10 text-rose-800 dark:text-rose-200'
          }`}
        >
          <div className="space-y-1 flex-1">
            <div className="font-semibold flex items-center gap-1.5">
              <AlertCircle className="w-4 h-4 shrink-0" />
              <span>
                {geminiStatus?.message || 'Google Gemini backend connection needs attention.'}
              </span>
            </div>
            <p className="opacity-90">
              Ensure the Python backend is running and{' '}
              <code className="px-1.5 py-0.5 rounded bg-black/20 font-mono">GEMINI_API_KEY</code> is configured in{' '}
              <code className="px-1.5 py-0.5 rounded bg-black/20 font-mono">AIVORA/backend/.env</code>.
            </p>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={onCheckGemini}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-black/20 hover:bg-black/30 font-medium"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${geminiState === 'checking' ? 'animate-spin' : ''}`} />
              <span>Retry</span>
            </button>
          </div>
        </div>
      )}

      {/* Main Content Area */}
      <div className="flex-1 overflow-y-auto px-4 py-6">
        {isEmpty ? (
          <div className="h-full flex flex-col items-center justify-center max-w-4xl mx-auto text-center space-y-6 py-6">
            <div className="relative">
              <div className="absolute -inset-6 rounded-full bg-gradient-to-tr from-cyan-500/20 via-blue-500/15 to-violet-500/20 blur-2xl" />
              <AivoraLogo size={62} showText={false} className="relative" />
            </div>

            <div className="space-y-2 max-w-xl">
              <h2 className="text-2xl sm:text-3xl font-bold tracking-tight bg-gradient-to-r from-slate-900 via-cyan-700 to-violet-600 dark:from-white dark:via-cyan-200 dark:to-violet-300 bg-clip-text text-transparent">
                Hello! I'm Aivora. What would you like to explore today?
              </h2>
              <p className="text-sm text-slate-500 dark:text-slate-400">
                Think Beyond. Ask Aivora. Fast Google Gemini AI, real image generation, PDF/DOCX/TXT RAG with citations, coding help, and voice.
              </p>
            </div>

            {renderComposer(true)}

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 w-full max-w-3xl pt-2">
              {SUGGESTED_PROMPTS.map((item) => (
                <button
                  key={item.title}
                  type="button"
                  onClick={() => {
                    if (item.mode === 'coding' && !codingMode) onToggleCodingMode()
                    if (item.mode === 'image' && !imageGenMode) onToggleImageGenMode?.()
                    setInput(item.prompt)
                  }}
                  className="text-left p-3.5 rounded-2xl border border-slate-200 dark:border-[#1e2943] bg-white/70 dark:bg-[#0d1426]/80 hover:border-cyan-500/50 hover:bg-cyan-500/5 transition-all group"
                >
                  <div className="text-xs font-semibold text-cyan-600 dark:text-cyan-400 flex items-center gap-1.5 mb-1">
                    <Sparkles className="w-3.5 h-3.5" />
                    {item.title}
                  </div>
                  <p className="text-xs text-slate-600 dark:text-slate-300 line-clamp-2">
                    {item.prompt}
                  </p>
                </button>
              ))}
            </div>
          </div>
        ) : (
          <div className="max-w-4xl mx-auto space-y-5">
            {messages.map((msg) => {
              const isUser = msg.role === 'user'
              const isEditing = editingId === msg.id
              const citations = msg.metadata?.citations || []
              const webSources = msg.metadata?.web_sources || []
              const imageUrl = msg.metadata?.image_preview_url
              const generatedImageUrl = msg.metadata?.generated_image_url
              const generatedFile = msg.metadata?.generated_file

              return (
                <div
                  key={msg.id}
                  className={`flex ${isUser ? 'justify-end' : 'justify-start'} animate-fade-in`}
                >
                  <div
                    className={`group max-w-[92%] sm:max-w-[82%] rounded-2xl px-4 py-3 shadow-sm ${
                      isUser
                        ? 'bg-gradient-to-br from-cyan-600 via-blue-600 to-violet-600 text-white'
                        : msg.error
                        ? 'bg-rose-500/10 border border-rose-500/35 text-rose-300'
                        : 'bg-white dark:bg-[#0f172a] border border-slate-200 dark:border-[#1e2943] text-slate-900 dark:text-slate-100'
                    }`}
                  >
                    {imageUrl && (
                      <img
                        src={imageUrl}
                        alt="Uploaded visual context"
                        className="max-h-56 rounded-xl mb-2.5 border border-white/20 object-contain"
                      />
                    )}

                    {generatedImageUrl && (
                      <div className="mb-3 space-y-2">
                        <img
                          src={generatedImageUrl}
                          alt={msg.metadata?.image_prompt || 'AI generated image'}
                          className="w-full max-w-[512px] rounded-xl border border-slate-200 dark:border-[#1e2943] shadow-md object-contain bg-black/20"
                        />
                        <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                          <span className="text-[11px] text-slate-400">
                            {msg.metadata?.image_model || '@cf/black-forest-labs/flux-1-schnell'} •{' '}
                            {(msg.metadata?.image_mime_type || 'image/jpeg').split('/')[1]?.toUpperCase() || 'JPG'}
                          </span>
                          <div className="flex items-center gap-1.5">
                            {msg.metadata?.image_id && onSelectImageForEdit && (
                              <button
                                type="button"
                                onClick={() => onSelectImageForEdit(msg)}
                                aria-label="Edit Image"
                                className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-violet-600/80 hover:bg-violet-500 text-white font-medium transition-colors"
                              >
                                <Wand2 aria-hidden="true" className="w-3.5 h-3.5" />
                                <span>Edit Image</span>
                              </button>
                            )}
                            <button
                              type="button"
                              onClick={() => handleDownloadGeneratedImage(msg)}
                              aria-label="Download Image"
                              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-cyan-600 hover:bg-cyan-500 text-white font-medium transition-colors"
                            >
                              {downloadedId === msg.id ? (
                                <>
                                  <Check aria-hidden="true" className="w-3.5 h-3.5" />
                                  <span>Downloaded</span>
                                </>
                              ) : (
                                <>
                                  <Download aria-hidden="true" className="w-3.5 h-3.5" />
                                  <span>Download Image</span>
                                </>
                              )}
                            </button>
                          </div>
                        </div>
                      </div>
                    )}

                    {generatedFile && (
                      <div
                        data-testid="generated-file-card"
                        className="mb-3 rounded-xl border border-slate-200 dark:border-[#1e2943] bg-slate-50 dark:bg-[#080d1a] p-3.5 space-y-3"
                      >
                        <div className="flex items-start justify-between gap-3">
                          <div className="flex items-center gap-2.5 min-w-0">
                            <div
                              className={`w-9 h-9 rounded-lg flex items-center justify-center shrink-0 text-xs font-bold uppercase ${
                                generatedFile.file_format === 'pptx'
                                  ? 'bg-amber-500/20 text-amber-400 border border-amber-500/35'
                                  : 'bg-rose-500/20 text-rose-400 border border-rose-500/35'
                              }`}
                            >
                              {generatedFile.file_format || 'FILE'}
                            </div>
                            <div className="min-w-0">
                              <div className="text-sm font-semibold text-slate-900 dark:text-slate-100 truncate">
                                {generatedFile.filename}
                              </div>
                              <div className="text-[11px] text-slate-500 dark:text-slate-400">
                                {String(generatedFile.file_format || 'pdf').toUpperCase()} •{' '}
                                {generatedFile.file_format === 'pptx'
                                  ? `${generatedFile.slide_count || 0} slides`
                                  : `${generatedFile.page_count || 0} pages`}{' '}
                                • {formatFileBytes(generatedFile.file_size)}
                              </div>
                            </div>
                          </div>
                        </div>

                        <div className="flex flex-wrap items-center gap-2">
                          <button
                            type="button"
                            onClick={() => handleDownloadGeneratedFile(generatedFile, msg.id)}
                            aria-label={`Download ${String(generatedFile.file_format || 'file').toUpperCase()}`}
                            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-cyan-600 hover:bg-cyan-500 text-white text-xs font-medium transition-colors"
                          >
                            {downloadedFileId === msg.id ? (
                              <>
                                <Check aria-hidden="true" className="w-3.5 h-3.5" />
                                <span>Downloaded</span>
                              </>
                            ) : (
                              <>
                                <Download aria-hidden="true" className="w-3.5 h-3.5" />
                                <span>
                                  Download {String(generatedFile.file_format || 'FILE').toUpperCase()}
                                </span>
                              </>
                            )}
                          </button>

                          {generatedFile.file_format === 'pdf' && (
                            <button
                              type="button"
                              onClick={() => handlePreviewGeneratedPdf(generatedFile)}
                              aria-label="Preview PDF"
                              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-slate-200 dark:bg-slate-800 hover:bg-slate-300 dark:hover:bg-slate-700 text-slate-800 dark:text-slate-200 text-xs font-medium transition-colors"
                            >
                              <Eye aria-hidden="true" className="w-3.5 h-3.5" />
                              <span>Preview PDF</span>
                            </button>
                          )}

                          {!streaming && onRegenerateMessage && (
                            <button
                              type="button"
                              onClick={() => onRegenerateMessage(msg.id)}
                              aria-label="Generate another version"
                              className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border border-slate-300 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 text-slate-600 dark:text-slate-300 text-xs transition-colors"
                            >
                              <RefreshCw aria-hidden="true" className="w-3.5 h-3.5" />
                              <span>New Version</span>
                            </button>
                          )}
                        </div>
                      </div>
                    )}

                    {isEditing ? (
                      <div className="space-y-2 min-w-[260px]">
                        <textarea
                          rows={3}
                          value={editText}
                          onChange={(e) => setEditText(e.target.value)}
                          className="w-full p-2 rounded-lg text-sm bg-black/25 border border-white/30 text-white focus:outline-none"
                        />
                        <div className="flex justify-end gap-2">
                          <button
                            type="button"
                            onClick={() => setEditingId(null)}
                            className="px-2.5 py-1 rounded-lg text-xs bg-black/25 hover:bg-black/40"
                          >
                            Cancel
                          </button>
                          <button
                            type="button"
                            onClick={() => {
                              onEditMessage(msg.id, editText)
                              setEditingId(null)
                            }}
                            className="px-2.5 py-1 rounded-lg text-xs bg-white text-slate-900 font-medium"
                          >
                            Save & Regenerate
                          </button>
                        </div>
                      </div>
                    ) : isUser ? (
                      <div className="text-sm sm:text-[15px] whitespace-pre-wrap break-words">
                        {msg.content}
                      </div>
                    ) : (
                      <div className="space-y-3">
                        {msg.content ? (
                          <MarkdownRenderer
                            content={msg.content}
                            isStreaming={
                              Boolean(streaming) &&
                              msg.id === messages[messages.length - 1]?.id
                            }
                          />
                        ) : streaming ? (
                          <div className="flex items-center gap-2 text-xs text-cyan-400">
                            <Loader2 className="w-4 h-4 animate-spin" />
                            <span>Aivora is thinking...</span>
                          </div>
                        ) : null}

                        {/* Document Citations */}
                        {citations.length > 0 && (
                          <div className="pt-2 border-t border-slate-200 dark:border-slate-800 space-y-1.5">
                            <div className="text-[11px] font-semibold uppercase tracking-wider text-cyan-500">
                              Document Citations
                            </div>
                            <div className="flex flex-wrap gap-1.5">
                              {citations.map((c, idx) => (
                                <div
                                  key={idx}
                                  title={c.excerpt || ''}
                                  className="px-2.5 py-1 rounded-lg bg-cyan-500/10 border border-cyan-500/25 text-[11px] text-cyan-600 dark:text-cyan-300"
                                >
                                  {c.filename}
                                  {c.page_number ? ` • p.${c.page_number}` : ''}
                                </div>
                              ))}
                            </div>
                          </div>
                        )}

                        {/* Web Research Sources */}
                        {webSources.length > 0 && (
                          <div className="pt-2 border-t border-slate-200 dark:border-slate-800 space-y-1.5">
                            <div className="text-[11px] font-semibold uppercase tracking-wider text-blue-400">
                              Retrieved Web Sources
                            </div>
                            <div className="space-y-1">
                              {webSources.map((src, idx) => (
                                <a
                                  key={idx}
                                  href={src.url}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                  className="flex items-center gap-1.5 text-xs text-blue-400 hover:text-blue-300 hover:underline truncate"
                                >
                                  <ExternalLink className="w-3 h-3 shrink-0" />
                                  <span className="truncate">{src.title || src.url}</span>
                                </a>
                              ))}
                            </div>
                          </div>
                        )}
                      </div>
                    )}

                    {/* Message Action Bar */}
                    {!isEditing && (
                      <div
                        className={`flex items-center gap-1 mt-2 pt-1.5 border-t text-[11px] ${
                          isUser
                            ? 'border-white/15 text-white/80 justify-end'
                            : 'border-slate-100 dark:border-slate-800/80 text-slate-400'
                        }`}
                      >
                        <button
                          type="button"
                          onClick={() => handleCopy(msg.id, msg.content)}
                          title="Copy message"
                          aria-label="Copy message"
                          className="p-1 rounded hover:bg-black/10 dark:hover:bg-white/10"
                        >
                          {copiedId === msg.id ? (
                            <Check aria-hidden="true" className="w-3.5 h-3.5 text-emerald-400" />
                          ) : (
                            <Copy aria-hidden="true" className="w-3.5 h-3.5" />
                          )}
                        </button>

                        {!isUser && msg.content && (
                          <button
                            type="button"
                            onClick={() => voice.speak(msg.content, msg.id)}
                            title={
                              voice.speakingMessageId === msg.id && voice.isSpeaking
                                ? 'Stop speaking'
                                : 'Read response aloud'
                            }
                            aria-label={
                              voice.speakingMessageId === msg.id && voice.isSpeaking
                                ? 'Stop speaking'
                                : 'Read response aloud'
                            }
                            className="p-1 rounded hover:bg-black/10 dark:hover:bg-white/10"
                          >
                            {voice.speakingMessageId === msg.id && voice.isSpeaking ? (
                              <VolumeX aria-hidden="true" className="w-3.5 h-3.5 text-cyan-400" />
                            ) : (
                              <Volume2 aria-hidden="true" className="w-3.5 h-3.5" />
                            )}
                          </button>
                        )}

                        {!isUser && !streaming && (
                          <button
                            type="button"
                            onClick={() => onRegenerateMessage(msg.id)}
                            title="Regenerate response"
                            aria-label="Regenerate response"
                            className="p-1 rounded hover:bg-black/10 dark:hover:bg-white/10"
                          >
                            <RefreshCw aria-hidden="true" className="w-3.5 h-3.5" />
                          </button>
                        )}

                        {msg.error && !streaming && (
                          <button
                            type="button"
                            onClick={() => onRetryMessage(msg.id)}
                            title="Retry failed request"
                            aria-label="Retry failed request"
                            className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-rose-500/20 text-rose-300 hover:bg-rose-500/30"
                          >
                            <RotateCcw aria-hidden="true" className="w-3 h-3" />
                            Retry
                          </button>
                        )}

                        {isUser && !streaming && (
                          <button
                            type="button"
                            onClick={() => {
                              setEditingId(msg.id)
                              setEditText(msg.content)
                            }}
                            title="Edit message"
                            aria-label="Edit message"
                            className="p-1 rounded hover:bg-black/15"
                          >
                            <Edit3 aria-hidden="true" className="w-3.5 h-3.5" />
                          </button>
                        )}

                        {!streaming && (
                          <button
                            type="button"
                            onClick={() => onDeleteMessage(msg.id)}
                            title="Delete message"
                            aria-label="Delete message"
                            className="p-1 rounded hover:bg-black/10 dark:hover:bg-white/10 hover:text-rose-400"
                          >
                            <Trash2 aria-hidden="true" className="w-3.5 h-3.5" />
                          </button>
                        )}

                        {!isUser && msg.metadata?.model && (
                          <span className="ml-auto text-[10px] text-slate-400/80 font-mono">
                            {msg.metadata.model}
                            {msg.metadata.fallback_used ? ' (fallback)' : ''}
                          </span>
                        )}
                      </div>
                    )}
                  </div>
                </div>
              )
            })}
            <div ref={messagesEndRef} />
          </div>
        )}
      </div>

      {/* Bottom Composer when conversation has messages */}
      {!isEmpty && (
        <div className="px-4 pb-4 pt-2 border-t border-slate-200/70 dark:border-[#1e2943]/80 bg-white/75 dark:bg-[#060913]/85 backdrop-blur-md">
          {renderComposer(false)}
        </div>
      )}

      {/* Inline PDF Preview Modal */}
      {previewPdfModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4">
          <div className="w-full max-w-5xl h-[85vh] rounded-2xl border border-slate-700 bg-[#0b1120] flex flex-col overflow-hidden shadow-2xl">
            <div className="flex items-center justify-between px-4 py-3 border-b border-slate-800">
              <div className="text-sm font-semibold text-white truncate">
                {previewPdfModal.filename}
              </div>
              <button
                type="button"
                aria-label="Close PDF preview"
                onClick={() => {
                  URL.revokeObjectURL(previewPdfModal.url)
                  setPreviewPdfModal(null)
                }}
                className="p-1.5 rounded-lg text-slate-400 hover:text-white hover:bg-slate-800"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <iframe
              title={previewPdfModal.filename}
              src={previewPdfModal.url}
              className="flex-1 w-full bg-white"
            />
          </div>
        </div>
      )}
    </div>
  )
}
