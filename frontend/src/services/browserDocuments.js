import * as pdfjsLib from 'pdfjs-dist/legacy/build/pdf.mjs'
import pdfWorkerUrl from 'pdfjs-dist/legacy/build/pdf.worker.min.mjs?url'
import mammoth from 'mammoth'
import JSZip from 'jszip'

if (typeof window !== 'undefined' && pdfjsLib?.GlobalWorkerOptions) {
  pdfjsLib.GlobalWorkerOptions.workerSrc = pdfWorkerUrl
}

const MAX_FILE_BYTES = 20 * 1024 * 1024 // 20 MB
const ALLOWED_EXTS = ['pdf', 'docx', 'txt', 'pptx']

const STOPWORDS = new Set([
  'a', 'an', 'the', 'and', 'or', 'but', 'in', 'on', 'at', 'to', 'for', 'of',
  'with', 'by', 'from', 'is', 'are', 'was', 'were', 'be', 'been', 'being',
  'have', 'has', 'had', 'do', 'does', 'did', 'this', 'that', 'these', 'those',
  'it', 'its', 'as', 'into', 'about', 'what', 'which', 'who', 'whom', 'when',
  'where', 'why', 'how', 'can', 'could', 'should', 'would', 'will', 'may',
])

export function getFileExtension(filename = '') {
  const parts = filename.toLowerCase().split('.')
  return parts.length > 1 ? parts.pop() : ''
}

export function validateDocumentBytes(filename, uint8) {
  const ext = getFileExtension(filename)
  if (!ALLOWED_EXTS.includes(ext)) {
    throw new Error(`Unsupported file type '.${ext}'. Allowed types: PDF, DOCX, TXT, PPTX.`)
  }
  if (!uint8 || uint8.length === 0) {
    throw new Error('Uploaded document is empty.')
  }
  if (uint8.length > MAX_FILE_BYTES) {
    throw new Error('File exceeds the 20 MB browser processing limit.')
  }
  if (ext === 'pdf') {
    const head = String.fromCharCode(...uint8.slice(0, 5))
    if (!head.startsWith('%PDF-')) {
      throw new Error('Invalid PDF file header.')
    }
  }
  if (ext === 'docx') {
    if (uint8[0] !== 0x50 || uint8[1] !== 0x4b) {
      throw new Error('Invalid DOCX archive header.')
    }
  }
  if (ext === 'pptx') {
    if (uint8[0] !== 0x50 || uint8[1] !== 0x4b) {
      throw new Error('Invalid PPTX archive header.')
    }
  }
  return ext
}

export async function extractPagesFromBuffer(filename, arrayBuffer, { disableWorker = false } = {}) {
  const uint8 = new Uint8Array(arrayBuffer)
  const fileType = validateDocumentBytes(filename, uint8)

  if (fileType === 'pdf') {
    if (disableWorker && typeof globalThis !== 'undefined' && !globalThis.pdfjsWorker) {
      globalThis.pdfjsWorker = await import('pdfjs-dist/legacy/build/pdf.worker.mjs')
    }
    const loadingTask = pdfjsLib.getDocument({
      data: uint8,
      disableWorker,
      useSystemFonts: true,
    })
    const pdf = await loadingTask.promise
    const pages = []
    for (let pageNum = 1; pageNum <= pdf.numPages; pageNum++) {
      const page = await pdf.getPage(pageNum)
      const content = await page.getTextContent()
      const pageText = content.items
        .map((item) => ('str' in item ? item.str : ''))
        .join(' ')
        .replace(/\s+/g, ' ')
        .trim()
      if (pageText) {
        pages.push({ page_number: pageNum, text: pageText })
      }
    }
    return {
      file_type: 'pdf',
      page_count: pdf.numPages,
      pages,
    }
  }

  if (fileType === 'docx') {
    const result = await mammoth.extractRawText({ arrayBuffer })
    const text = (result?.value || '').trim()
    return {
      file_type: 'docx',
      page_count: 0,
      pages: text ? [{ page_number: null, text }] : [],
    }
  }

  if (fileType === 'pptx') {
    const zip = await JSZip.loadAsync(arrayBuffer)
    const slideEntries = Object.keys(zip.files)
      .filter((name) => /^ppt\/slides\/slide\d+\.xml$/i.test(name))
      .sort((a, b) => {
        const na = Number((/\d+/.exec(a) || [0])[0])
        const nb = Number((/\d+/.exec(b) || [0])[0])
        return na - nb
      })
    const pages = []
    for (let i = 0; i < slideEntries.length; i++) {
      const xmlText = await zip.files[slideEntries[i]].async('string')
      const cleanTxt = xmlText
        .replace(/<a:br\s*\/>/gi, ' ')
        .replace(/<\/a:p>/gi, '\n')
        .replace(/<[^>]+>/g, ' ')
        .replace(/\s+/g, ' ')
        .trim()
      if (cleanTxt) {
        pages.push({ page_number: i + 1, text: cleanTxt })
      }
    }
    return {
      file_type: 'pptx',
      page_count: slideEntries.length,
      pages,
    }
  }

  const text = new TextDecoder('utf-8', { fatal: false }).decode(uint8).trim()
  return {
    file_type: 'txt',
    page_count: 0,
    pages: text ? [{ page_number: null, text }] : [],
  }
}

