"""Safe Mermaid flowchart parser and interactive SVG renderer for Streamlit."""

from __future__ import annotations

import json
import re
import streamlit.components.v1 as components

_MERMAID_BLOCK_RE = re.compile(r"```mermaid\s*\r?\n(.*?)```", re.DOTALL | re.IGNORECASE)


def split_markdown_and_mermaid(text: str) -> list[tuple[str, str]]:
    """
    Split markdown content into ordered segments: ('markdown', content) or ('mermaid', diagram_source).
    Ordinary code blocks (```python, ```js, etc.) stay inside 'markdown' segments untouched.
    """
    raw = text or ""
    segments: list[tuple[str, str]] = []
    last_end = 0
    for match in _MERMAID_BLOCK_RE.finditer(raw):
        if match.start() > last_end:
            md_part = raw[last_end : match.start()].strip()
            if md_part:
                segments.append(("markdown", md_part))
        diagram_src = (match.group(1) or "").strip()
        if diagram_src:
            segments.append(("mermaid", diagram_src))
        last_end = match.end()

    if last_end < len(raw):
        tail = raw[last_end:].strip()
        if tail:
            segments.append(("markdown", tail))
    if not segments and raw.strip():
        segments.append(("markdown", raw.strip()))
    return segments


def render_mermaid_diagram(code: str, *, theme: str = "dark", key_suffix: str = "0") -> None:
    """Render a Mermaid diagram via an isolated HTML component using strict securityLevel."""
    source_json = json.dumps((code or "").strip())
    mermaid_theme = "default" if (theme or "dark").lower() == "light" else "dark"
    bg_color = "#ffffff" if mermaid_theme == "default" else "#080e1f"
    border_color = "#cbd5e1" if mermaid_theme == "default" else "#1e3a5f"
    text_color = "#0f172a" if mermaid_theme == "default" else "#e2e8f0"
    dom_id = f"aivora_mermaid_{re.sub(r'[^a-zA-Z0-9_]', '', key_suffix)}"

    html = f"""
    <div style="border:1px solid {border_color}; border-radius:14px; background:{bg_color}; color:{text_color}; font-family:system-ui,sans-serif; overflow:hidden;">
      <div style="display:flex; justify-content:space-between; align-items:center; padding:8px 12px; border-bottom:1px solid {border_color}; font-size:12px;">
        <span style="font-weight:700; color:#22d3ee;">Visual Flowchart</span>
        <div style="display:flex; gap:6px;">
          <button onclick="zoomChart(-0.15)" style="padding:3px 8px; border-radius:6px; border:1px solid {border_color}; background:transparent; color:{text_color}; cursor:pointer;">-</button>
          <button onclick="resetZoom()" style="padding:3px 8px; border-radius:6px; border:1px solid {border_color}; background:transparent; color:{text_color}; cursor:pointer;">100%</button>
          <button onclick="zoomChart(0.15)" style="padding:3px 8px; border-radius:6px; border:1px solid {border_color}; background:transparent; color:{text_color}; cursor:pointer;">+</button>
          <button onclick="toggleSrc()" style="padding:3px 8px; border-radius:6px; border:1px solid {border_color}; background:transparent; color:{text_color}; cursor:pointer;">Code</button>
          <button onclick="downloadSvg()" style="padding:3px 8px; border-radius:6px; border:none; background:#0891b2; color:#fff; cursor:pointer;">Download SVG</button>
        </div>
      </div>
      <div id="{dom_id}_err" style="display:none; padding:10px 12px; color:#f87171; font-size:12px;"></div>
      <div id="{dom_id}_wrap" style="padding:14px; overflow:auto; max-height:480px;">
        <div id="{dom_id}_canvas" style="transform-origin:top left; display:inline-block;"></div>
      </div>
      <pre id="{dom_id}_src" style="display:none; margin:0; padding:12px; font-size:12px; overflow:auto; border-top:1px solid {border_color};"></pre>
    </div>
    <script type="module">
      import mermaid from 'https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.esm.min.mjs';
      const src = {source_json};
      let scale = 1.0;
      let renderedSvg = '';
      const canvas = document.getElementById('{dom_id}_canvas');
      const errBox = document.getElementById('{dom_id}_err');
      const srcPre = document.getElementById('{dom_id}_src');
      srcPre.textContent = src;

      window.zoomChart = (delta) => {{
        scale = Math.max(0.5, Math.min(2.2, Number((scale + delta).toFixed(2))));
        canvas.style.transform = 'scale(' + scale + ')';
      }};
      window.resetZoom = () => {{
        scale = 1.0;
        canvas.style.transform = 'scale(1)';
      }};
      window.toggleSrc = () => {{
        srcPre.style.display = srcPre.style.display === 'none' ? 'block' : 'none';
      }};
      window.downloadSvg = () => {{
        if (!renderedSvg) return;
        const blob = new Blob([renderedSvg], {{ type: 'image/svg+xml;charset=utf-8' }});
        const a = document.createElement('a');
        a.href = URL.createObjectURL(blob);
        a.download = 'aivora-flowchart.svg';
        document.body.appendChild(a);
        a.click();
        a.remove();
      }};

      try {{
        mermaid.initialize({{ startOnLoad: false, securityLevel: 'strict', theme: '{mermaid_theme}', flowchart: {{ useMaxWidth: false, htmlLabels: true, curve: 'basis' }} }});
        await mermaid.parse(src);
        const {{ svg }} = await mermaid.render('{dom_id}_svg_' + Date.now(), src);
        renderedSvg = svg;
        canvas.innerHTML = svg;
      }} catch (e) {{
        errBox.style.display = 'block';
        errBox.textContent = 'Mermaid syntax error: ' + (e?.message || 'Unable to render diagram.');
        srcPre.style.display = 'block';
      }}
    </script>
    """
    components.html(html, height=420, scrolling=True)
