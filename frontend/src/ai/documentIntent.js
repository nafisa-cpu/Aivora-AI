import { isFlowchartIntent } from './imageIntent'

const DOC_CREATE_VERB_RE =
  /\b(?:create|generate|make|build|prepare|write|convert|turn|export|compile|produce|give\s+me)\b/i

const DOC_QA_EXCLUDE_RE =
  /^(?:what\s+is|what\s+are|explain|how\s+(?:do|to|can|does)|why\s+|when\s+|where\s+|who\s+|can\s+you\s+read|summarize\s+the\s+key\s+findings)\b/i

const CODE_REQUEST_EXCLUDE_RE =
  /\b(?:python\s+script|python\s+code|javascript\s+code|code\s+to\s+(?:create|generate|parse|read)|library\s+to)\b/i

const PDF_FORMAT_RE = /\b(?:pdf|portable\s+document)\b|\b\d{1,2}\s*-?\s*pages?\b/i

const PPTX_FORMAT_RE =
  /\b(?:pptx|power\s*point|ppt|slides?|presentation|slide\s+deck)\b|\b\d{1,2}\s*-?\s*slides?\b/i

const DOC_FOLLOWUP_REVISION_RE =
  /\b(?:more\s+information|more\s+detail(?:s|ed)?|expand|elaborate|make\s+(?:it|the\s+(?:pdf|ppt|pptx|presentation|slides?|document))\s+(?:more\s+)?(?:detailed|comprehensive|longer|deeper|complete)|increase\s+(?:it|the\s+(?:pdf|ppt|pptx|presentation|slides?|document))?\s*(?:to\s+\d+|pages?|slides?)|add\s+(?:real[-\s]+world\s+)?(?:examples?|more\s+(?:info|information|details?|content|sections?|chapters?|pages?|slides?)|diagrams?|tables?|exam\s+questions?|questions?|conclusion|references)|explain\s+each\s+(?:topic|chapter|section|point)\s+in\s+detail|include\s+(?:important\s+)?exam\s+questions|add\s+a?\s*conclusion)\b/i

const DOC_PREVIOUS_FORMAT_REF_RE =
  /\b(?:in\s+the\s+|to\s+the\s+|update\s+the\s+|increase\s+the\s+|expand\s+the\s+|make\s+the\s+)?(?:pdf|pptx|ppt|presentation|slides?|document)\b/i

