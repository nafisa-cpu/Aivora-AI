# AIVORA — Think Beyond. Ask Aivora.

AIVORA is a fast, standalone AI assistant built with **React + Vite + Tailwind CSS + Python FastAPI + Google Gemini API (`google-genai`)** — with **no Ollama installation, no browser Llama/WebLLM downloads, and no WebGPU requirements**.

---

## Core Architecture

- **Google Gemini Text Conversations (`google-genai` backend provider):**
  - Connects directly to Google AI Studio's Gemini Developer API using `GEMINI_API_KEY` stored strictly on the backend (`AIVORA/backend/.env` — never exposed to frontend JavaScript, browser storage, or API responses).
  - Default model: `gemini-3.5-flash-lite` (reused `google.genai.Client` connection pool, multi-turn streaming, system instructions, multimodal image analysis, RAG citations, and long-term memory injection).
- **Cloudflare Workers AI Image Generation (`@cf/black-forest-labs/flux-1-schnell`):**
  - Dedicated backend image-generation service (`POST /api/images/generate`) calls Cloudflare Workers AI REST API using `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_API_TOKEN` stored exclusively in `AIVORA/backend/.env`, validates generated images, stores per-user files safely, and renders downloadable images directly in chat.
- **Document Intelligence & RAG:**
  - Upload **PDF**, **DOCX**, and **TXT** files with page-number preservation, chunk indexing, BM25/embedding retrieval, citations, summaries, key points, paragraph explanations, and multi-document comparisons.
- **Persistence, Auth, Voice & Coding Assistant:**
  - Seamless guest JWT sessions for immediate chatting plus optional registered accounts, SQLite/PostgreSQL backend storage, IndexedDB conversation persistence, long-term memory with PII guard, Web Speech API voice input/output, and syntax-highlighted coding assistance.

---

## Local Setup & Running (Windows 10/11)

1. Set your Google AI Studio API key in `AIVORA/backend/.env`:
   ```env
   AI_PROVIDER=gemini
   GEMINI_API_KEY=your_actual_google_ai_studio_key
   GEMINI_MODEL=gemini-3.5-flash-lite
   CLOUDFLARE_ACCOUNT_ID=your_cloudflare_account_id
   CLOUDFLARE_API_TOKEN=your_cloudflare_api_token
   CLOUDFLARE_IMAGE_MODEL=@cf/black-forest-labs/flux-1-schnell
   ```
2. Start both the FastAPI backend (`http://127.0.0.1:8000`) and React frontend (`http://127.0.0.1:5173`):
   ```powershell
   .\AIVORA\start-aivora.ps1
   ```
3. Open **http://127.0.0.1:5173** in any modern browser.

---

## Testing

```powershell
# Backend tests
AIVORA\backend\.venv\Scripts\python.exe -m pytest AIVORA\tests\test_aivora.py -v

# Frontend tests & production build
cd AIVORA\frontend
npm test
npm run build
```