export function chunkExtractedPages(pages, chunkSize = 850, overlap = 150) {
  const chunks = []
  let idx = 0
  for (const page of pages) {
    const cleaned = (page.text || '').replace(/\s+/g, ' ').trim()
    if (!cleaned) continue
    let start = 0
    while (start < cleaned.length) {
      const end = Math.min(cleaned.length, start + chunkSize)
      const piece = cleaned.slice(start, end).trim()
      if (piece) {
        chunks.push({
          chunk_index: idx,
          page_number: page.page_number ?? null,
          content: piece,
        })
        idx += 1
      }
      if (end >= cleaned.length) break
      start = Math.max(start + 1, end - overlap)
    }
  }
  return chunks
}

export function tokenizeForSearch(text) {
  return (text || '')
    .toLowerCase()
    .replace(/[^\p{L}\p{N}\s_-]/gu, ' ')
    .split(/\s+/)
    .filter((tok) => tok.length > 1 && !STOPWORDS.has(tok))
}

/**
 * Lightweight browser-native BM25 + exact-term retrieval (zero external APIs).
 */
export function retrieveRelevantChunks(query, chunks, docMap, topK = 5) {
  if (!chunks || chunks.length === 0) return []
  const queryTokens = tokenizeForSearch(query)
  if (queryTokens.length === 0) {
    return chunks.slice(0, topK).map((c) => ({
      document_id: c.document_id,
      filename: docMap[c.document_id] || 'document',
      page_number: c.page_number,
      chunk_index: c.chunk_index,
      content: c.content,
      score: 0.1,
    }))
  }

  const N = chunks.length
  const tokenizedDocs = chunks.map((c) => tokenizeForSearch(c.content))
  const avgLen =
    tokenizedDocs.reduce((acc, toks) => acc + toks.length, 0) / Math.max(1, N)

  // Document frequency per unique query term
  const uniqueQueryTerms = Array.from(new Set(queryTokens))
  const df = {}
  for (const term of uniqueQueryTerms) {
    df[term] = tokenizedDocs.reduce(
      (count, toks) => (toks.includes(term) ? count + 1 : count),
      0
    )
  }

  const k1 = 1.5
  const b = 0.75
  const loweredQuery = (query || '').toLowerCase().trim()

  const scored = chunks.map((chunk, i) => {
    const toks = tokenizedDocs[i]
    const dl = toks.length || 1
    const tfMap = {}
    for (const t of toks) {
      tfMap[t] = (tfMap[t] || 0) + 1
    }

    let bm25 = 0
    for (const term of uniqueQueryTerms) {
      const tf = tfMap[term] || 0
      if (tf === 0) continue
      const idf = Math.log(1 + (N - df[term] + 0.5) / (df[term] + 0.5))
      const denom = tf + k1 * (1 - b + b * (dl / Math.max(1, avgLen)))
      bm25 += idf * ((tf * (k1 + 1)) / denom)
    }

    // Small boost when exact multi-word phrase appears
    const contentLower = (chunk.content || '').toLowerCase()
    if (loweredQuery.length >= 6 && contentLower.includes(loweredQuery)) {
      bm25 += 2.0
    }

    return {
      document_id: chunk.document_id,
      filename: docMap[chunk.document_id] || 'document',
      page_number: chunk.page_number,
      chunk_index: chunk.chunk_index,
      content: chunk.content,
      score: Number(bm25.toFixed(4)),
    }
  })

  scored.sort((a, bScore) => bScore.score - a.score)
  const positive = scored.filter((item) => item.score > 0)
  const isDocWide =
    /\b(?:summar(?:y|ize|ise)|overview|key\s*points?|takeaways?|chapters?|all\s+sections?|document|uploaded|file|pdf|docx|report|notes?|exam)\b/i.test(
      query || ''
    )
  if (positive.length > 0) {
    return positive.slice(0, topK)
  }
  return isDocWide ? scored.slice(0, topK) : []
}

export function buildDocumentAnalysisPrompt({ mode, filename, extraText = '' }) {
  switch (mode) {
    case 'summarize':
      return `Provide a structured, accurate summary of '${filename}', citing page numbers where available. Do not invent facts missing from the text.`
    case 'key_points':
      return `Extract the important bullet points and key takeaways from '${filename}', citing page numbers where available.`
    case 'chapter_explain':
      return `Explain the chapters, sections, and core concepts covered in '${filename}' clearly and step by step, citing page numbers.`
    case 'exam_answers':
      return `Generate 5 high-value exam-style questions and detailed model answers based strictly on '${filename}', citing page numbers for each answer.`
    case 'explain_paragraph':
      return `Explain this passage from '${filename}' in clear, plain language using only facts present in the document:\n\n${extraText.trim()}`
    case 'compare':
      return `Compare and contrast the selected documents (${filename}): highlight similarities, differences, and cite filenames and page numbers.`
    default:
      return `Analyze '${filename}' and cite page numbers.`
  }
}
