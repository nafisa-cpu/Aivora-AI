import React, { useEffect, useId, useState } from 'react'
import { AlertCircle, Code2, Download, Loader2, RotateCcw, ZoomIn, ZoomOut } from 'lucide-react'
import mermaid from 'mermaid'

let lastThemeMode = null

function ensureMermaidInitialized() {
  const isDark =
    typeof document === 'undefined' ||
    document.documentElement.classList.contains('dark')
  const theme = isDark ? 'dark' : 'default'
  if (lastThemeMode !== theme) {
    mermaid.initialize({
      startOnLoad: false,
      securityLevel: 'strict',
      theme,
      flowchart: {
        useMaxWidth: false,
        htmlLabels: true,
        curve: 'basis',
      },
    })
    lastThemeMode = theme
  }
}

export function normalizeMermaidSource(raw) {
  return String(raw || '')
    .replace(/\r\n/g, '\n')
    .trim()
}

export function MermaidDiagram({ code, isStreaming = false }) {
  const rawId = useId()
  const safeId = `aivora-mermaid-${rawId.replace(/[^a-zA-Z0-9_-]/g, '')}`
  const [svgHtml, setSvgHtml] = useState('')
  const [renderError, setRenderError] = useState('')
  const [zoom, setZoom] = useState(1)
  const [showSource, setShowSource] = useState(false)

  const source = normalizeMermaidSource(code)

  useEffect(() => {
    let cancelled = false
    if (!source || isStreaming) {
      return
    }

    const renderChart = async () => {
      try {
        ensureMermaidInitialized()
        await mermaid.parse(source)
        const { svg } = await mermaid.render(`${safeId}-${Date.now()}`, source)
        if (!cancelled) {
          setSvgHtml(svg)
          setRenderError('')
        }
      } catch (err) {
        if (!cancelled) {
          setSvgHtml('')
          setRenderError(
            err?.message || 'Could not parse Mermaid flowchart syntax cleanly.'
          )
        }
      }
    }

    renderChart()
    return () => {
      cancelled = true
    }
  }, [source, isStreaming, safeId])

  const handleDownloadSvg = () => {
    if (!svgHtml) return
    const blob = new Blob([svgHtml], { type: 'image/svg+xml;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `aivora-flowchart-${Date.now()}.svg`
    document.body.appendChild(a)
    a.click()
    a.remove()
    URL.revokeObjectURL(url)
  }

  return (
    <div className="my-3 rounded-2xl border border-cyan-500/30 bg-slate-950/85 dark:bg-[#080e1f] overflow-hidden shadow-md">
      <div className="flex flex-wrap items-center justify-between gap-2 px-3.5 py-2 bg-slate-900/95 border-b border-slate-800 text-xs text-slate-300">
        <span className="font-semibold tracking-wide text-cyan-400">
          Visual Flowchart
        </span>

        <div className="flex items-center gap-1">
          <button
            type="button"
            onClick={() => setZoom((z) => Math.max(0.5, Number((z - 0.15).toFixed(2))))}
            title="Zoom out"
            aria-label="Zoom out flowchart"
            className="p-1.5 rounded-lg hover:bg-slate-800 text-slate-300 hover:text-cyan-300 transition-colors"
          >
            <ZoomOut aria-hidden="true" className="w-3.5 h-3.5" />
          </button>
          <span className="text-[11px] font-mono w-10 text-center text-slate-400">
            {Math.round(zoom * 100)}%
          </span>
          <button
            type="button"
            onClick={() => setZoom((z) => Math.min(2.2, Number((z + 0.15).toFixed(2))))}
            title="Zoom in"
            aria-label="Zoom in flowchart"
            className="p-1.5 rounded-lg hover:bg-slate-800 text-slate-300 hover:text-cyan-300 transition-colors"
          >
            <ZoomIn aria-hidden="true" className="w-3.5 h-3.5" />
          </button>
          <button
            type="button"
            onClick={() => setZoom(1)}
            title="Reset zoom"
            aria-label="Reset flowchart zoom"
            className="p-1.5 rounded-lg hover:bg-slate-800 text-slate-300 hover:text-cyan-300 transition-colors"
          >
            <RotateCcw aria-hidden="true" className="w-3.5 h-3.5" />
          </button>

          {svgHtml && (
            <button
              type="button"
              onClick={handleDownloadSvg}
              title="Download Flowchart SVG"
              aria-label="Download Flowchart SVG"
              className="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-cyan-600/20 hover:bg-cyan-600/35 text-cyan-300 text-[11px] font-medium transition-colors"
            >
              <Download aria-hidden="true" className="w-3.5 h-3.5" />
              <span>SVG</span>
            </button>
          )}

          <button
            type="button"
            onClick={() => setShowSource((v) => !v)}
            title="Toggle Mermaid source"
            aria-label="Toggle Mermaid source"
            className="inline-flex items-center gap-1 px-2 py-1 rounded-lg hover:bg-slate-800 text-slate-400 hover:text-slate-200 text-[11px] transition-colors"
          >
            <Code2 aria-hidden="true" className="w-3.5 h-3.5" />
            <span>{showSource ? 'Diagram' : 'Code'}</span>
          </button>
        </div>
      </div>

      {isStreaming ? (
        <div className="p-6 flex items-center justify-center gap-2 text-xs text-cyan-400">
          <Loader2 aria-hidden="true" className="w-4 h-4 animate-spin" />
          <span>Building visual flowchart...</span>
        </div>
      ) : renderError ? (
        <div className="p-4 space-y-2 text-xs text-rose-300 bg-rose-500/10">
          <div className="flex items-center gap-2 font-medium">
            <AlertCircle aria-hidden="true" className="w-4 h-4 shrink-0 text-rose-400" />
            <span>Unable to render flowchart diagram cleanly.</span>
          </div>
          <p className="text-[11px] text-rose-200/80 font-mono break-words">{renderError}</p>
          <pre className="p-2.5 rounded-lg bg-black/30 text-slate-300 text-[11px] font-mono overflow-x-auto">
            {source}
          </pre>
        </div>
      ) : showSource ? (
        <pre className="p-4 text-xs font-mono text-slate-200 overflow-x-auto bg-[#0a0f1e]">
          {source}
        </pre>
      ) : (
        <div className="p-4 overflow-auto max-h-[540px] flex justify-center bg-[#090f20]">
          <div
            style={{ transform: `scale(${zoom})`, transformOrigin: 'top center' }}
            className="transition-transform duration-150 inline-block"
            dangerouslySetInnerHTML={{ __html: svgHtml }}
          />
        </div>
      )}
    </div>
  )
}