export function detectDocumentGenerationIntent(text, options = {}) {
  const cleaned = (text || '').trim()
  if (!cleaned) {
    return {
      isDocumentRequest: false,
      isRevision: false,
      format: null,
      count: null,
      topic: '',
      followUpInstructions: null,
      previousFileId: null,
      previousContext: null,
      detailLevel: 'balanced',
      includeDiagrams: false,
      includeTables: false,
    }
  }

  const hasSourceDocuments = Boolean(options?.hasSourceDocuments)
  const previousDocument = options?.previousDocument || null

  if (
    isFlowchartIntent(cleaned) &&
    !/\b(?:pdf|pptx|ppt|powerpoint)\b/i.test(cleaned)
  ) {
    return { isDocumentRequest: false, isRevision: false, format: null, count: null, topic: cleaned }
  }

  // Follow-up revision / expansion against a previously generated PDF or PPTX in the conversation
  if (previousDocument && typeof previousDocument === 'object' && !CODE_REQUEST_EXCLUDE_RE.test(cleaned)) {
    const mentionsPrevFormat = DOC_PREVIOUS_FORMAT_REF_RE.test(cleaned)
    const wantsRevision = DOC_FOLLOWUP_REVISION_RE.test(cleaned)
    const isFreshStandaloneTopic =
      /^(?:create|generate|make|prepare)\s+(?:a\s+|an\s+)?(?:\d{1,2}\s*-?\s*(?:pages?|slides?)\s+)?(?:pdf|pptx|ppt|presentation)\s+(?:on|about|for)\b/i.test(
        cleaned
      ) && !/\b(?:same|it|this|previous)\b/i.test(cleaned)

    if (
      !isFreshStandaloneTopic &&
      (wantsRevision ||
        (mentionsPrevFormat &&
          (DOC_CREATE_VERB_RE.test(cleaned) ||
            /\b(?:want|need|add|include|put|give|increase|expand|make|detail|examples?)\b/i.test(
              cleaned
            ))))
    ) {
      let format = previousDocument.file_format || previousDocument.format || 'pdf'
      if (PPTX_FORMAT_RE.test(cleaned)) format = 'pptx'
      else if (/\b(?:pdf|pages?)\b/i.test(cleaned)) format = 'pdf'

      const countMatch = /\b(\d{1,2})\s*-?\s*(?:pages?|slides?)\b/i.exec(cleaned)
      const parsedCount = countMatch
        ? Number(countMatch[1])
        : previousDocument.page_count ||
          previousDocument.slide_count ||
          previousDocument.count ||
          null

      return {
        isDocumentRequest: true,
        isRevision: true,
        format,
        count: parsedCount && Number.isFinite(parsedCount) && parsedCount > 0 ? parsedCount : null,
        topic: previousDocument.topic || previousDocument.title || cleaned,
        followUpInstructions: cleaned,
        previousFileId: previousDocument.file_id || null,
        previousContext: previousDocument,
        detailLevel: 'detailed',
        includeDiagrams: true,
        includeTables: true,
      }
    }
  }

  if (DOC_QA_EXCLUDE_RE.test(cleaned) || CODE_REQUEST_EXCLUDE_RE.test(cleaned)) {
    return { isDocumentRequest: false, isRevision: false, format: null, count: null, topic: cleaned }
  }

  const hasCreateVerb = DOC_CREATE_VERB_RE.test(cleaned)
  const hasConvertPhrase = /\b(?:to|into)\s+(?:a\s+|an\s+)?(?:pdf|pptx|ppt|presentation|slides?|study\s+guide)\b/i.test(
    cleaned
  )

  if (!hasCreateVerb && !(hasSourceDocuments && hasConvertPhrase)) {
    return { isDocumentRequest: false, isRevision: false, format: null, count: null, topic: cleaned }
  }

  const wantsPptx = PPTX_FORMAT_RE.test(cleaned)
  const wantsPdf =
    PDF_FORMAT_RE.test(cleaned) ||
    (hasSourceDocuments && /\b(?:study\s+guide|notes\s+into\s+a\s+document)\b/i.test(cleaned)) ||
    /\bpdf\b/i.test(cleaned)

  if (!wantsPptx && !wantsPdf) {
    return { isDocumentRequest: false, isRevision: false, format: null, count: null, topic: cleaned }
  }

  let format = wantsPptx ? 'pptx' : 'pdf'
  if (wantsPptx && wantsPdf) {
    if (
      /\b(?:to|into)\s+(?:a\s+)?pdf\b/i.test(cleaned) &&
      !/\b(?:to|into)\s+(?:a\s+)?(?:ppt|pptx|slides?|presentation)\b/i.test(cleaned)
    ) {
      format = 'pdf'
    } else if (
      /^(?:create|generate|make|prepare)\s+(?:a\s+|an\s+)?(?:\d+\s*-?\s*pages?\s+)?pdf\b/i.test(
        cleaned
      )
    ) {
      format = 'pdf'
    } else {
      format = 'pptx'
    }
  }

  const countMatch = /\b(\d{1,2})\s*-?\s*(?:pages?|slides?)\b/i.exec(cleaned)
  const parsedCount = countMatch ? Number(countMatch[1]) : null
  const detailLevel = /\b(?:detailed|comprehensive|in-depth|exhaustive|notes|report|study\s+guide)\b/i.test(
    cleaned
  )
    ? 'detailed'
    : /\b(?:concise|short|brief|quick)\b/i.test(cleaned)
    ? 'concise'
    : 'balanced'

  return {
    isDocumentRequest: true,
    isRevision: false,
    format,
    count: parsedCount && Number.isFinite(parsedCount) && parsedCount > 0 ? parsedCount : null,
    topic: cleaned,
    followUpInstructions: null,
    previousFileId: null,
    previousContext: null,
    detailLevel,
    includeDiagrams:
      /\b(?:diagram|diagrams|chart|charts|architecture|flow|visual|illustration|images?)\b/i.test(
        cleaned
      ) ||
      detailLevel === 'detailed' ||
      format === 'pptx',
    includeTables:
      /\b(?:table|tables|comparison|compare|summary|schedule)\b/i.test(cleaned) ||
      detailLevel === 'detailed' ||
      format === 'pdf',
  }
}
