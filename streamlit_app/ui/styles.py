"""AIVORA brand styling, dark/light theme CSS, and SVG logo helpers."""

from __future__ import annotations

import streamlit as st

AIVORA_LOGO_SVG = """
<svg width="36" height="36" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
  <defs>
    <linearGradient id="aivoraGrad" x1="8" y1="8" x2="56" y2="56" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#22d3ee"/>
      <stop offset="50%" stop-color="#3b82f6"/>
      <stop offset="100%" stop-color="#8b5cf6"/>
    </linearGradient>
  </defs>
  <rect x="4" y="4" width="56" height="56" rx="16" fill="#0d152a" stroke="url(#aivoraGrad)" stroke-width="2.5"/>
  <path d="M32 14L48 47H40.5L32 29.5L23.5 47H16L32 14Z" fill="url(#aivoraGrad)"/>
  <circle cx="32" cy="40" r="4.2" fill="#22d3ee"/>
</svg>
""".strip()


def inject_aivora_styles(theme: str = "dark") -> None:
    is_light = (theme or "dark").lower() == "light"
    if is_light:
        bg_css = "background: linear-gradient(180deg, #f8fafc 0%, #eff6ff 100%); color: #0f172a;"
        sidebar_css = "background: rgba(255, 255, 255, 0.96); border-right: 1px solid #cbd5e1;"
        card_css = "border: 1px solid #cbd5e1; background: rgba(255, 255, 255, 0.92); color: #0f172a;"
        subtext_color = "#475569"
    else:
        bg_css = (
            "background: radial-gradient(circle at 12% 10%, rgba(14, 116, 144, 0.14), transparent 36%), "
            "radial-gradient(circle at 88% 12%, rgba(109, 40, 217, 0.14), transparent 34%), "
            "linear-gradient(180deg, #050914 0%, #070d1d 100%); color: #f1f5f9;"
        )
        sidebar_css = "background: rgba(8, 13, 26, 0.96); border-right: 1px solid #1e2943;"
        card_css = "border: 1px solid #1e2943; background: rgba(13, 20, 38, 0.85); color: #f1f5f9;"
        subtext_color = "#94a3b8"

    st.markdown(
        f"""
        <style>
        .stApp {{
            {bg_css}
        }}
        [data-testid="stSidebar"] {{
            {sidebar_css}
        }}
        .aivora-brand-row {{
            display: flex;
            align-items: center;
            gap: 10px;
            padding: 4px 0 8px 0;
        }}
        .aivora-brand-title {{
            font-size: 1.15rem;
            font-weight: 700;
            letter-spacing: 0.04em;
            background: linear-gradient(90deg, #22d3ee, #60a5fa, #a78bfa);
            -webkit-background-clip: text;
            -webkit-text-fill-color: transparent;
            line-height: 1.2;
        }}
        .aivora-brand-tagline {{
            font-size: 0.72rem;
            color: {subtext_color};
        }}
        .aivora-card {{
            border-radius: 16px;
            {card_css}
            padding: 16px 18px;
            margin-bottom: 12px;
        }}
        .aivora-pill {{
            display: inline-flex;
            align-items: center;
            gap: 6px;
            padding: 3px 10px;
            border-radius: 999px;
            font-size: 0.74rem;
            font-weight: 600;
            border: 1px solid rgba(34, 211, 238, 0.35);
            background: rgba(6, 182, 212, 0.12);
            color: #22d3ee;
        }}
        </style>
        """,
        unsafe_allow_html=True,
    )


def render_brand_header() -> None:
    st.markdown(
        f"""
        <div class="aivora-brand-row">
            {AIVORA_LOGO_SVG}
            <div>
                <div class="aivora-brand-title">AIVORA</div>
                <div class="aivora-brand-tagline">Think Beyond. Ask Aivora.</div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )
