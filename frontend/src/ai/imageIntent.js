const EXPLICIT_PREFIX_RE = /^\/(?:imagine|image|draw)\s+(.+)$/i

const CONVERSATIONAL_PREFIX_RE =
  /^(?:(?:hey|hi|hello)[\s,]+)?(?:aivora[\s,:-]+)?(?:please\s+|can\s+(?:you|i)\s+|could\s+(?:you|i)\s+|would\s+you\s+|will\s+you\s+|can\s+i\s+(?:have|get)\s+|could\s+i\s+(?:have|get)\s+|i\s+want\s+(?:you\s+to\s+|to\s+)?|i\s+need\s+(?:you\s+to\s+|to\s+)?|i(?:'d|\s+would)\s+like\s+(?:you\s+to\s+|to\s+)?|help\s+me\s+|let'?s\s+)*/i

const FLOWCHART_REQUEST_RE =
  /\b(?:flow\s*chart|flowchart|workflow\s+diagram|process\s+flow|decision\s+(?:flow|tree|diagram)|algorithm\s+flow(?:chart)?|swimlane|mermaid\s+(?:diagram|chart))\b/i

const NON_IMAGE_QUESTION_RE =
  /^(?:how\s+(?:do|to|can|does|did|should)|explain|what\s+(?:is|are|does|do|was|were)|why\s+|when\s+|where\s+|who\s+|define|does\s+this|is\s+this|is\s+there|are\s+there|tell\s+me\s+about|write\s+(?:a\s+|an\s+|the\s+)?(?:python|js|javascript|typescript|java|c\b|c\+\+|go|rust|sql|html|css|bash|powershell|code|script|function|class|program|query|regex|test|essay|story|poem|report)|debug|refactor|summarize|compare|analyze|analyse|describe|extract|translate|list)\b/i

const VISION_ANALYSIS_RE =
  /\b(?:what\s+(?:is|are|does|breed|color|colour|animal|object|text|kind|type)|who\s+is|how\s+many|describe\s+(?:what|this|the)|analyze|analyse|identify|read\s+(?:the\s+)?text|ocr|extract\s+(?:visible\s+)?text|explain\s+(?:what|this|the)|tell\s+me\s+about|in\s+this\s+(?:chart|diagram|screenshot)\b|what\s+does\s+this\s+(?:say|show|mean))\b/i

const VISION_QA_STRICT_RE =
  /^(?:what|who|where|when|why|how\s+many|how\s+much|is\s+this|are\s+there|can\s+you\s+see|describe|explain|identify|read|extract|ocr|summarize|list|tell\s+me)\b/i

const IMAGE_EDIT_ACTION_RE =
  /\b(?:edit|modify|alter|change|replace|remove|delete|erase|add|put|place|insert|append|include|combine|merge|turn|transform|convert|make\s+(?:this|the|it)|restyle|color|colour|recolor|recolour|repaint|swap|dress|wear|put\s+on|take\s+off|brighten|darken|enhance|blur|unblur|next\s+to|beside|together\s+in\s+one\s+scene|background)\b/i

const EDIT_HISTORY_CONTEXT_RE =
  /\b(?:this\s+(?:image|picture|pic|photo|photograph|cat|dog|person|scene|object)|the\s+(?:other\s+cat|existing|background|clothes|outfit|color|colour|image|picture|photo|photograph)|next\s+to\s+(?:the\s+other|it|this|her|him|them)|in\s+(?:this|the)\s+(?:photo|photograph|picture|image|scene)|make\s+(?:this|it)\s+(?:look|more|into)|to\s+this\s+(?:image|photo|photograph|picture)|its\s+(?:background|color|colour|clothes|outfit)|on\s+(?:it|this|the\s+cat|the\s+dog|the\s+person))\b/i

const NON_VISUAL_TARGET_RE =
  /\b(?:summary|report|table|list|chart\s+data|code|script|function|program|class|method|essay|article|blog|email|letter|plan|outline|poem|story|joke|json|yaml|xml|sql|query|regex|unit\s+test|readme|api|guide|tutorial|answer|explanation|formula|equation|resume|schedule|python|javascript|typescript|html|css|react)\b/i

const EXPLICIT_VISUAL_REQUEST_RE =
  /\b(?:generate|create|make|draw|paint|render|sketch|design|produce|illustrate|visualize|want|need|give\s+me|show\s+me|send\s+me|get\s+me|find\s+me|bring\s+me|build)\s+(?:(?:a|an|the|me\s+a|me\s+an|some|new|one)\s+)?(?:[a-z0-9,'"-]+\s+){0,12}(?:image|images|imge|imag|picture|pictures|pictre|picutre|pic|pics|photo|photos|phoot|photograph|photographs|portrait|portraits|illustration|illustrations|art|artwork|artworks|digital\s+art|concept\s+art|3d\s+render|painting|paintings|drawing|drawings|wallpaper|wallpapers|scene|scenes|poster|posters|logo|logos|avatar|avatars|banner|banners|icon|icons|graphic|graphics|thumbnail|thumbnails|mascot|mascots|sticker|stickers)\b/i

const STANDALONE_VISUAL_NOUN_RE =
  /^(?:(?:a|an|the|some|one)\s+)?(?:[a-z0-9,'"-]+\s+){0,6}(?:image|images|imge|imag|picture|pictures|pictre|picutre|pic|pics|photo|photos|phoot|photograph|photographs|portrait|portraits|illustration|illustrations|artwork|artworks|painting|paintings|drawing|drawings|wallpaper|wallpapers|poster|posters|logo|logos|avatar|avatars|banner|banners|thumbnail|thumbnails|mascot|mascots)(?:\s+(?:of|for|with|in|at|on|showing|depicting|featuring)\b|[.!?]*$)/i

const DIRECT_DRAW_VERB_RE =
  /^(?:draw|paint|sketch|illustrate|visualize)\s+(?:me\s+)?(?:(?:a|an|the|some)\s+)?[a-z0-9]/i

const CREATIVE_SCENE_RE =
  /^(?:generate|create|make|render|design)\s+(?:me\s+)?(?:a|an|the)\s+(?:[a-z0-9,'"-]+\s+){0,10}(?:sunset|sunrise|landscape|city|cityscape|skyline|galaxy|nebula|forest|mountain|mountains|ocean|beach|character|hero|robot|dragon|cat|kitten|dog|puppy|retriever|animal|spaceship|castle|house|car|flower|creature|monster|anime|astronaut|caricature|cartoon)\b/i

export function isFlowchartIntent(text) {
  return FLOWCHART_REQUEST_RE.test((text || '').trim())
}

export function isImageEditIntent(text, options = {}) {
  const cleaned = (text || '').trim()
  if (!cleaned) return false
  if (isFlowchartIntent(cleaned)) return false

  const hasAttachedImage = Boolean(options?.hasAttachedImage)
  const hasEditableHistoryImage = Boolean(options?.hasEditableHistoryImage)
  const isExplicitEditRef = Boolean(options?.isExplicitEditRef)
  const explicitMode = Boolean(options?.explicitMode)

  if (!hasAttachedImage && !hasEditableHistoryImage) {
    return false
  }

  const normalized = cleaned.replace(CONVERSATIONAL_PREFIX_RE, '').trim()

  // Keep genuine Vision Q&A questions ("What is this?", "Describe this image") on Gemini Vision
  if (
    VISION_QA_STRICT_RE.test(cleaned) ||
    VISION_QA_STRICT_RE.test(normalized) ||
    (VISION_ANALYSIS_RE.test(cleaned) && !IMAGE_EDIT_ACTION_RE.test(cleaned))
  ) {
    return false
  }

  if (hasAttachedImage) {
    if (isExplicitEditRef || explicitMode) {
      return !NON_VISUAL_TARGET_RE.test(cleaned)
    }
    if (IMAGE_EDIT_ACTION_RE.test(cleaned) || IMAGE_EDIT_ACTION_RE.test(normalized)) {
      return true
    }
    return false
  }

  // Follow-up edit on the most recent generated/uploaded/edited image in conversation
  if (
    hasEditableHistoryImage &&
    (IMAGE_EDIT_ACTION_RE.test(cleaned) || IMAGE_EDIT_ACTION_RE.test(normalized)) &&
    EDIT_HISTORY_CONTEXT_RE.test(cleaned)
  ) {
    return true
  }

  return false
}

export function detectImageGenerationIntent(text, explicitMode = false, options = {}) {
  const cleaned = (text || '').trim()
  if (!cleaned) return { isImageRequest: false, isImageEdit: false, isFlowchart: false, prompt: '' }

  const hasAttachedImage = Boolean(options?.hasAttachedImage)

  if (isFlowchartIntent(cleaned)) {
    return { isImageRequest: false, isImageEdit: false, isFlowchart: true, prompt: cleaned }
  }

  if (isImageEditIntent(cleaned, { ...options, explicitMode })) {
    return { isImageRequest: false, isImageEdit: true, isFlowchart: false, prompt: cleaned }
  }

  if (explicitMode) {
    if (hasAttachedImage && VISION_ANALYSIS_RE.test(cleaned)) {
      return { isImageRequest: false, isImageEdit: false, isFlowchart: false, prompt: cleaned }
    }
    return { isImageRequest: true, isImageEdit: false, isFlowchart: false, prompt: cleaned }
  }

  const slashMatch = EXPLICIT_PREFIX_RE.exec(cleaned)
  if (slashMatch) {
    return { isImageRequest: true, isImageEdit: false, isFlowchart: false, prompt: slashMatch[1].trim() }
  }

  if (hasAttachedImage && (VISION_ANALYSIS_RE.test(cleaned) || VISION_QA_STRICT_RE.test(cleaned))) {
    return { isImageRequest: false, isImageEdit: false, isFlowchart: false, prompt: cleaned }
  }

  const normalized = cleaned.replace(CONVERSATIONAL_PREFIX_RE, '').trim()

  if (NON_IMAGE_QUESTION_RE.test(cleaned) || NON_IMAGE_QUESTION_RE.test(normalized)) {
    return { isImageRequest: false, isImageEdit: false, isFlowchart: false, prompt: cleaned }
  }

  if (
    !NON_VISUAL_TARGET_RE.test(cleaned) &&
    (EXPLICIT_VISUAL_REQUEST_RE.test(cleaned) ||
      EXPLICIT_VISUAL_REQUEST_RE.test(normalized) ||
      STANDALONE_VISUAL_NOUN_RE.test(normalized))
  ) {
    return { isImageRequest: true, isImageEdit: false, isFlowchart: false, prompt: cleaned }
  }

  if (NON_VISUAL_TARGET_RE.test(cleaned)) {
    return { isImageRequest: false, isImageEdit: false, isFlowchart: false, prompt: cleaned }
  }

  if (DIRECT_DRAW_VERB_RE.test(normalized) || CREATIVE_SCENE_RE.test(normalized)) {
    return { isImageRequest: true, isImageEdit: false, isFlowchart: false, prompt: cleaned }
  }

  return { isImageRequest: false, isImageEdit: false, isFlowchart: false, prompt: cleaned }
}
