# AIVORA — Streamlit Community Cloud Edition

**Tagline:** *Think Beyond. Ask Aivora.*

This directory contains the standalone Streamlit implementation of **AIVORA**, reusing the core services under `../backend/app/` without modifying the original React + FastAPI application (`../frontend/` and `../backend/`).

---

## Architecture Overview

- **Entrypoint:** `streamlit_app/app.py` (relative to repository root `AIVORA/`)
- **LLM & Vision & Voice STT:** Google Gemini via `google-genai` (`GEMINI_MODEL = "gemini-3.1-flash-lite"`, fallback `gemini-3.5-flash-lite`)
- **Image Generation & Editing:** Cloudflare Workers AI (`@cf/black-forest-labs/flux-1-schnell` and `@cf/black-forest-labs/flux-2-klein-4b`)
- **Database:** PostgreSQL (`psycopg` v3 driver) recommended for production/Cloud; automatic SQLite fallback for local development
- **Persistent File & Media Storage:**
  - **Mode A (Optional External Bucket):** Private Supabase Storage REST API (`SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, `SUPABASE_STORAGE_BUCKET`)
  - **Mode B (Zero-Extra-Account Cloud Default):** Database-backed binary persistence (`aivora_object_blobs` table using `BYTEA` in PostgreSQL) with transparent disk cache rehydration across container restarts
- **Document Processing & RAG:** `PyMuPDF`, `python-docx`, `python-pptx`, `reportlab`, and lightweight TF-IDF/keyword-vector hybrid retrieval (`numpy` only; **zero PyTorch**, **zero `faiss-cpu`** to stay well under Streamlit Community Cloud's ~1 GB RAM budget)
- **Web Search:** DuckDuckGo HTML fallback or configurable SearXNG endpoint (`WEB_SEARCH_PROVIDER`)
- **Flowcharts & Voice Output:** Native sandboxed Mermaid SVG rendering with SVG export + browser `speechSynthesis` read-aloud

---

## Running Locally

From the `AIVORA/` repository root on Windows PowerShell:

```powershell
# 1. Create a virtual environment inside streamlit_app (optional if already created)
python -m venv streamlit_app\.venv
.\streamlit_app\.venv\Scripts\python.exe -m pip install -r streamlit_app\requirements.txt

# 2. Configure local secrets (never commit secrets.toml)
Copy-Item streamlit_app\.streamlit\secrets.toml.example streamlit_app\.streamlit\secrets.toml
# Edit streamlit_app\.streamlit\secrets.toml (or keep backend/.env for local development)

# 3. Launch Streamlit
.\streamlit_app\.venv\Scripts\python.exe -m streamlit run streamlit_app\app.py --server.port 8501
```

---

## Deploying to Streamlit Community Cloud

### 1. Repository Settings in Streamlit Cloud

When clicking **Create app** in Streamlit Community Cloud:
- **Repository:** `nafisa-cpu/Aivora-AI`
- **Branch:** `master`
- **Main file path:** `streamlit_app/app.py`
- **Python version (Advanced settings):** `3.11` or `3.12`
- **Dependencies:** Automatically resolved from `streamlit_app/requirements.txt` (includes `psycopg[binary]`, zero PyTorch).

### 2. Provision PostgreSQL (Required for Persistent Users, Chats & Files)

Streamlit Community Cloud uses an ephemeral container filesystem that resets on app sleep, redeploys, or restarts. Configure a managed free/starter PostgreSQL database (e.g., **Neon**, **Supabase Postgres**, or **Railway**):
- Copy the PostgreSQL connection string (`postgresql://USER:PASSWORD@HOST:5432/DBNAME?sslmode=require`).
- AIVORA automatically converts `postgres://`, `postgresql://`, and `postgresql+psycopg2://` URLs to `postgresql+psycopg://` cleanly on startup and runs `Base.metadata.create_all()` (creating all 10 core tables + `aivora_object_blobs`).

### 3. Configure Secrets (`App Settings -> Secrets`)

Paste and fill in your credentials from `.streamlit/secrets.toml.example` inside the Streamlit Community Cloud Secrets editor:

```toml
APP_ENV = "production"
SECRET_KEY = "generate_a_unique_random_secret_at_least_32_characters"

GEMINI_API_KEY = "your_google_ai_studio_api_key_here"
GEMINI_MODEL = "gemini-3.1-flash-lite"
GEMINI_FALLBACK_MODELS = "gemini-3.5-flash-lite"
GEMINI_TIMEOUT_SECONDS = 25

CLOUDFLARE_ACCOUNT_ID = "your_cloudflare_account_id"
CLOUDFLARE_API_TOKEN = "your_cloudflare_api_token"
CLOUDFLARE_IMAGE_MODEL = "@cf/black-forest-labs/flux-1-schnell"
CLOUDFLARE_IMAGE_EDIT_MODEL = "@cf/black-forest-labs/flux-2-klein-4b"
CLOUDFLARE_TIMEOUT_SECONDS = 60

DATABASE_URL = "postgresql://user:password@host:5432/dbname?sslmode=require"

# Optional external object storage (Supabase private bucket).
# Leave empty to store uploaded/generated files directly in PostgreSQL BYTEA.
SUPABASE_URL = ""
SUPABASE_SERVICE_ROLE_KEY = ""
SUPABASE_STORAGE_BUCKET = "aivora-files"

WEB_SEARCH_PROVIDER = "duckduckgo"
SEARXNG_URL = ""
MAX_UPLOAD_SIZE_MB = 20
ACCESS_TOKEN_EXPIRE_MINUTES = 1440
```

> **Security Notes:**
> - Never commit `.streamlit/secrets.toml` or `.env` files to Git.
> - Always generate a fresh `SECRET_KEY` (e.g., `python -c "import secrets; print(secrets.token_urlsafe(48))"`).
> - Never reuse development secrets across environments.

---

## Known Platform Considerations & Limitations

1. **Streamlit Cloud Free Tier RAM (~1 GB):** Kept lightweight intentionally (no PyTorch / Sentence-Transformers downloads); uses hybrid TF-IDF/keyword-hash vectors (`numpy`).
2. **Audio Input & Browser SpeechSynthesis:** Microphone recording (`st.audio_input`) requires HTTPS (provided automatically on Streamlit Community Cloud) or `localhost`, plus user browser microphone permission. Read-aloud (`speechSynthesis`) depends on browser/OS voices.
3. **Python Sandbox:** Runs snippets inside an isolated subprocess with blocked OS/network/filesystem builtins and a 5-second timeout (`app.services.code_sandbox`).
4. **Cloudflare FLUX Models:** Image generation and editing count toward your Cloudflare Workers AI neuron quota/billing tier.
5. **Ephemeral SQLite Warning:** If `DATABASE_URL` is left empty on Streamlit Community Cloud, local SQLite data and files will reset whenever the cloud container restarts. Always configure PostgreSQL `DATABASE_URL` in production.
