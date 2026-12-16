import React, { useState } from 'react'
import {
  BookOpen,
  FileText,
  GitCompare,
  GraduationCap,
  ListChecks,
  Loader2,
  Sparkles,
  Trash2,
  Upload,
  X,
} from 'lucide-react'
import { api } from '../services/api'
import { browserDb } from '../services/browserDb'
import {
  buildDocumentAnalysisPrompt,
  chunkExtractedPages,
  extractPagesFromBuffer,
  retrieveRelevantChunks,
} from '../services/browserDocuments'

export function DocumentsModal({
  open,
  onClose,
  documents,
  selectedDocIds,
  onToggleSelectDoc,
  onRefreshDocuments,
  onInsertAssistantResult,
  geminiModel = 'gemini-3.1-flash-lite',
  backendUser = null,
  onEnsureBackendAuth,
  onOpenAuthModal,
}) {
  const [uploading, setUploading] = useState(false)
  const [busyDocAction, setBusyDocAction] = useState('')
  const [paragraphInput, setParagraphInput] = useState('')
  const [explainDocId, setExplainDocId] = useState('')
  const [error, setError] = useState('')

  if (!open) return null

  const handleUpload = async (e) => {
    const file = e.target.files?.[0]
    if (!file) return
    setError('')
    setUploading(true)
    try {
      const arrayBuffer = await file.arrayBuffer()
      const extracted = await extractPagesFromBuffer(file.name, arrayBuffer)
      const chunks = chunkExtractedPages(extracted.pages)
      await browserDb.saveDocumentWithChunks(
        {
          filename: file.name,
          file_type: extracted.file_type,
          file_size: file.size,
          page_count: extracted.page_count,
        },
        chunks
      )
      await onRefreshDocuments()
    } catch (err) {
      setError(err.message || 'Browser document processing failed.')
    } finally {
      setUploading(false)
      e.target.value = ''
    }
  }

  const handleDelete = async (id) => {
    setError('')
    try {
      await browserDb.deleteDocument(id)
      await onRefreshDocuments()
    } catch (err) {
      setError(err.message || 'Failed to delete document.')
    }
  }

  const runBrowserDocTask = async ({ doc, mode, docIds }) => {
    if (!backendUser) {
      if (onEnsureBackendAuth) {
        await onEnsureBackendAuth()
      } else {
        onOpenAuthModal?.()
        setError('Please sign in to your AIVORA backend account to analyze documents.')
        return
      }
    }
    const targetIds = docIds || [doc.id]
    const allChunks = await browserDb.getChunksForDocuments(targetIds)
    if (allChunks.length === 0) {
      setError('No extractable text was found in the selected document(s).')
      return
    }

    const docMap = {}
    for (const d of documents) {
      docMap[d.id] = d.filename
    }

    let chosenChunks = []
    if (mode === 'explain_paragraph') {
      if (!paragraphInput.trim()) {
        setError('Paste a paragraph first.')
        return
      }
      chosenChunks = retrieveRelevantChunks(paragraphInput, allChunks, docMap, 3)
    } else if (mode === 'compare') {
      const byDoc = []
      for (const did of targetIds) {
        const subset = allChunks
          .filter((c) => c.document_id === did)
          .slice(0, 3)
          .map((c) => ({
            document_id: c.document_id,
            filename: docMap[c.document_id] || 'document',
            page_number: c.page_number,
            chunk_index: c.chunk_index,
            content: c.content,
          }))
        byDoc.push(...subset)
      }
      chosenChunks = byDoc
    } else {
      chosenChunks = allChunks.slice(0, 6).map((c) => ({
        document_id: c.document_id,
        filename: docMap[c.document_id] || 'document',
        page_number: c.page_number,
        chunk_index: c.chunk_index,
        content: c.content,
      }))
    }

    const labelName =
      mode === 'compare'
        ? targetIds.map((id) => docMap[id] || `Doc ${id}`).join(', ')
        : doc.filename

    const userPrompt = buildDocumentAnalysisPrompt({
      mode,
      filename: labelName,
      extraText: paragraphInput,
    })

    let answer = ''
    let errMsg = ''
    await api.streamChat({
      payload: {
        message: userPrompt,
        provider: 'gemini',
        model: geminiModel,
        inline_rag_chunks: chosenChunks,
      },
      onEvent: (evt) => {
        if (evt.type === 'token') answer += evt.content || ''
        if (evt.type === 'done' && evt.full_content) answer = evt.full_content
        if (evt.type === 'error') errMsg = evt.message || 'Gemini document analysis failed.'
      },
    })
    if (errMsg) throw new Error(errMsg)

    const citations = chosenChunks.map((c) => ({
      document_id: c.document_id,
      filename: c.filename,
      page_number: c.page_number,
      excerpt: c.content.slice(0, 200),
    }))

    onInsertAssistantResult({
      promptLabel: `${mode.replace('_', ' ').toUpperCase()}: ${labelName}`,
      answer,
      citations,
    })
    onClose()
  }

  const handleAnalyze = async (doc, mode) => {
    setError('')
    setBusyDocAction(`${doc.id}:${mode}`)
    try {
      await runBrowserDocTask({ doc, mode })
    } catch (err) {
      setError(err.message || 'Document analysis failed.')
    } finally {
      setBusyDocAction('')
    }
  }

  const handleCompare = async () => {
    if (selectedDocIds.length < 2) {
      setError('Select at least 2 documents using the checkboxes to compare them.')
      return
    }
    setError('')
    setBusyDocAction('compare')
    try {
      await runBrowserDocTask({ mode: 'compare', docIds: selectedDocIds })
    } catch (err) {
      setError(err.message || 'Document comparison failed.')
    } finally {
      setBusyDocAction('')
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/65 backdrop-blur-sm">
      <div className="w-full max-w-3xl max-h-[88vh] flex flex-col rounded-2xl border border-slate-200 dark:border-[#1e2943] bg-white dark:bg-[#0b1120] shadow-2xl overflow-hidden animate-fade-in">
        <div className="flex items-center justify-between px-5 py-4 border-b border-slate-200 dark:border-[#1e2943]">
          <div>
            <h2 className="text-base font-semibold text-slate-900 dark:text-slate-100 flex items-center gap-2">
              <FileText className="w-4 h-4 text-cyan-400" />
              Browser Documents & Local RAG Intelligence
            </h2>
            <p className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">
              PDF, DOCX, TXT, and PPTX files are processed locally in your browser and stored in IndexedDB with page citations.
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="p-1.5 rounded-lg text-slate-400 hover:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-5 overflow-y-auto space-y-4">
          {error && (
            <div className="p-3 rounded-xl bg-rose-500/10 border border-rose-500/30 text-xs text-rose-400">
              {error}
            </div>
          )}

          {/* Upload + Compare Bar */}
          <div className="flex flex-wrap items-center justify-between gap-3">
            <label className="inline-flex items-center gap-2 px-4 py-2 rounded-xl bg-gradient-to-r from-cyan-500 to-blue-600 hover:from-cyan-400 hover:to-blue-500 text-white text-xs font-medium cursor-pointer shadow-sm">
              {uploading ? <Loader2 className="w-4 h-4 animate-spin" /> : <Upload className="w-4 h-4" />}
              <span>{uploading ? 'Extracting & indexing...' : 'Upload PDF / DOCX / TXT'}</span>
              <input
                type="file"
                accept=".pdf,.docx,.txt,.pptx"
                className="hidden"
                onChange={handleUpload}
                disabled={uploading}
              />
            </label>

            <button
              type="button"
              onClick={handleCompare}
              disabled={selectedDocIds.length < 2 || busyDocAction === 'compare'}
              className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl border border-violet-500/40 bg-violet-500/10 text-violet-300 hover:bg-violet-500/20 disabled:opacity-40 text-xs font-medium transition-colors"
            >
              {busyDocAction === 'compare' ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : (
                <GitCompare className="w-3.5 h-3.5" />
              )}
              <span>Compare Selected ({selectedDocIds.length})</span>
            </button>
          </div>

          {/* Document List */}
          {documents.length === 0 ? (
            <div className="py-10 text-center rounded-xl border border-dashed border-slate-300 dark:border-slate-700 text-xs text-slate-400">
              No documents uploaded yet. Upload a PDF, DOCX, TXT, or PPTX file to index it locally in IndexedDB.
            </div>
          ) : (
            <div className="space-y-2.5">
              {documents.map((doc) => {
                const isSelected = selectedDocIds.includes(doc.id)
                return (
                  <div
                    key={doc.id}
                    className={`p-3.5 rounded-xl border transition-colors ${
                      isSelected
                        ? 'border-cyan-500/50 bg-cyan-500/5'
                        : 'border-slate-200 dark:border-[#1e2943] bg-slate-50 dark:bg-[#11182c]/70'
                    }`}
                  >
                    <div className="flex items-start justify-between gap-3">
                      <label className="flex items-start gap-2.5 cursor-pointer flex-1 min-w-0">
                        <input
                          type="checkbox"
                          checked={isSelected}
                          onChange={() => onToggleSelectDoc(doc.id)}
                          className="mt-1 rounded border-slate-500 text-cyan-500 focus:ring-cyan-500"
                        />
                        <div className="min-w-0">
                          <div className="text-sm font-medium text-slate-900 dark:text-slate-100 truncate">
                            {doc.filename}
                          </div>
                          <div className="text-[11px] text-slate-400 flex flex-wrap gap-2 mt-0.5">
                            <span>{doc.file_type?.toUpperCase()}</span>
                            <span>•</span>
                            <span>{(doc.file_size / 1024).toFixed(1)} KB</span>
                            <span>•</span>
                            <span>{doc.chunk_count} chunks</span>
                            {doc.page_count ? (
                              <>
                                <span>•</span>
                                <span>{doc.page_count} pages</span>
                              </>
                            ) : null}
                            <span>•</span>
                            <span className={doc.chunk_count > 0 ? 'text-emerald-400' : 'text-amber-400'}>
                              {doc.processing_state === 'no_extractable_text' ? 'No text extracted' : 'Indexed'}
                            </span>
                          </div>
                        </div>
                      </label>

                      <button
                        type="button"
                        onClick={() => handleDelete(doc.id)}
                        title="Delete document"
                        className="p-1.5 rounded-lg text-slate-400 hover:text-rose-400 hover:bg-slate-200 dark:hover:bg-slate-800"
                      >
                        <Trash2 className="w-4 h-4" />
                      </button>
                    </div>

                    <div className="flex flex-wrap items-center gap-2 mt-3">
                      <button
                        type="button"
                        onClick={() => handleAnalyze(doc, 'summarize')}
                        disabled={Boolean(busyDocAction)}
                        className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-xs bg-slate-200/70 dark:bg-slate-800 hover:bg-cyan-500/20 text-slate-700 dark:text-slate-200"
                      >
                        {busyDocAction === `${doc.id}:summarize` ? (
                          <Loader2 className="w-3 h-3 animate-spin" />
                        ) : (
                          <Sparkles className="w-3 h-3 text-cyan-400" />
                        )}
                        Summarize
                      </button>

                      <button
                        type="button"
                        onClick={() => handleAnalyze(doc, 'key_points')}
                        disabled={Boolean(busyDocAction)}
                        className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-xs bg-slate-200/70 dark:bg-slate-800 hover:bg-cyan-500/20 text-slate-700 dark:text-slate-200"
                      >
                        {busyDocAction === `${doc.id}:key_points` ? (
                          <Loader2 className="w-3 h-3 animate-spin" />
                        ) : (
                          <ListChecks className="w-3 h-3 text-blue-400" />
                        )}
                        Important Points
                      </button>

                      <button
                        type="button"
                        onClick={() => handleAnalyze(doc, 'chapter_explain')}
                        disabled={Boolean(busyDocAction)}
                        className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-xs bg-slate-200/70 dark:bg-slate-800 hover:bg-cyan-500/20 text-slate-700 dark:text-slate-200"
                      >
                        {busyDocAction === `${doc.id}:chapter_explain` ? (
                          <Loader2 className="w-3 h-3 animate-spin" />
                        ) : (
                          <BookOpen className="w-3 h-3 text-emerald-400" />
                        )}
                        Explain Chapters
                      </button>

                      <button
                        type="button"
                        onClick={() => handleAnalyze(doc, 'exam_answers')}
                        disabled={Boolean(busyDocAction)}
                        className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-xs bg-slate-200/70 dark:bg-slate-800 hover:bg-violet-500/20 text-slate-700 dark:text-slate-200"
                      >
                        {busyDocAction === `${doc.id}:exam_answers` ? (
                          <Loader2 className="w-3 h-3 animate-spin" />
                        ) : (
                          <GraduationCap className="w-3 h-3 text-violet-400" />
                        )}
                        Exam Q&A
                      </button>

                      <button
                        type="button"
                        onClick={() =>
                          setExplainDocId(explainDocId === doc.id ? '' : doc.id)
                        }
                        className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-xs bg-slate-200/70 dark:bg-slate-800 hover:bg-violet-500/20 text-slate-700 dark:text-slate-200"
                      >
                        Explain Paragraph
                      </button>
                    </div>

                    {explainDocId === doc.id && (
                      <div className="mt-3 space-y-2">
                        <textarea
                          rows={3}
                          value={paragraphInput}
                          onChange={(e) => setParagraphInput(e.target.value)}
                          placeholder="Paste a difficult paragraph from this document to get a clear explanation..."
                          className="w-full p-2.5 rounded-lg text-xs bg-white dark:bg-[#0b1120] border border-slate-300 dark:border-[#1e2943] text-slate-800 dark:text-slate-100 focus:outline-none focus:border-cyan-500"
                        />
                        <button
                          type="button"
                          disabled={!paragraphInput.trim() || Boolean(busyDocAction)}
                          onClick={() => handleAnalyze(doc, 'explain_paragraph')}
                          className="px-3 py-1.5 rounded-lg text-xs font-medium bg-violet-600 hover:bg-violet-500 text-white disabled:opacity-50"
                        >
                          {busyDocAction === `${doc.id}:explain_paragraph`
                            ? 'Explaining...'
                            : 'Explain Paragraph'}
                        </button>
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
