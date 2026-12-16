import React, { useMemo, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import hljs from 'highlight.js'
import { Check, Copy } from 'lucide-react'
import { MermaidDiagram } from './MermaidDiagram'

function CodeBlock({ inline, className, children, isStreaming = false, ...props }) {
  const [copied, setCopied] = useState(false)
  const match = /language-([a-zA-Z0-9_-]+)/.exec(className || '')
  const codeText = String(children).replace(/\n$/, '')
  const language = match ? match[1].toLowerCase() : ''

  if (inline) {
    return (
      <code
        className="px-1.5 py-0.5 rounded bg-slate-200 dark:bg-slate-800/90 text-cyan-700 dark:text-cyan-300 font-mono text-[0.85em]"
        {...props}
      >
        {children}
      </code>
    )
  }

  if (language === 'mermaid' || language === 'flowchart') {
    return <MermaidDiagram code={codeText} isStreaming={isStreaming} />
  }

  let highlighted = codeText
  try {
    if (language && hljs.getLanguage(language)) {
      highlighted = hljs.highlight(codeText, { language }).value
    } else {
      highlighted = hljs.highlightAuto(codeText).value
    }
  } catch {
    highlighted = codeText
  }

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(codeText)
      setCopied(true)
      setTimeout(() => setCopied(false), 1800)
    } catch {
      // Clipboard may be unavailable in insecure contexts
    }
  }

  return (
    <div className="my-3 rounded-xl overflow-hidden border border-slate-200 dark:border-slate-700/80 bg-[#0a0f1e] shadow-sm">
      <div className="flex items-center justify-between px-3.5 py-2 bg-slate-900/90 border-b border-slate-800 text-xs text-slate-400">
        <span className="font-mono uppercase tracking-wider text-cyan-400">
          {language || 'code'}
        </span>
        <button
          type="button"
          onClick={handleCopy}
          aria-label="Copy code"
          className="inline-flex items-center gap-1.5 px-2 py-1 rounded-md hover:bg-slate-800 text-slate-300 hover:text-cyan-300 transition-colors"
        >
          {copied ? (
            <Check aria-hidden="true" className="w-3.5 h-3.5 text-emerald-400" />
          ) : (
            <Copy aria-hidden="true" className="w-3.5 h-3.5" />
          )}
          <span>{copied ? 'Copied' : 'Copy'}</span>
        </button>
      </div>
      <pre className="p-3.5 overflow-x-auto text-sm font-mono leading-relaxed">
        <code
          className="hljs"
          dangerouslySetInnerHTML={{ __html: highlighted }}
        />
      </pre>
    </div>
  )
}

export function sanitizeMarkdownForChat(raw) {
  const text = String(raw || '')
  // Preserve fenced code blocks while stripping stray raw <svg>...</svg> markup outside code fences
  const parts = text.split(/(```[\s\S]*?```)/g)
  return parts
    .map((segment) => {
      if (segment.startsWith('```')) return segment
      return segment
        .replace(/<svg\b[^>]*>[\s\S]*?<\/svg>/gi, '')
        .replace(/<svg\b[^>]*$/gi, '')
    })
    .join('')
}

export function MarkdownRenderer({ content, isStreaming = false }) {
  const safeContent = sanitizeMarkdownForChat(content)
  const components = useMemo(
    () => ({
      code: (props) => <CodeBlock {...props} isStreaming={isStreaming} />,
      svg: () => null,
      a: ({ href, children }) => (
        <a
          href={href}
          target="_blank"
          rel="noopener noreferrer"
          className="text-cyan-500 hover:text-cyan-400 underline"
        >
          {children}
        </a>
      ),
    }),
    [isStreaming]
  )

  return (
    <div className="aivora-markdown text-sm sm:text-[15px] break-words">
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={components}>
        {safeContent}
      </ReactMarkdown>
    </div>
  )
}
