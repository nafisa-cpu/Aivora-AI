import 'fake-indexeddb/auto'
import { beforeEach, describe, expect, it } from 'vitest'
import {
  browserDb,
  containsSensitivePii,
  resetBrowserDbHandle,
} from '../services/browserDb'
import {
  buildDocumentAnalysisPrompt,
  chunkExtractedPages,
  extractPagesFromBuffer,
  retrieveRelevantChunks,
  validateDocumentBytes,
} from '../services/browserDocuments'
import { detectDocumentGenerationIntent } from '../ai/documentIntent'
import { detectImageGenerationIntent } from '../ai/imageIntent'
import { useVoice, selectSupportedAudioMimeType } from '../hooks/useVoice'
import React, { act } from 'react'
import { createRoot } from 'react-dom/client'
import { vi } from 'vitest'
import mermaid from 'mermaid'
import { ChatArea } from '../components/ChatArea'
import { MarkdownRenderer, sanitizeMarkdownForChat } from '../components/MarkdownRenderer'

/**
 * Construct a minimal valid multi-page PDF in pure bytes so pdfjs-dist parses real PDF pages.
 */
function buildMinimalPdfBytes(pageTexts) {
  const objects = []
  const pageIds = []

  objects.push('1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n')
  objects.push('')
  objects.push(
    '3 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n'
  )

  let nextId = 4
  for (const text of pageTexts) {
    const contentId = nextId++
    const pageId = nextId++
    const escaped = text.replace(/\\/g, '\\\\').replace(/\(/g, '\\(').replace(/\)/g, '\\)')
    const stream = `BT /F1 12 Tf 72 720 Td (${escaped}) Tj ET`
    objects.push(
      `${contentId} 0 obj\n<< /Length ${stream.length} >>\nstream\n${stream}\nendstream\nendobj\n`
    )
    objects.push(
      `${pageId} 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> /Contents ${contentId} 0 R >>\nendobj\n`
    )
    pageIds.push(`${pageId} 0 R`)
  }

  objects[1] = `2 0 obj\n<< /Type /Pages /Kids [${pageIds.join(' ')}] /Count ${pageIds.length} >>\nendobj\n`

  let pdf = '%PDF-1.4\n'
  const offsets = [0]
  for (const obj of objects) {
    offsets.push(pdf.length)
    pdf += obj
  }
  const xrefPos = pdf.length
  pdf += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n`
  for (let i = 1; i < offsets.length; i++) {
    pdf += `${String(offsets[i]).padStart(10, '0')} 00000 n \n`
  }
  pdf += `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${xrefPos}\n%%EOF\n`
  return new TextEncoder().encode(pdf).buffer
}

describe('AIVORA Gemini Frontend Persistence, RAG & Image Intent', () => {
  beforeEach(async () => {
    resetBrowserDbHandle()
    await browserDb.clearAllConversations()
    await browserDb.clearAllDocuments()
    const mems = await browserDb.listMemories()
    for (const m of mems) {
      await browserDb.deleteMemory(m.id)
    }
  })

  it('persists conversations, messages, edits, and deletions in IndexedDB', async () => {
    const conv = await browserDb.createConversation({ title: 'Gemini Study' })
    const m1 = await browserDb.addMessage({
      conversation_id: conv.id,
      role: 'user',
      content: 'First question',
    })
    const m2 = await browserDb.addMessage({
      conversation_id: conv.id,
      role: 'assistant',
      content: 'First answer',
    })
    const m3 = await browserDb.addMessage({
      conversation_id: conv.id,
      role: 'user',
      content: 'Follow-up question',
    })

    let loaded = await browserDb.getConversation(conv.id)
    expect(loaded.messages.map((m) => m.id)).toEqual([m1.id, m2.id, m3.id])

    await browserDb.updateMessage(m1.id, { content: 'Edited question' })
    await browserDb.deleteMessagesAfter(conv.id, m1.id)
    loaded = await browserDb.getConversation(conv.id)
    expect(loaded.messages.length).toBe(1)
    expect(loaded.messages[0].content).toBe('Edited question')

    await browserDb.updateConversation(conv.id, { is_saved: true })
    const savedList = await browserDb.listConversations({ savedOnly: true, search: 'Study' })
    expect(savedList.total).toBe(1)

    await browserDb.deleteConversation(conv.id)
    expect(await browserDb.getConversation(conv.id)).toBeNull()
  })

  it('extracts multi-page PDF, preserves page numbers, indexes in IndexedDB, and retrieves citations', async () => {
    const pdfBuf = buildMinimalPdfBytes([
      'Chapter 1 introduces photosynthesis and chlorophyll absorption in plants.',
      'Chapter 2 covers cellular respiration, glycolysis, and ATP synthesis.',
    ])

    const extracted = await extractPagesFromBuffer('biology.pdf', pdfBuf, {
      disableWorker: true,
    })
    expect(extracted.file_type).toBe('pdf')
    expect(extracted.page_count).toBe(2)
    expect(extracted.pages[0].page_number).toBe(1)
    expect(extracted.pages[1].page_number).toBe(2)

    const chunks = chunkExtractedPages(extracted.pages)
    const savedDoc = await browserDb.saveDocumentWithChunks(
      {
        filename: 'biology.pdf',
        file_type: extracted.file_type,
        file_size: pdfBuf.byteLength,
        page_count: extracted.page_count,
      },
      chunks
    )

    const dbChunks = await browserDb.getChunksForDocuments([savedDoc.id])
    const hits = retrieveRelevantChunks(
      'How does ATP synthesis work in cellular respiration?',
      dbChunks,
      { [savedDoc.id]: 'biology.pdf' },
      3
    )

    expect(hits.length).toBeGreaterThan(0)
    expect(hits[0].filename).toBe('biology.pdf')
    expect(hits[0].page_number).toBe(2)
    expect(hits[0].content).toContain('ATP synthesis')

    // Unrelated query returns empty chunks rather than injecting off-topic document excerpts
    const unrelated = retrieveRelevantChunks(
      'Create a flowchart for login authentication.',
      dbChunks,
      { [savedDoc.id]: 'biology.pdf' },
      3
    )
    expect(unrelated).toEqual([])
  })

  it('validates document headers and rejects spoofed PDF/DOCX/EXE files', () => {
    expect(() =>
      validateDocumentBytes('malware.exe', new Uint8Array([1, 2, 3]))
    ).toThrow(/Unsupported file type/)
    expect(() =>
      validateDocumentBytes('fake.pdf', new TextEncoder().encode('not-a-pdf'))
    ).toThrow(/Invalid PDF/)
    expect(() =>
      validateDocumentBytes('fake.docx', new TextEncoder().encode('not-zip'))
    ).toThrow(/Invalid DOCX/)
  })

  it('protects memories from automatic PII storage and builds document prompts', async () => {
    expect(containsSensitivePii('sk-1234567890abcdef123456')).toBe(true)
    await expect(
      browserDb.createMemory({
        category: 'fact',
        content: 'password=supersecret',
        source: 'auto',
      })
    ).rejects.toThrow()

    const saved = await browserDb.createMemory({
      category: 'preference',
      content: 'Prefer concise TypeScript examples.',
    })
    expect(saved.id).toBeGreaterThan(0)
    expect(buildDocumentAnalysisPrompt({ mode: 'exam_answers', filename: 'notes.pdf' })).toContain(
      'exam-style'
    )
  })

  it('detects natural image generation prompts accurately without false positives and persists generated image metadata', async () => {
    expect(
      detectImageGenerationIntent('Create an image of a futuristic city.').isImageRequest
    ).toBe(true)
    expect(
      detectImageGenerationIntent('Generate a realistic picture of a golden retriever.').isImageRequest
    ).toBe(true)
    expect(
      detectImageGenerationIntent('Create a professional logo for AIVORA.').isImageRequest
    ).toBe(true)
    expect(
      detectImageGenerationIntent('Generate a beautiful sunset over the mountains.').isImageRequest
    ).toBe(true)
    expect(
      detectImageGenerationIntent('Create an anime-style character.').isImageRequest
    ).toBe(true)
    expect(
      detectImageGenerationIntent('Generate a realistic image of a futuristic city at sunset.').isImageRequest
    ).toBe(true)
    expect(
      detectImageGenerationIntent('Draw a realistic mountain landscape.').isImageRequest
    ).toBe(true)
    expect(
      detectImageGenerationIntent('Can you draw a realistic mountain landscape?').isImageRequest
    ).toBe(true)
    expect(
      detectImageGenerationIntent('Hey Aivora, draw a robot').isImageRequest
    ).toBe(true)
    expect(
      detectImageGenerationIntent('Generate a logo for my business.').isImageRequest
    ).toBe(true)
    expect(
      detectImageGenerationIntent('i want a cat picture').isImageRequest
    ).toBe(true)
    expect(
      detectImageGenerationIntent('Generate a realistic futuristic city.').isImageRequest
    ).toBe(true)
    expect(
      detectImageGenerationIntent('i need a dog photo').isImageRequest
    ).toBe(true)
    expect(
      detectImageGenerationIntent('can i get a cute cat image').isImageRequest
    ).toBe(true)
    expect(
      detectImageGenerationIntent('i want sepn image').isImageRequest
    ).toBe(true)
    expect(
      detectImageGenerationIntent('Create a pictre of a flowr gardan').isImageRequest
    ).toBe(true)
    expect(
      detectImageGenerationIntent('Generate an ultra-realistic, cinematic, glowing neon city image').isImageRequest
    ).toBe(true)
    expect(
      detectImageGenerationIntent('Show me an image of a futuristic spacecraft.').isImageRequest
    ).toBe(true)
    expect(detectImageGenerationIntent('Draw a cat').isImageRequest).toBe(true)
    expect(detectImageGenerationIntent('Make me a logo for a coffee shop').isImageRequest).toBe(true)

    // Flowchart requests MUST route to visual Mermaid chat (never raster image generation)
    for (const flowPrompt of [
      'Create a flowchart for login authentication.',
      'Draw a flowchart for checking whether a number is even or odd.',
      'Create a flowchart for an online shopping process.',
      'Show the flowchart for a machine learning model training process.',
    ]) {
      const intent = detectImageGenerationIntent(flowPrompt)
      expect(intent.isImageRequest).toBe(false)
      expect(intent.isFlowchart).toBe(true)
    }
    expect(detectImageGenerationIntent('/imagine neon cyber cat').prompt).toBe('neon cyber cat')
    expect(detectImageGenerationIntent('a calm mountain lake', true).isImageRequest).toBe(true)

    expect(
      detectImageGenerationIntent('Explain how to generate an image in Python').isImageRequest
    ).toBe(false)
    expect(
      detectImageGenerationIntent('How do I create a transparent PNG image in CSS?').isImageRequest
    ).toBe(false)
    expect(detectImageGenerationIntent('What is in this image?').isImageRequest).toBe(false)
    expect(
      detectImageGenerationIntent('Does this document mention an image format?').isImageRequest
    ).toBe(false)
    expect(
      detectImageGenerationIntent('Create a summary of this image', false, {
        hasAttachedImage: true,
      }).isImageRequest
    ).toBe(false)
    expect(
      detectImageGenerationIntent('Write Python code to draw a chart').isImageRequest
    ).toBe(false)
    expect(
      detectImageGenerationIntent('Create a Python script to resize files').isImageRequest
    ).toBe(false)

    // Image Editing intent checks (uploaded & follow-up references vs vision Q&A vs new generation)
    const editPrompts = [
      'Put a baby cat next to the other cat.',
      'Add a baby cat next to this cat.',
      'Change the background.',
      'Remove an object.',
      'Change the clothes.',
      'Make this image look realistic.',
      'Add flowers to this photograph.',
      'Change the colour of this object.',
      'Put two people together in one scene.',
    ]
    for (const ep of editPrompts) {
      const r = detectImageGenerationIntent(ep, false, { hasAttachedImage: true })
      expect(r.isImageEdit).toBe(true)
      expect(r.isImageRequest).toBe(false)
    }

    // Vision analysis questions remain separate from editing
    for (const vq of [
      'What breed is this cat?',
      'Describe this image in detail.',
      'Extract visible text from this photo.',
    ]) {
      const r = detectImageGenerationIntent(vq, false, { hasAttachedImage: true })
      expect(r.isImageEdit).toBe(false)
      expect(r.isImageRequest).toBe(false)
    }

    // Follow-up edit on conversation image routes to edit, while brand new prompt generates new image
    const followUp = detectImageGenerationIntent('Add flowers to this photograph.', false, {
      hasEditableHistoryImage: true,
    })
    expect(followUp.isImageEdit).toBe(true)
    const freshGen = detectImageGenerationIntent('Generate a futuristic city.', false, {
      hasEditableHistoryImage: true,
    })
    expect(freshGen.isImageEdit).toBe(false)
    expect(freshGen.isImageRequest).toBe(true)

    // PDF & PPTX Document Generation intent detection
    const p25 = detectDocumentGenerationIntent('Create a PDF with 25 pages on SEPM notes.')
    expect(p25.isDocumentRequest).toBe(true)
    expect(p25.format).toBe('pdf')
    expect(p25.count).toBe(25)

    const p12 = detectDocumentGenerationIntent('Create a 12-slide PPT on Machine Learning.')
    expect(p12.isDocumentRequest).toBe(true)
    expect(p12.format).toBe('pptx')
    expect(p12.count).toBe(12)

    const convPdf = detectDocumentGenerationIntent('Convert this DOCX to PDF.')
    expect(convPdf.isDocumentRequest).toBe(true)
    expect(convPdf.format).toBe('pdf')

    const convPpt = detectDocumentGenerationIntent('Create PPT slides from this PDF.')
    expect(convPpt.isDocumentRequest).toBe(true)
    expect(convPpt.format).toBe('pptx')

    const studyGuide = detectDocumentGenerationIntent('Turn these notes into a detailed study guide.', {
      hasSourceDocuments: true,
    })
    expect(studyGuide.isDocumentRequest).toBe(true)
    expect(studyGuide.format).toBe('pdf')

    expect(detectDocumentGenerationIntent('Create a flowchart for login authentication.').isDocumentRequest).toBe(false)
    expect(detectDocumentGenerationIntent('Summarize the key findings from my uploaded documents and list page citations.').isDocumentRequest).toBe(false)
    expect(detectDocumentGenerationIntent('Write Python code to create a PDF.').isDocumentRequest).toBe(false)

    // Follow-up PDF expansion intents preserve topic, previousFileId, and override page count when asked
    const prevPdf = {
      file_id: 42,
      file_format: 'pdf',
      title: 'SEPM Study Notes',
      topic: 'Create a 15-page PDF on Software Engineering and Project Management.',
      page_count: 15,
    }
    const moreInfo = detectDocumentGenerationIntent('I want more information in the PDF.', {
      previousDocument: prevPdf,
    })
    expect(moreInfo.isDocumentRequest).toBe(true)
    expect(moreInfo.isRevision).toBe(true)
    expect(moreInfo.previousFileId).toBe(42)
    expect(moreInfo.count).toBe(15)
    expect(moreInfo.topic).toContain('Software Engineering and Project Management')

    const addExamples = detectDocumentGenerationIntent('Add real-world examples to every topic.', {
      previousDocument: prevPdf,
    })
    expect(addExamples.isDocumentRequest).toBe(true)
    expect(addExamples.isRevision).toBe(true)

    const grow25 = detectDocumentGenerationIntent('Increase the PDF to 25 pages.', {
      previousDocument: prevPdf,
    })
    expect(grow25.isDocumentRequest).toBe(true)
    expect(grow25.isRevision).toBe(true)
    expect(grow25.count).toBe(25)

    const newTopic = detectDocumentGenerationIntent('Create a 5-page PDF on Rust.', {
      previousDocument: prevPdf,
    })
    expect(newTopic.isDocumentRequest).toBe(true)
    expect(newTopic.isRevision).toBe(false)
    expect(newTopic.count).toBe(5)

    const conv = await browserDb.createConversation({ title: 'Cloudflare Image Test' })
    const saved = await browserDb.addMessage({
      conversation_id: conv.id,
      role: 'assistant',
      content: 'Generated with @cf/black-forest-labs/flux-1-schnell',
      metadata: {
        generated_image_url: 'data:image/jpeg;base64,/9j/4AAQ',
        image_model: '@cf/black-forest-labs/flux-1-schnell',
        image_mime_type: 'image/jpeg',
        image_prompt: 'futuristic city at night',
      },
    })
    const loaded = await browserDb.getConversation(conv.id)
    expect(loaded.messages[0].id).toBe(saved.id)
    expect(loaded.messages[0].metadata.image_model).toBe('@cf/black-forest-labs/flux-1-schnell')
  })

  it('strips raw SVG markup from chat text and renders ChatArea error and action icons without literal svgsvgsvg text', async () => {
    globalThis.IS_REACT_ACT_ENVIRONMENT = true
    Element.prototype.scrollIntoView = () => {}

    // Sanitizer removes inline SVG outside code fences while keeping fenced code intact
    expect(sanitizeMarkdownForChat('Hello <svg><circle cx="5" cy="5" r="4"/></svg> world')).toBe(
      'Hello  world'
    )
    expect(sanitizeMarkdownForChat('```xml\n<svg><circle/></svg>\n```')).toContain('<svg>')

    const container = document.createElement('div')
    document.body.appendChild(container)
    const root = createRoot(container)

    const fakeVoice = {
      isListening: false,
      isSpeaking: false,
      speakingMessageId: null,
      voiceError: '',
      voices: [],
      startListening: () => {},
      stopListening: () => {},
      speak: () => {},
    }

    await act(async () => {
      root.render(
        React.createElement(ChatArea, {
          conversation: { id: 1, title: 'SVG Check' },
          messages: [
            { id: 1, role: 'user', content: 'Hello', metadata: {} },
            {
              id: 2,
              role: 'assistant',
              content: 'Google Gemini API temporarily unavailable (HTTP 503 on gemini-3.5-flash-lite).',
              error: true,
              metadata: {},
            },
            {
              id: 3,
              role: 'assistant',
              content: 'Clean text <svg><path d="M0 0"/></svg> here.',
              metadata: {},
            },
          ],
          streaming: false,
          geminiStatus: { state: 'connected', message: 'Connected', models: [] },
          selectedGeminiModel: 'gemini-3.5-flash-lite',
          selectedDocIds: [],
          documents: [],
          language: 'auto',
          voice: fakeVoice,
        })
      )
    })

    const visibleText = container.textContent || ''
    expect(visibleText).toContain('Google Gemini API temporarily unavailable')
    expect(visibleText).toContain('Clean text  here.')
    expect(visibleText.toLowerCase()).not.toContain('svgsvgsvg')
    expect(visibleText.toLowerCase()).not.toContain('<svg')

    expect(container.querySelector('button[aria-label="Copy message"]')).toBeTruthy()
    expect(container.querySelector('button[aria-label="Read response aloud"]')).toBeTruthy()
    expect(container.querySelector('button[aria-label="Regenerate response"]')).toBeTruthy()
    expect(container.querySelector('button[aria-label="Retry failed request"]')).toBeTruthy()
    expect(container.querySelector('button[aria-label="Delete message"]')).toBeTruthy()

    // Generated PDF/PPTX file card renders cleanly in ChatArea
    await act(async () => {
      root.render(
        React.createElement(ChatArea, {
          conversation: { id: 2, title: 'File Gen Card' },
          messages: [
            { id: 1, role: 'user', content: 'Create a 12-slide PPT on Machine Learning.', metadata: {} },
            {
              id: 2,
              role: 'assistant',
              content: 'Generated machine-learning.pptx (12 slides).',
              metadata: {
                generated_file: {
                  file_id: 99,
                  filename: 'machine-learning.pptx',
                  file_format: 'pptx',
                  file_size: 102400,
                  slide_count: 12,
                },
              },
            },
          ],
          streaming: false,
          geminiStatus: { state: 'connected', message: 'Connected', models: [] },
          selectedGeminiModel: 'gemini-3.1-flash-lite',
          selectedDocIds: [],
          documents: [],
          language: 'auto',
          voice: fakeVoice,
        })
      )
    })
    expect(container.querySelector('[data-testid="generated-file-card"]')).toBeTruthy()
    expect(container.textContent).toContain('machine-learning.pptx')
    expect(container.textContent).toContain('12 slides')
    expect(container.querySelector('button[aria-label="Download PPTX"]')).toBeTruthy()

    await act(async () => {
      root.unmount()
    })
    container.remove()
  })

  it('renders Mermaid flowcharts visually in MarkdownRenderer, handles syntax errors gracefully, and keeps code blocks intact', async () => {
    globalThis.IS_REACT_ACT_ENVIRONMENT = true
    const parseSpy = vi.spyOn(mermaid, 'parse').mockImplementation(async (src) => {
      if (src.includes('INVALID SYNTAX')) throw new Error('Parse error on line 2')
      return true
    })
    const renderSpy = vi.spyOn(mermaid, 'render').mockResolvedValue({
      svg: '<svg data-testid="mermaid-svg"><g><text>Login Flow</text></g></svg>',
    })

    const container = document.createElement('div')
    document.body.appendChild(container)
    const root = createRoot(container)

    const md = [
      'Here is your login authentication flowchart:',
      '',
      '```mermaid',
      'flowchart TD',
      '    A([Start]) --> B[Enter Credentials]',
      '    B --> C{Valid?}',
      '    C -->|Yes| D[Dashboard]',
      '    C -->|No| B',
      '```',
      '',
      'And a normal Python snippet:',
      '',
      '```python',
      'print("hello")',
      '```',
    ].join('\n')

    await act(async () => {
      root.render(React.createElement(MarkdownRenderer, { content: md, isStreaming: false }))
    })
    // Wait a tick for async mermaid.parse/render effect
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20))
    })

    expect(container.querySelector('[data-testid="mermaid-svg"]')).toBeTruthy()
    expect(container.querySelector('button[aria-label="Zoom in flowchart"]')).toBeTruthy()
    expect(container.querySelector('button[aria-label="Download Flowchart SVG"]')).toBeTruthy()
    expect(container.textContent).toContain('python')
    expect(container.textContent).toContain('print("hello")')

    // Invalid Mermaid block renders clear fallback error state without crashing
    await act(async () => {
      root.render(
        React.createElement(MarkdownRenderer, {
          content: '```mermaid\nINVALID SYNTAX HERE\n```',
          isStreaming: false,
        })
      )
    })
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20))
    })

    expect(container.textContent).toContain('Unable to render flowchart diagram cleanly.')
    expect(container.textContent).toContain('Parse error on line 2')

    parseSpy.mockRestore()
    renderSpy.mockRestore()
    await act(async () => {
      root.unmount()
    })
    container.remove()
  })

  it('supports MediaRecorder voice recording lifecycle, permissions, empty recording, upload errors, cleanup, and image download', async () => {
    globalThis.IS_REACT_ACT_ENVIRONMENT = true
    Element.prototype.scrollIntoView = () => {}

    const stoppedTracks = []
    const instances = []

    class FakeMediaRecorder {
      static isTypeSupported(mime) {
        return mime === 'audio/webm;codecs=opus' || mime === 'audio/webm'
      }
      constructor(stream, opts = {}) {
        this.stream = stream
        this.mimeType = opts.mimeType || 'audio/webm'
        this.state = 'inactive'
        this.ondataavailable = null
        this.onstop = null
        this.onerror = null
        instances.push(this)
      }
      start() {
        this.state = 'recording'
      }
      emitChunk(size = 128) {
        this.ondataavailable?.({ data: new Blob([new Uint8Array(size)], { type: this.mimeType }) })
      }
      stop() {
        this.state = 'inactive'
        this.onstop?.()
      }
    }

    const origMediaDevices = navigator.mediaDevices
    const origMediaRecorder = window.MediaRecorder
    const origCreateObjectURL = URL.createObjectURL
    const origRevokeObjectURL = URL.revokeObjectURL
    const origFetch = globalThis.fetch

    try {
      window.MediaRecorder = FakeMediaRecorder
      expect(selectSupportedAudioMimeType(FakeMediaRecorder)).toBe('audio/webm;codecs=opus')

      // 1. Permission denied test
      Object.defineProperty(navigator, 'mediaDevices', {
        configurable: true,
        value: {
          getUserMedia: vi.fn().mockRejectedValue(Object.assign(new Error('Denied'), { name: 'NotAllowedError' })),
        },
      })

      let hookState = null
      function VoiceHarness({ onTranscribe }) {
        hookState = useVoice({ language: 'en-US', onTranscribeAudio: onTranscribe })
        return React.createElement(ChatArea, {
          conversation: { id: 1, title: 'Voice & Image Test' },
          messages: [
            {
              id: 42,
              role: 'assistant',
              content: 'Generated image',
              metadata: {
                generated_image_url: 'data:image/jpeg;base64,/9j/4AAQ',
                image_model: '@cf/black-forest-labs/flux-1-schnell',
                image_mime_type: 'image/jpeg',
                image_prompt: 'futuristic city',
              },
            },
          ],
          streaming: false,
          geminiStatus: { state: 'connected', message: 'Connected', models: [] },
          selectedGeminiModel: 'gemini-3.1-flash-lite',
          selectedDocIds: [],
          documents: [],
          language: 'auto',
          voice: hookState,
        })
      }

      const container = document.createElement('div')
      document.body.appendChild(container)
      const root = createRoot(container)
      const transcribeSpy = vi.fn().mockResolvedValue('Explain artificial intelligence simply.')

      await act(async () => {
        root.render(React.createElement(VoiceHarness, { onTranscribe: transcribeSpy }))
      })

      // Test Image Download Button triggers programmatic Blob download cleanly
      URL.createObjectURL = vi.fn(() => 'blob:mock-image-url')
      URL.revokeObjectURL = vi.fn()
      globalThis.fetch = vi.fn().mockResolvedValue({
        blob: async () => new Blob([new Uint8Array([0xff, 0xd8, 0xff])], { type: 'image/jpeg' }),
      })
      const dlBtn = container.querySelector('button[aria-label="Download Image"]')
      expect(dlBtn).toBeTruthy()
      await act(async () => {
        dlBtn.click()
        await new Promise((r) => setTimeout(r, 10))
      })
      expect(URL.createObjectURL).toHaveBeenCalled()
      expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:mock-image-url')

      // Trigger mic click when permission denied
      const micBtn = container.querySelector('button[aria-label="Start voice recording"]')
      expect(micBtn).toBeTruthy()
      await act(async () => {
        micBtn.click()
        await new Promise((r) => setTimeout(r, 10))
      })
      expect(hookState.isListening).toBe(false)
      expect(hookState.voiceError).toMatch(/permission denied/i)

      // 2. Permission granted -> record -> stop -> clean up tracks -> transcribe -> populate input
      const fakeStream = {
        getTracks: () => [
          {
            stop: () => {
              stoppedTracks.push('stopped')
            },
          },
        ],
      }
      navigator.mediaDevices.getUserMedia = vi.fn().mockResolvedValue(fakeStream)

      await act(async () => {
        container.querySelector('button[aria-label="Start voice recording"]').click()
        await new Promise((r) => setTimeout(r, 10))
      })
      expect(hookState.isListening).toBe(true)
      expect(container.textContent).toContain('Recording 0:00')

      // Prevent duplicate simultaneous recording session
      await act(async () => {
        hookState.startListening(() => {})
      })
      expect(instances.length).toBe(1)

      instances[0].emitChunk(256)
      await act(async () => {
        container.querySelector('button[aria-label="Stop recording"]').click()
        await new Promise((r) => setTimeout(r, 20))
      })

      expect(hookState.isListening).toBe(false)
      expect(stoppedTracks.length).toBe(1)
      expect(transcribeSpy).toHaveBeenCalledTimes(1)
      expect(container.querySelector('textarea').value).toBe(
        'Explain artificial intelligence simply.'
      )

      // 3. Empty recording rejection (0 bytes) without calling upload
      await act(async () => {
        container.querySelector('button[aria-label="Start voice recording"]').click()
        await new Promise((r) => setTimeout(r, 10))
      })
      await act(async () => {
        container.querySelector('button[aria-label="Stop recording"]').click()
        await new Promise((r) => setTimeout(r, 20))
      })
      expect(hookState.voiceError).toMatch(/No audio was captured/i)
      expect(transcribeSpy).toHaveBeenCalledTimes(1)

      // 4. Transcription upload failure shows clear error & cleans up tracks
      const failingTranscribe = vi.fn().mockRejectedValue(new Error('Transcription service unavailable'))
      await act(async () => {
        root.render(React.createElement(VoiceHarness, { onTranscribe: failingTranscribe }))
      })
      await act(async () => {
        container.querySelector('button[aria-label="Start voice recording"]').click()
        await new Promise((r) => setTimeout(r, 10))
      })
      instances[instances.length - 1].emitChunk(128)
      await act(async () => {
        container.querySelector('button[aria-label="Stop recording"]').click()
        await new Promise((r) => setTimeout(r, 20))
      })
      expect(hookState.voiceError).toContain('Transcription service unavailable')

      // Duplicate Enter / rapid double-submit guard in ChatArea invokes onSendMessage strictly once
      const dedupSendSpy = vi.fn(() => new Promise((r) => setTimeout(r, 40)))
      await act(async () => {
        root.render(
          React.createElement(ChatArea, {
            conversation: { id: 3, title: 'Dedup Check' },
            messages: [],
            streaming: false,
            geminiStatus: { state: 'connected', message: 'Connected', models: [] },
            selectedGeminiModel: 'gemini-3.1-flash-lite',
            selectedDocIds: [],
            documents: [],
            language: 'auto',
            onSendMessage: dedupSendSpy,
            voice: hookState,
          })
        )
      })
      const ta = container.querySelector('textarea')
      const setter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set
      await act(async () => {
        setter.call(ta, 'I want more information in the PDF.')
        ta.dispatchEvent(new Event('input', { bubbles: true }))
      })
      await act(async () => {
        const submitBtn = container.querySelector('button[type="submit"]')
        submitBtn.click()
        submitBtn.click()
      })
      expect(dedupSendSpy).toHaveBeenCalledTimes(1)

      // Held Enter (e.repeat === true) does not trigger submissions even after prior send settles
      await act(async () => {
        await new Promise((r) => setTimeout(r, 60))
        setter.call(ta, 'Increase the PDF to 25 pages.')
        ta.dispatchEvent(new Event('input', { bubbles: true }))
      })
      await act(async () => {
        ta.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, repeat: true }))
      })
      expect(dedupSendSpy).toHaveBeenCalledTimes(1)
      await act(async () => {
        ta.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, repeat: false }))
      })
      expect(dedupSendSpy).toHaveBeenCalledTimes(2)

      await act(async () => {
        root.unmount()
      })
      container.remove()
    } finally {
      Object.defineProperty(navigator, 'mediaDevices', {
        configurable: true,
        value: origMediaDevices,
      })
      window.MediaRecorder = origMediaRecorder
      URL.createObjectURL = origCreateObjectURL
      URL.revokeObjectURL = origRevokeObjectURL
      globalThis.fetch = origFetch
    }
  })

  it('persists backend_conversation_id and generated_file IDs across IndexedDB reloads', async () => {
    const conv = await browserDb.createConversation({ title: 'SEPM Revision Flow' })
    await browserDb.updateConversation(conv.id, { backend_conversation_id: 42 })
    await browserDb.addMessage({
      conversation_id: conv.id,
      role: 'user',
      content: 'Create a 15-page PDF on SEPM notes.',
    })
    await browserDb.addMessage({
      conversation_id: conv.id,
      role: 'assistant',
      content: 'Generated sepm.pdf (15 pages).',
      metadata: {
        generated_file: {
          file_id: 77,
          conversation_id: 42,
          owner_user_id: 9,
          file_format: 'pdf',
          filename: 'sepm.pdf',
          page_count: 15,
        },
        document_context: {
          file_id: 77,
          conversation_id: 42,
          owner_user_id: 9,
          topic: 'Software Engineering and Project Management',
          page_count: 15,
        },
      },
    })

    resetBrowserDbHandle()
    const reloaded = await browserDb.getConversation(conv.id)
    expect(reloaded.conversation.backend_conversation_id).toBe(42)
    expect(reloaded.messages[1].metadata.generated_file.file_id).toBe(77)
    expect(reloaded.messages[1].metadata.generated_file.owner_user_id).toBe(9)
    expect(reloaded.messages[1].metadata.document_context.file_id).toBe(77)
  })
})
